"""Filas que salen por cada puerto de los nodos, para pintarlas en las conexiones del canvas.

Dos niveles:

1. Al acabar un nodo se cuentan sus tablas de salida (count(*) exacto, con un tiempo máximo; si se
   pasa, se usa la estimación de PostgreSQL y el número sale con «~»).
2. Mientras un nodo se ejecuta, un hilo mira cada pocos segundos cuántas filas lleva escritas en su
   tabla (la que se llama como el nodo). Sirve para los nodos que escriben por lotes o fila a fila
   (CSV, Excel, Oracle, SQL Server, APIs…): sus filas se van confirmando y el contador avanza. Los
   nodos que hacen una sola consulta no confirman nada hasta el final y su contador no se mueve:
   el número sale de golpe al acabar, con el nivel 1.

El resultado va a ETLstatus.node_counts, que el canvas consulta mientras se ejecuta:

    {"nodes": {"<id nodo>": {"ports": {"<puerto>": 1234}, "live": false, "estimated": []}}}

Con bucle de parámetros de usuario, cada vuelta suma a lo anterior.
"""
import logging
import threading

import psycopg2

from .settings import GEOETL_DB, ETL_ROW_COUNTS, ETL_ROW_COUNT_TIMEOUT

logger = logging.getLogger('gvsigol')

LIVE_INTERVAL = 2.0


def output_port_names(node_json):
    return [p.get('name') for p in (node_json.get('ports') or [])
            if str(p.get('name') or '').startswith('output')]


def _connect():
    conn = psycopg2.connect(
        user=GEOETL_DB['user'], password=GEOETL_DB['password'],
        host=GEOETL_DB['host'], port=GEOETL_DB['port'],
        database=GEOETL_DB['database'],
    )
    conn.autocommit = True
    return conn


def _qualified(table):
    return '"%s"."%s"' % (GEOETL_DB['schema'].replace('"', '""'), str(table).replace('"', '""'))


def count_table(cur, table):
    """(filas, estimado) de una tabla del esquema del ETL; (None, False) si no es una tabla."""
    cur.execute('SELECT to_regclass(%s)::oid', [_qualified(table)])
    row = cur.fetchone()
    if not row or row[0] is None:
        return None, False
    oid = row[0]
    try:
        cur.execute('SET statement_timeout = %s', ['%ss' % ETL_ROW_COUNT_TIMEOUT])
        cur.execute('SELECT count(*) FROM ' + _qualified(table))
        return cur.fetchone()[0], False
    except psycopg2.errors.QueryCanceled:
        # Demasiado grande para contarla a tiempo: la estimación de PostgreSQL
        cur.execute('SELECT greatest(reltuples, 0)::bigint FROM pg_class WHERE oid = %s', [oid])
        row = cur.fetchone()
        return (row[0] if row else None), True
    finally:
        try:
            cur.execute('SET statement_timeout = 0')
        except Exception:
            pass


def live_rows(cur, table):
    """Filas ya confirmadas en la tabla según las estadísticas (barato, sin recorrerla)."""
    cur.execute('SELECT pg_stat_clear_snapshot()')
    cur.execute(
        'SELECT n_tup_ins - n_tup_del FROM pg_stat_user_tables WHERE relid = to_regclass(%s)',
        [_qualified(table)],
    )
    row = cur.fetchone()
    return max(0, row[0]) if row and row[0] is not None else None


class RunCounter:
    """Recuento de una ejecución. Con status_id guarda el resultado en ETLstatus a medida que avanza."""

    def __init__(self, status_id=None, enabled=None, live=True):
        self.status_id = status_id
        self.enabled = ETL_ROW_COUNTS if enabled is None else enabled
        self.live = live and status_id is not None
        self.nodes = {}
        self._lock = threading.Lock()
        self._conn = None
        self._sampler = None

    # --- estado -----------------------------------------------------------------------------

    def snapshot(self):
        with self._lock:
            return {'nodes': {
                node_id: {'ports': dict(info['ports']), 'live': info['live'],
                          'estimated': sorted(info['estimated'])}
                for node_id, info in self.nodes.items()
            }}

    def _node(self, node_id):
        return self.nodes.setdefault(node_id, {'ports': {}, 'live': False, 'estimated': set(), 'base': {}})

    def _save(self):
        if self.status_id is None:
            return
        try:
            from .models import ETLstatus
            ETLstatus.objects.filter(pk=self.status_id).update(node_counts=self.snapshot())
        except Exception:
            logger.exception('ETL row counts: could not save them')

    def reset(self):
        with self._lock:
            self.nodes = {}
        self._save()

    def _cursor(self):
        if self._conn is None or self._conn.closed:
            self._conn = _connect()
        return self._conn.cursor()

    # --- nodos ------------------------------------------------------------------------------

    def node_started(self, node_id, ports):
        """Empieza a seguir el nodo; el contador en vivo va a su primer puerto de salida."""
        if not self.enabled or not ports:
            return
        with self._lock:
            info = self._node(node_id)
            # Con bucle, cada vuelta suma: se parte de lo que ya llevaba
            info['base'] = dict(info['ports'])
        if self.live:
            self._sampler = _Sampler(self, node_id, ports[0])
            self._sampler.start()

    def node_finished(self, node_id, ports, result):
        """Cuenta las tablas de salida del nodo (una por puerto, en orden)."""
        self._stop_sampler()
        if not self.enabled or not ports:
            return
        tables = result if isinstance(result, (list, tuple)) else [result]
        counts, estimated = {}, set()
        try:
            cur = self._cursor()
            for port, table in zip(ports, tables):
                if not isinstance(table, str):
                    continue
                try:
                    rows, approx = count_table(cur, table)
                except Exception:
                    logger.exception('ETL row counts: could not count %s', table)
                    continue
                if rows is not None:
                    counts[port] = rows
                    if approx:
                        estimated.add(port)
        except Exception:
            logger.exception('ETL row counts: no connection to count node %s', node_id)
        with self._lock:
            info = self._node(node_id)
            base = info.get('base') or {}
            info['ports'] = dict(base)
            for port, rows in counts.items():
                info['ports'][port] = base.get(port, 0) + rows
            info['estimated'] |= estimated
            info['live'] = False
        self._save()

    def node_failed(self, node_id):
        self._stop_sampler()
        with self._lock:
            info = self.nodes.get(node_id)
            if info is not None:
                info['live'] = False
                if not info['ports'] and not info.get('base'):
                    self.nodes.pop(node_id, None)
        self._save()

    def _live_update(self, node_id, port, rows):
        with self._lock:
            info = self._node(node_id)
            info['ports'][port] = (info.get('base') or {}).get(port, 0) + rows
            info['live'] = True
        self._save()

    def _stop_sampler(self):
        sampler, self._sampler = self._sampler, None
        if sampler is not None:
            sampler.stop()

    def close(self):
        self._stop_sampler()
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None


class _Sampler(threading.Thread):
    """Mira cada LIVE_INTERVAL s las filas confirmadas en la tabla del nodo."""

    def __init__(self, counter, node_id, port):
        super().__init__(name='etl-rowcount-%s' % node_id, daemon=True)
        self.counter = counter
        self.node_id = node_id
        self.port = port
        self._halt = threading.Event()

    def stop(self):
        self._halt.set()
        self.join(timeout=LIVE_INTERVAL + 5)

    def run(self):
        conn = None
        last = None
        try:
            while not self._halt.wait(LIVE_INTERVAL):
                try:
                    if conn is None:
                        conn = _connect()
                    with conn.cursor() as cur:
                        rows = live_rows(cur, self.node_id)
                except Exception:
                    logger.debug('ETL row counts: live sample failed', exc_info=True)
                    rows = None
                if rows and rows != last and not self._halt.is_set():
                    last = rows
                    self.counter._live_update(self.node_id, self.port, rows)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            try:
                from django.db import connection
                connection.close()
            except Exception:
                pass
