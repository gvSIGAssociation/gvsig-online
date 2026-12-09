# -*- coding: utf-8 -*-
"""Lo que el GeoPackage no conserva de una tabla PostGIS, y cómo recuperarlo.

Al pasar por GPKG se pierden:
  - tipos: numeric(10,2) → double precision, jsonb → json, text → varchar,
    text[] → texto con el formato de listas de GDAL «(2:a,b)»;
  - valores por defecto;
  - índices (salvo el espacial, que crea GDAL).

describe_table() lo anota al exportar (va en project.json, layer_entry['table_schema'])
y restore_table_details() lo aplica al importar sobre la tabla recién cargada.

Todo lo que viene del paquete se trata como no fiable: los tipos y los valores
por defecto solo se aplican si encajan en listas blancas estrictas, los nombres
van siempre como identificadores escapados y cada cambio se hace en su propio
SAVEPOINT (si uno falla, se avisa y se sigue con el resto).
"""
import logging
import re

LOG = logging.getLogger('gvsigol')

_BASE_TYPE = (
    r'(?:smallint|integer|bigint|real|double precision|boolean|date|interval|text|uuid|json|jsonb|bytea'
    r'|numeric(?:\(\d{1,4}(?:,\d{1,4})?\))?'
    r'|character varying(?:\(\d{1,6}\))?|character(?:\(\d{1,6}\))?'
    r'|time(?:\(\d\))?(?: with(?:out)? time zone)?'
    r'|timestamp(?:\(\d\))?(?: with(?:out)? time zone)?)'
)
_ALLOWED_TYPE = re.compile(r'^%s(?:\[\])*$' % _BASE_TYPE)

# Valores por defecto constantes: números, literales con conversión de tipo,
# booleanos y funciones de fecha/uuid. Nada de nextval() (secuencias de otra
# tabla) ni expresiones arbitrarias.
_SAFE_DEFAULT = re.compile(
    r"^(?:-?\d+(?:\.\d+)?|true|false|null"
    r"|now\(\)|current_(?:timestamp|date|time)|localtimestamp|gen_random_uuid\(\)"
    r"|'(?:[^'\\]|'')*'(?:::[a-z][a-z0-9 _(),]*(?:\[\])*)?)$",
    re.IGNORECASE,
)
_INDEX_METHODS = ('btree', 'hash', 'gin', 'gist', 'brin', 'spgist')

# Lista de GDAL guardada como texto: «(3:a,b,c)».
# (Llaves dobladas: es una plantilla de psycopg2.sql.SQL.format.)
_GDAL_LIST_SQL = r"('{{' || regexp_replace({}, '^\(\d+:(.*)\)$', '\1') || '}}')"


def type_allowed(type_name):
    return bool(type_name) and bool(_ALLOWED_TYPE.match(type_name.strip().lower()))


def default_allowed(expr):
    return bool(expr) and bool(_SAFE_DEFAULT.match(expr.strip()))


# ── Lectura ──────────────────────────────────────────────────────────────────

_COLUMNS_SQL = """
SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
       pg_get_expr(d.adbin, d.adrelid)
FROM pg_attribute a
LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
WHERE a.attrelid = to_regclass(format('%%I.%%I', %s, %s))
  AND a.attnum > 0 AND NOT a.attisdropped
ORDER BY a.attnum
"""

_INDEXES_SQL = """
SELECT i.indisprimary, i.indisunique, am.amname,
       (i.indexprs IS NULL AND i.indpred IS NULL) AS plain,
       ARRAY(
           SELECT att.attname
           FROM unnest(i.indkey) WITH ORDINALITY AS k(attnum, pos)
           JOIN pg_attribute att ON att.attrelid = i.indrelid AND att.attnum = k.attnum
           ORDER BY k.pos
       ) AS cols
FROM pg_index i
JOIN pg_class c ON c.oid = i.indexrelid
JOIN pg_am am ON am.oid = c.relam
WHERE i.indrelid = to_regclass(format('%%I.%%I', %s, %s))
"""


def _read_columns(cursor, schema, table):
    cursor.execute(_COLUMNS_SQL, [schema, table])
    return [
        {'name': r[0], 'type': r[1], 'not_null': bool(r[2]), 'default': r[3]}
        for r in cursor.fetchall()
    ]


def _read_indexes(cursor, schema, table):
    cursor.execute(_INDEXES_SQL, [schema, table])
    out = []
    for primary, unique, method, plain, cols in cursor.fetchall():
        out.append({
            'primary': bool(primary),
            'unique': bool(unique),
            'method': method,
            'plain': bool(plain),
            'columns': list(cols or []),
        })
    return out


def describe_table(cursor, schema, table):
    """Estructura de la tabla de origen que el GPKG no conserva."""
    columns = _read_columns(cursor, schema, table)
    if not columns:
        return None
    indexes = _read_indexes(cursor, schema, table)
    pk = next((ix['columns'] for ix in indexes if ix['primary']), [])
    return {
        'pk': pk,
        'columns': columns,
        'indexes': [
            {'columns': ix['columns'], 'unique': ix['unique'], 'method': ix['method']}
            for ix in indexes
            if not ix['primary'] and ix['plain'] and ix['columns']
        ],
    }


# ── Restauración ─────────────────────────────────────────────────────────────

def _run(cursor, statement, params=None):
    """Ejecuta en un SAVEPOINT; devuelve el error (texto) o None.

    En una conexión con autocommit cada sentencia ya es su propia transacción.
    """
    if getattr(cursor.connection, 'autocommit', False):
        try:
            cursor.execute(statement, params)
        except Exception as ex:
            return str(ex).strip().splitlines()[0] if str(ex).strip() else ex.__class__.__name__
        return None
    cursor.execute('SAVEPOINT pkg_table_ddl')
    try:
        cursor.execute(statement, params)
    except Exception as ex:
        cursor.execute('ROLLBACK TO SAVEPOINT pkg_table_ddl')
        return str(ex).strip().splitlines()[0] if str(ex).strip() else ex.__class__.__name__
    cursor.execute('RELEASE SAVEPOINT pkg_table_ddl')
    return None


def _type_change_sql(schema, table, column, new_type, current_type):
    from psycopg2 import sql as pgsql

    col = pgsql.Identifier(column)
    is_array = new_type.endswith('[]')
    from_text = current_type.startswith(('character varying', 'text', 'character'))
    if is_array and from_text:
        # GDAL guardó la lista como «(n:a,b)»; se pasa a literal de array.
        using = pgsql.SQL(_GDAL_LIST_SQL).format(col)
        using = pgsql.SQL('CASE WHEN {c} IS NULL THEN NULL ELSE {u}::{t} END').format(
            c=col, u=using, t=pgsql.SQL(new_type),
        )
    else:
        using = pgsql.SQL('{}::{}').format(col, pgsql.SQL(new_type))
    return pgsql.SQL('ALTER TABLE {}.{} ALTER COLUMN {} TYPE {} USING {}').format(
        pgsql.Identifier(schema), pgsql.Identifier(table), col, pgsql.SQL(new_type), using,
    )


def restore_table_details(cursor, schema, table, desc, geometry_column=None):
    """Aplica tipos, valores por defecto e índices de *desc* a la tabla cargada.

    Devuelve {'applied': [...], 'warnings': [...]} (textos cortos para el informe).
    El llamador hace el commit.
    """
    from psycopg2 import sql as pgsql

    result = {'applied': [], 'warnings': []}
    if not isinstance(desc, dict):
        return result
    current = {c['name']: c for c in _read_columns(cursor, schema, table)}
    if not current:
        return result
    pk = set(desc.get('pk') or [])
    skip = set(pk)
    if geometry_column:
        skip.add(geometry_column)
    rel = (pgsql.Identifier(schema), pgsql.Identifier(table))

    for col in desc.get('columns') or []:
        name = col.get('name')
        if not isinstance(name, str) or name in skip or name not in current:
            continue
        cur = current[name]
        new_type = (col.get('type') or '').strip().lower()
        if new_type and new_type != (cur['type'] or '').lower():
            if 'geometry' in new_type or 'geography' in new_type:
                pass
            elif not type_allowed(new_type):
                result['warnings'].append('%s: type %s not restored' % (name, new_type[:60]))
            else:
                err = _run(cursor, _type_change_sql(schema, table, name, new_type, cur['type'] or ''))
                if err:
                    result['warnings'].append('%s: could not change type to %s (%s)' % (name, new_type, err))
                else:
                    result['applied'].append('%s %s' % (name, new_type))
        default = col.get('default')
        if default and not cur.get('default'):
            if default_allowed(default):
                err = _run(cursor, pgsql.SQL('ALTER TABLE {}.{} ALTER COLUMN {} SET DEFAULT {}').format(
                    *rel, pgsql.Identifier(name), pgsql.SQL(default),
                ))
                if err:
                    result['warnings'].append('%s: default not restored (%s)' % (name, err))
                else:
                    result['applied'].append('%s default' % name)
            else:
                result['warnings'].append('%s: default %s not restored' % (name, default[:60]))

    existing = {
        (tuple(ix['columns']), ix['unique']) for ix in _read_indexes(cursor, schema, table)
    }
    for ix in desc.get('indexes') or []:
        cols = ix.get('columns') or []
        method = (ix.get('method') or 'btree').lower()
        unique = bool(ix.get('unique'))
        if (
            not cols
            or not all(isinstance(c, str) and c in current for c in cols)
            or method not in _INDEX_METHODS
            or (geometry_column and geometry_column in cols and method == 'gist')
            or (tuple(cols), unique) in existing
            or (tuple(cols), True) in existing
        ):
            continue
        stmt = pgsql.SQL('CREATE {}INDEX ON {}.{} USING {} ({})').format(
            pgsql.SQL('UNIQUE ' if unique else ''), *rel, pgsql.SQL(method),
            pgsql.SQL(', ').join(pgsql.Identifier(c) for c in cols),
        )
        err = _run(cursor, stmt)
        if err:
            result['warnings'].append('index (%s): %s' % (', '.join(cols), err))
        else:
            result['applied'].append('index (%s)' % ', '.join(cols))
            existing.add((tuple(cols), unique))
    return result


def reset_pk_sequence(cursor, schema, table):
    """Pone la secuencia de la clave primaria por encima del mayor valor cargado.

    Necesario al añadir filas con sus FID originales (-preserve_fid): la
    secuencia no avanza y el siguiente alta chocaría con una fila existente.
    """
    from psycopg2 import sql as pgsql

    indexes = _read_indexes(cursor, schema, table)
    pk = next((ix['columns'] for ix in indexes if ix['primary']), [])
    if len(pk) != 1:
        return False
    cursor.execute(
        "SELECT pg_get_serial_sequence(format('%%I.%%I', %s, %s), %s)", [schema, table, pk[0]]
    )
    row = cursor.fetchone()
    seq = row[0] if row else None
    if not seq:
        return False
    cursor.execute(
        pgsql.SQL('SELECT setval(%s, GREATEST(COALESCE(MAX({c}), 0), 1), MAX({c}) IS NOT NULL) FROM {s}.{t}').format(
            c=pgsql.Identifier(pk[0]), s=pgsql.Identifier(schema), t=pgsql.Identifier(table),
        ),
        [seq],
    )
    return True
