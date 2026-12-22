"""Vista previa de un nodo: «ejecutar hasta aquí».

La ejecuta el motor normal (tasks._run_canvas_background_impl con kwargs['preview']), así que tiene
el mismo panel de estado, botón Detener, números en las conexiones e historial. Lo que cambia:

- solo se ejecutan el nodo elegido y los que tiene antes;
- de cada nodo fuente (los que no reciben datos) se quedan las primeras ETL_PREVIEW_ROWS filas;
- no se ejecuta ningún nodo de salida, ni el «mover ficheros» de las entradas, ni el SQL antes/después,
  ni se mandan correos ni avisos;
- no pasa por entradas que guardan hasta dónde han descargado (Segex, EnterApi): la siguiente
  ejecución real se saltaría datos;
- lo que sale del nodo (o lo que le llega, si es una salida) se publica en una sesión del ETL
  Visualizer, que el editor abre al acabar.

Los nodos fuente se leen enteros y después se recortan: con entradas muy grandes tarda lo que tarde
leerlas.
"""
from datetime import timedelta

import psycopg2
from psycopg2 import sql
from django.utils import timezone

from . import etl_raster
from .settings import GEOETL_DB, ETL_PREVIEW_ROWS

# Entradas que guardan su avance (descargas incrementales)
STATEFUL_INPUTS = ('input_Segex', 'input_EnterApi')

LAYER_GROUP = 'Preview'


class PreviewError(Exception):
    """Motivo para el usuario por el que no se puede hacer la vista previa."""


def plan(nodes, edges, target_id):
    """(índice del nodo elegido, índices a ejecutar, {índice: índices que le llegan})."""
    by_id = {n[1]['id']: n[0] for n in nodes}
    if target_id not in by_id:
        raise PreviewError('The node is not in the canvas.')
    incoming = {}
    for e in edges:
        src = by_id.get((e.get('source') or {}).get('node'))
        tgt = by_id.get((e.get('target') or {}).get('node'))
        if src is not None and tgt is not None:
            incoming.setdefault(tgt, set()).add(src)
    target = by_id[target_id]
    included = {target}
    pending = [target]
    while pending:
        for src in incoming.get(pending.pop(), ()):
            if src not in included:
                included.add(src)
                pending.append(src)
    for n in nodes:
        if n[0] in included and n[1].get('type') in STATEFUL_INPUTS:
            raise PreviewError(
                'The preview cannot run %s: it remembers how far it has downloaded and the next real run '
                'would skip data. Run the whole process instead.' % n[1].get('type'))
    return target, included, incoming


def _tables(result):
    """Tablas (no ficheros ráster o de modelo) del resultado de un nodo."""
    out = []
    for item in (result if isinstance(result, (list, tuple)) else [result]):
        if isinstance(item, (list, tuple)):
            out.extend(_tables(item))
        elif isinstance(item, str) and not etl_raster.is_artifact_ref(item):
            out.append(item)
    return out


def limit_tables(result, limit=None):
    """Deja solo las primeras `limit` filas de cada tabla del resultado de un nodo."""
    limit = limit or ETL_PREVIEW_ROWS
    tables = _tables(result)
    if not tables:
        return
    conn = psycopg2.connect(
        user=GEOETL_DB['user'], password=GEOETL_DB['password'],
        host=GEOETL_DB['host'], port=GEOETL_DB['port'],
        database=GEOETL_DB['database'],
    )
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            for table in tables:
                ref = '"%s"."%s"' % (GEOETL_DB['schema'].replace('"', '""'), table.replace('"', '""'))
                cur.execute('SELECT to_regclass(%s) IS NOT NULL', [ref])
                if not cur.fetchone()[0]:
                    continue
                ident = sql.SQL('{}.{}').format(sql.Identifier(GEOETL_DB['schema']), sql.Identifier(table))
                cur.execute(sql.SQL('DELETE FROM {t} WHERE ctid NOT IN (SELECT ctid FROM {t} LIMIT %s)').format(
                    t=ident), [limit])
    finally:
        conn.close()


def publish(node_json, tables, run_key, ttl_hours):
    """Publica las tablas en una sesión nueva del Visualizer. Devuelve la sesión, o None si no hay tablas."""
    from . import etl_tasks
    from .models import ETLVisualizerSession

    tables = _tables(tables)
    if not tables:
        return None
    session = ETLVisualizerSession.objects.create(
        run_key=run_key[:300],
        expires_at=timezone.now() + timedelta(hours=ttl_hours),
    )
    title = ' · '.join(x for x in (node_json.get('alias') or '', node_json.get('type') or '') if x)
    for i, table in enumerate(tables):
        etl_tasks.output_Visualizer({
            'id': node_json['id'],
            'data': [table],
            '_session_id': str(session.session_id),
            '_layer_order': i,
            'layer-name': title if len(tables) == 1 else '%s · %s' % (title, i + 1),
            'layer-group': LAYER_GROUP,
        })
    return session
