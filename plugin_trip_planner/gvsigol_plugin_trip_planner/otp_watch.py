# -*- coding: utf-8 -*-
"""
Restart the local OTP when the shared graph changes (multi-node installs).

With several gvSIG Online nodes, the Celery task that rebuilds the graph runs on just
one of them, but every node runs its own OTP reading the same Graph.obj from NFS. This
watcher runs inside the gvSIG Online processes of EVERY node: it polls the mtime of the
watched Graph.obj files and, when they change, runs OTP_RESTART_SCRIPT on that node.

  * One watcher per node: the processes of a node compete for a POSIX lock on
    <base>/logs/.otp-watch-<hostname>.lock; the winner watches, the rest keep retrying
    (so another process takes over if the winner dies).
  * Polling instead of inotify, because inotify does not see changes made by another
    NFS client.
  * The changed graphs must be OTP_WATCH_SETTLE seconds old before restarting, in case
    they are still being written or another router of the same run is about to change;
    all of them are then handled with a single restart.
  * No restart while a gtfs_script.sh build is running (<base>/graphs/.build-* exists),
    so the routers rebuilt in the same run cause a single restart.
  * State (last graph mtime seen, last restart and its output) is kept in
    <base>/logs/<hostname>-otp_watch.json, shown in the GTFS page for every node.

Disabled unless OTP_WATCH_ROUTERS and OTP_RESTART_SCRIPT are set.
"""
import fcntl
import glob
import json
import logging
import os
import socket
import subprocess
import threading
import time

from django.utils import timezone

logger = logging.getLogger(__name__)

STATE_SUFFIX = '-otp_watch.json'
MAX_OUTPUT = 4000

_started = False
_start_lock = threading.Lock()


def _settings():
    from gvsigol_plugin_trip_planner import settings as tp_settings
    return tp_settings


def enabled():
    s = _settings()
    return bool(s.OTP_WATCH_ROUTERS and s.OTP_RESTART_SCRIPT)


def hostname():
    return socket.gethostname()


def logs_dir():
    from . import gtfs_files
    return os.path.join(gtfs_files.base_dir(), 'logs')


def graph_files():
    """Graph.obj files watched: router names (<base>/graphs/<router>/Graph.obj) or paths."""
    from . import gtfs_files
    files = []
    for item in _settings().OTP_WATCH_ROUTERS:
        item = item.strip()
        if not item:
            continue
        if os.path.isabs(item):
            files.append(item if item.endswith('.obj') else os.path.join(item, 'Graph.obj'))
        else:
            files.append(os.path.join(gtfs_files.base_dir(), 'graphs', item, 'Graph.obj'))
    return files


def state_path(host=None):
    return os.path.join(logs_dir(), (host or hostname()) + STATE_SUFFIX)


def read_states():
    """State of every node (for the GTFS page), sorted by host."""
    states = []
    for path in sorted(glob.glob(os.path.join(logs_dir(), '*' + STATE_SUFFIX))):
        try:
            with open(path) as f:
                states.append(json.load(f))
        except (OSError, ValueError):
            continue
    return states


def _load_state():
    try:
        with open(state_path()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_state(state):
    path = state_path()
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, path)


def _mtimes():
    result = {}
    for path in graph_files():
        try:
            result[path] = os.stat(path).st_mtime
        except OSError:
            result[path] = None
    return result


def _building():
    from . import gtfs_files
    return bool(glob.glob(os.path.join(gtfs_files.base_dir(), 'graphs', '.build-*')))


def _now():
    return timezone.localtime().strftime('%Y-%m-%d %H:%M:%S')


def _restart(changed):
    s = _settings()
    cwd = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # parent of the plugin package
    logger.info('OTP graph changed (%s), running OTP_RESTART_SCRIPT', ', '.join(changed))
    try:
        # stdout/stderr=PIPE + universal_newlines instead of capture_output/text (Python 3.6)
        proc = subprocess.run(['bash', '-c', s.OTP_RESTART_SCRIPT], cwd=cwd, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True,
                              timeout=s.OTP_RESTART_TIMEOUT)
        output = ((proc.stdout or '') + (proc.stderr or '')).strip()
        ok = proc.returncode == 0
        if not ok:
            output += '\nexit code {0}'.format(proc.returncode)
    except subprocess.TimeoutExpired:
        ok, output = False, 'timeout ({0} s)'.format(s.OTP_RESTART_TIMEOUT)
    except Exception as e:
        ok, output = False, str(e)
    (logger.info if ok else logger.error)('OTP restart on %s: %s', hostname(), output)
    return ok, output[-MAX_OUTPUT:]


def _watch_loop(lock_file):
    s = _settings()
    state = _load_state()
    seen = state.get('seen') or {}
    current = _mtimes()
    # First run on this node: take the current graphs as already loaded (no restart)
    for path, mtime in current.items():
        seen.setdefault(path, mtime)
    state.update({'host': hostname(), 'pid': os.getpid(), 'since': _now(), 'seen': seen,
                  'graphs': list(current)})
    _save_state(state)
    logger.info('OTP watcher running on %s (pid %s): %s', hostname(), os.getpid(), ', '.join(current))

    while True:
        time.sleep(s.OTP_WATCH_INTERVAL)
        try:
            current = _mtimes()
            now = time.time()
            changed = [p for p, m in current.items() if m is not None and m != seen.get(p)]
            state['checked'] = _now()
            if changed and (_building() or any(now - current[p] < s.OTP_WATCH_SETTLE for p in changed)):
                changed = []  # still being written, or more routers of the same run to come
            if changed:
                ok, output = _restart(changed)
                for p in changed:
                    seen[p] = current[p]
                state.update({'seen': seen, 'last_restart': _now(), 'last_ok': ok,
                              'last_output': output, 'last_changed': changed})
            _save_state(state)
        except Exception:
            logger.exception('OTP watcher error')


def _runner():
    s = _settings()
    lock_path = os.path.join(logs_dir(), '.otp-watch-{0}.lock'.format(hostname()))
    while True:
        try:
            os.makedirs(logs_dir(), exist_ok=True)
            lock_file = open(lock_path, 'a')
            try:
                # lockf (POSIX lock): per process, not inherited by forked children
                fcntl.lockf(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                lock_file.close()  # another process of this node is the watcher
            else:
                _watch_loop(lock_file)  # never returns normally
        except Exception:
            logger.exception('OTP watcher could not start')
        time.sleep(max(s.OTP_WATCH_INTERVAL, 30))


def start():
    """Start the watcher thread of this process (idempotent). Called from AppConfig.ready."""
    global _started
    if not enabled():
        return
    with _start_lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_runner, name='otp-graph-watch', daemon=True).start()
