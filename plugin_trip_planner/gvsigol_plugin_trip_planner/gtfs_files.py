# -*- coding: utf-8 -*-
"""
GTFS file handling for the trip planner.

  MEDIA_ROOT/data/plugin_trip_planner/
      sources/<provider_id>.zip   GTFS of every provider (downloaded or uploaded)
      GTFS/<provider_id>.zip      staging dir rebuilt before each graph build with the
                                  ACTIVE providers only. GTFS_SCRIPT reads it
                                  ($GTFS_DIR, or <base>/GTFS in gtfs_script.sh).
"""
import csv
import datetime
import glob
import hashlib
import io
import json
import logging
import os
import shutil
import zipfile

from django.utils.translation import gettext as _

from gvsigol import settings

logger = logging.getLogger(__name__)

BASE_DIR = os.path.join('data', 'plugin_trip_planner')
# Minimum files of a valid GTFS feed (plus calendar.txt or calendar_dates.txt)
REQUIRED_FILES = ('agency.txt', 'stops.txt', 'routes.txt', 'trips.txt', 'stop_times.txt')
CALENDAR_FILES = ('calendar.txt', 'calendar_dates.txt')


def base_dir():
    return os.path.join(settings.MEDIA_ROOT, BASE_DIR)


def sources_dir():
    return os.path.join(base_dir(), 'sources')


def staging_dir():
    return os.path.join(base_dir(), 'GTFS')


def source_path(provider_id):
    return os.path.join(sources_dir(), '{0}.zip'.format(int(provider_id)))


def has_source(provider_id):
    return os.path.exists(source_path(provider_id))


def validate_gtfs_zip(fileobj):
    """Raise ValueError (translated message) if fileobj is not a GTFS zip."""
    try:
        with zipfile.ZipFile(fileobj) as zf:
            names = {os.path.basename(n) for n in zf.namelist() if not n.endswith('/')}
            bad = zf.testzip()
    except zipfile.BadZipFile:
        raise ValueError(_('The file is not a valid zip file.'))
    finally:
        if hasattr(fileobj, 'seek'):
            fileobj.seek(0)
    if bad:
        raise ValueError(_('The zip file is corrupted (%(name)s).') % {'name': bad})
    missing = [f for f in REQUIRED_FILES if f not in names]
    if not any(f in names for f in CALENDAR_FILES):
        missing.append(' / '.join(CALENDAR_FILES))
    if missing:
        raise ValueError(_('This is not a GTFS feed. Missing files: %(files)s') % {'files': ', '.join(missing)})


def save_uploaded(provider_id, uploaded_file):
    """Store an uploaded GTFS as the provider source (atomic replace)."""
    os.makedirs(sources_dir(), exist_ok=True)
    dst = source_path(provider_id)
    tmp = dst + '.tmp'
    with open(tmp, 'wb') as out:
        for chunk in uploaded_file.chunks():
            out.write(chunk)
    os.replace(tmp, dst)


def delete_source(provider_id):
    for path in (source_path(provider_id), _validity_cache_path(provider_id),
                 os.path.join(staging_dir(), '{0}.zip'.format(int(provider_id)))):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def migrate_legacy_file(provider_id):
    """Before 'sources/' existed, files were downloaded directly into GTFS/<id>.zip."""
    legacy = os.path.join(staging_dir(), '{0}.zip'.format(int(provider_id)))
    if not has_source(provider_id) and os.path.exists(legacy):
        os.makedirs(sources_dir(), exist_ok=True)
        shutil.copy2(legacy, source_path(provider_id))


def sync_staging(provider_ids):
    """Leave in GTFS/ exactly the sources of provider_ids. Returns the staged ids."""
    os.makedirs(staging_dir(), exist_ok=True)
    wanted = {'{0}.zip'.format(int(i)): int(i) for i in provider_ids if has_source(i)}
    for path in glob.glob(os.path.join(staging_dir(), '*.zip')):
        if os.path.basename(path) not in wanted:
            os.remove(path)
    for name, pid in wanted.items():
        src = source_path(pid)
        dst = os.path.join(staging_dir(), name)
        st = os.stat(src)
        if os.path.exists(dst):
            dt = os.stat(dst)
            if dt.st_size == st.st_size and dt.st_mtime_ns == st.st_mtime_ns:
                continue
        shutil.copy2(src, dst + '.tmp')
        os.replace(dst + '.tmp', dst)
    return sorted(wanted.values())


def signature(provider_ids):
    """Fingerprint of the active GTFS set: changes when a file is added, removed or modified."""
    h = hashlib.sha256()
    for pid in sorted(int(i) for i in provider_ids):
        if has_source(pid):
            st = os.stat(source_path(pid))
            h.update('{0}:{1}:{2};'.format(pid, st.st_size, st.st_mtime_ns).encode())
    return h.hexdigest()


# ---- Validity period of a GTFS feed -------------------------------------------------

def _gtfs_date(value):
    try:
        return datetime.datetime.strptime((value or '').strip(), '%Y%m%d').date()
    except ValueError:
        return None


def _rows(zf, name):
    """Rows (dicts) of a GTFS table inside the zip (also in a subfolder), or nothing."""
    member = next((n for n in zf.namelist() if os.path.basename(n) == name), None)
    if not member:
        return
    with zf.open(member) as raw:
        reader = csv.DictReader(io.TextIOWrapper(raw, encoding='utf-8-sig', errors='replace'))
        for row in reader:
            yield {(k or '').strip(): (v or '').strip() for k, v in row.items()}


def compute_validity(path):
    """Service period of a GTFS zip: {'start': 'YYYY-MM-DD', 'end': ..., 'source': ...}.
    Uses calendar.txt (start/end_date) and calendar_dates.txt (dates with service added);
    feed_info.txt (feed_start/end_date) only if those give nothing."""
    start = end = None
    source = None
    with zipfile.ZipFile(path) as zf:
        for row in _rows(zf, 'calendar.txt'):
            s, e = _gtfs_date(row.get('start_date')), _gtfs_date(row.get('end_date'))
            if s and (start is None or s < start):
                start = s
            if e and (end is None or e > end):
                end = e
        for row in _rows(zf, 'calendar_dates.txt'):
            if row.get('exception_type') != '1':
                continue
            d = _gtfs_date(row.get('date'))
            if d:
                start = d if start is None or d < start else start
                end = d if end is None or d > end else end
        if start or end:
            source = 'calendar'
        else:
            for row in _rows(zf, 'feed_info.txt'):
                start = _gtfs_date(row.get('feed_start_date'))
                end = _gtfs_date(row.get('feed_end_date'))
                source = 'feed_info' if (start or end) else None
                break
    return {'start': start.isoformat() if start else None,
            'end': end.isoformat() if end else None,
            'source': source}


def _validity_cache_path(provider_id):
    return os.path.join(sources_dir(), '{0}.validity.json'.format(int(provider_id)))


def validity(provider_id):
    """compute_validity of the provider's source, cached next to it until the file changes.
    None if there is no source file or it cannot be read."""
    src = source_path(provider_id)
    try:
        st = os.stat(src)
    except OSError:
        return None
    key = '{0}:{1}'.format(st.st_size, st.st_mtime_ns)
    cache = _validity_cache_path(provider_id)
    try:
        with open(cache) as f:
            data = json.load(f)
        if data.get('key') == key:
            return data
    except (OSError, ValueError):
        pass
    try:
        data = compute_validity(src)
    except Exception:
        logger.exception('Cannot read the validity of %s', src)
        return None
    data['key'] = key
    try:
        with open(cache + '.tmp', 'w') as f:
            json.dump(data, f)
        os.replace(cache + '.tmp', cache)
    except OSError:
        logger.warning('Cannot cache the validity of %s', src)
    return data
