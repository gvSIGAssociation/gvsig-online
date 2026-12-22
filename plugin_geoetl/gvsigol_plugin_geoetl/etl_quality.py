"""Nodo «Comprobar datos» (trans_CheckData): reglas de calidad antes de escribir.

El nodo deja pasar la tabla tal cual (en una copia) si los datos son razonables. Reglas, todas opcionales:

  min-rows        mínimo de filas
  null-rules      [{column, max-pct}]: porcentaje máximo de nulos (o texto vacío) por columna
  geom-valid      'true': geometrías válidas y no vacías
  geom-type       tipo esperado: POINT, LINESTRING o POLYGON (también sus MULTI)
  unique-columns  columnas cuya combinación no se puede repetir
  max-change-pct  variación máxima de filas respecto a la última vez que pasaron los datos por este nodo
  on-fail         'stop' (por defecto) para el proceso antes de escribir; 'warn' sigue y avisa

Con 'warn', los avisos se juntan durante la ejecución (warnings()) y el motor los añade al mensaje final y
los manda al email y al endpoint configurados para los errores.

La referencia de la variación se guarda por proceso y nodo (ETLcheckBaseline) y solo se mueve cuando los
datos siguen adelante: un «parar» no la cambia, así la siguiente ejecución se compara con los últimos datos
buenos. Un canvas sin guardar no tiene referencia.

En la vista previa el nodo deja pasar los datos sin comprobar: con 100 filas de muestra las reglas de
recuento no tienen sentido y la vista previa no debe mover la referencia.
"""
import logging

import psycopg2
from psycopg2 import sql

from .settings import GEOETL_DB

logger = logging.getLogger('gvsigol')

GEOM_TYPES = ('POINT', 'LINESTRING', 'POLYGON')
STOP = 'stop'
WARN = 'warn'

_warnings = []


class DataCheckFailed(Exception):
    """Una o varias reglas no se cumplen y el nodo está configurado para parar el proceso."""


def reset_warnings():
    del _warnings[:]


def warnings():
    return list(_warnings)


def _optional_number(value, cast=float):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return cast(str(value).replace(',', '.') if cast is float else value)
    except (TypeError, ValueError):
        raise ValueError('Invalid number in the data check: %r' % (value,))


def parse_rules(params):
    """Reglas normalizadas a partir de los parámetros del nodo. Lanza ValueError si algo no es válido."""
    rules = {
        'min_rows': _optional_number(params.get('min-rows'), int),
        'nulls': [],
        'geom_valid': str(params.get('geom-valid') or '').lower() in ('true', '1', 'on', 'yes'),
        'geom_type': (params.get('geom-type') or '').upper(),
        'unique': [c for c in (params.get('unique-columns') or []) if c],
        'max_change_pct': _optional_number(params.get('max-change-pct')),
        'on_fail': WARN if params.get('on-fail') == WARN else STOP,
    }
    if rules['min_rows'] is not None and rules['min_rows'] < 0:
        raise ValueError('The minimum number of rows cannot be negative.')
    if rules['geom_type'] and rules['geom_type'] not in GEOM_TYPES:
        raise ValueError('Unknown geometry type: %s' % rules['geom_type'])
    if rules['max_change_pct'] is not None and rules['max_change_pct'] < 0:
        raise ValueError('The maximum change cannot be negative.')
    for rule in params.get('null-rules') or []:
        if not isinstance(rule, dict) or not rule.get('column'):
            continue
        pct = _optional_number(rule.get('max-pct'))
        if pct is None:
            continue
        if pct < 0 or pct > 100:
            raise ValueError('The percentage of empty values must be between 0 and 100.')
        rules['nulls'].append({'column': rule['column'], 'max_pct': pct})
    return rules


def _fmt_pct(value):
    text = ('%.2f' % value).rstrip('0').rstrip('.')
    return text + ' %'


def _connect():
    return psycopg2.connect(user=GEOETL_DB['user'], password=GEOETL_DB['password'], host=GEOETL_DB['host'],
                            port=GEOETL_DB['port'], database=GEOETL_DB['database'])


def _columns(cur, table):
    cur.execute(
        'SELECT column_name, udt_name FROM information_schema.columns '
        'WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position',
        (GEOETL_DB['schema'], table))
    return [(row[0], row[1]) for row in cur.fetchall()]


def evaluate(cur, table, rules, previous_count=None):
    """Comprueba las reglas sobre `table`. Devuelve (filas, [problemas])."""
    schema = GEOETL_DB['schema']
    tbl = sql.SQL('{}.{}').format(sql.Identifier(schema), sql.Identifier(table))
    columns = _columns(cur, table)
    names = [c[0] for c in columns]
    problems = []

    cur.execute(sql.SQL('SELECT count(*) FROM {}').format(tbl))
    rows = cur.fetchone()[0]

    if rules['min_rows'] is not None and rows < rules['min_rows']:
        problems.append('%s rows, at least %s expected' % (rows, rules['min_rows']))

    for rule in rules['nulls']:
        column = rule['column']
        if column not in names:
            problems.append('column "%s" not found' % column)
            continue
        udt = dict(columns)[column]
        empty = sql.SQL('{c} IS NULL').format(c=sql.Identifier(column))
        if udt in ('text', 'varchar', 'bpchar'):
            empty = sql.SQL("({c} IS NULL OR btrim({c}) = '')").format(c=sql.Identifier(column))
        cur.execute(sql.SQL('SELECT count(*) FILTER (WHERE {}) FROM {}').format(empty, tbl))
        nulls = cur.fetchone()[0]
        pct = (100.0 * nulls / rows) if rows else 0.0
        if pct > rule['max_pct']:
            problems.append('column "%s" has %s empty values (%s), at most %s allowed' % (
                column, nulls, _fmt_pct(pct), _fmt_pct(rule['max_pct'])))

    if rules['geom_valid'] or rules['geom_type']:
        geoms = [c[0] for c in columns if c[1] == 'geometry']
        if not geoms:
            problems.append('the data has no geometry column')
        else:
            geom = sql.Identifier(geoms[0])
            if rules['geom_valid']:
                cur.execute(sql.SQL(
                    'SELECT count(*) FILTER (WHERE {g} IS NULL OR ST_IsEmpty({g})), '
                    'count(*) FILTER (WHERE {g} IS NOT NULL AND NOT ST_IsEmpty({g}) AND NOT ST_IsValid({g})) '
                    'FROM {t}').format(g=geom, t=tbl))
                missing, invalid = cur.fetchone()
                if invalid:
                    problems.append('%s invalid geometries' % invalid)
                if missing:
                    problems.append('%s rows without geometry' % missing)
            if rules['geom_type']:
                cur.execute(sql.SQL(
                    "SELECT count(*) FILTER (WHERE {g} IS NOT NULL AND "
                    "replace(upper(GeometryType({g})), 'MULTI', '') <> %s) FROM {t}").format(g=geom, t=tbl),
                    (rules['geom_type'],))
                other = cur.fetchone()[0]
                if other:
                    problems.append('%s geometries are not of type %s' % (other, rules['geom_type']))

    if rules['unique']:
        missing = [c for c in rules['unique'] if c not in names]
        if missing:
            problems.append('column "%s" not found' % '", "'.join(missing))
        else:
            cols = sql.SQL(', ').join(sql.Identifier(c) for c in rules['unique'])
            cur.execute(sql.SQL(
                'SELECT count(*), coalesce(sum(n), 0) FROM '
                '(SELECT count(*) AS n FROM {t} GROUP BY {c} HAVING count(*) > 1) AS d').format(t=tbl, c=cols))
            groups, repeated = cur.fetchone()
            if groups:
                problems.append('%s values of %s are repeated (%s rows)' % (groups, ', '.join(rules['unique']), repeated))

    if rules['max_change_pct'] is not None and previous_count:
        change = 100.0 * abs(rows - previous_count) / previous_count
        if change > rules['max_change_pct']:
            problems.append('%s rows instead of %s last time (%s change, at most %s allowed)' % (
                rows, previous_count, _fmt_pct(change), _fmt_pct(rules['max_change_pct'])))

    return rows, problems


def _baseline(id_ws, node_id):
    if not id_ws:
        return None
    from .models import ETLcheckBaseline
    return ETLcheckBaseline.objects.filter(id_ws=id_ws, node_id=str(node_id)).values_list('row_count', flat=True).first()


def _save_baseline(id_ws, node_id, rows):
    if not id_ws:
        return
    from django.utils import timezone
    from .models import ETLcheckBaseline
    ETLcheckBaseline.objects.update_or_create(
        id_ws=id_ws, node_id=str(node_id), defaults={'row_count': rows, 'updated_at': timezone.now()})


def _copy(cur, source, target):
    schema = GEOETL_DB['schema']
    cur.execute(sql.SQL('DROP TABLE IF EXISTS {}.{}').format(sql.Identifier(schema), sql.Identifier(target)))
    cur.execute(sql.SQL('CREATE TABLE {}.{} AS TABLE {}.{}').format(
        sql.Identifier(schema), sql.Identifier(target), sql.Identifier(schema), sql.Identifier(source)))


def run(dicc):
    """Ejecución del nodo. Devuelve la tabla de salida (una copia de la de entrada)."""
    source = dicc['data'][0]
    target = dicc['id']
    rules = parse_rules(dicc)
    preview = bool(dicc.get('_preview'))
    id_ws = dicc.get('id_ws') if not preview else None

    conn = _connect()
    try:
        cur = conn.cursor()
        if not preview:
            # La referencia va por el id corto del nodo (n3): el id largo cambia cada vez que se abre el proceso
            node_key = dicc.get('_node_key') or target
            rows, problems = evaluate(cur, source, rules, previous_count=_baseline(id_ws, node_key))
            if problems:
                message = 'Data check failed: ' + '; '.join(problems) + '.'
                if rules['on_fail'] == STOP:
                    conn.rollback()
                    raise DataCheckFailed(message)
                _warnings.append('%s (%s)' % (message, dicc.get('_alias') or target))
                logger.warning('ETL data check %s: %s', target, message)
            _save_baseline(id_ws, node_key, rows)
        _copy(cur, source, target)
        conn.commit()
    finally:
        conn.close()
    return [target]
