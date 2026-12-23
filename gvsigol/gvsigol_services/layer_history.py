# -*- coding: utf-8 -*-
'''
    gvSIG Online.
    Copyright (C) 2010-2026 SCOLAB.

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU Affero General Public License as
    published by the Free Software Foundation, either version 3 of the
    License, or (at your option) any later version.
'''
"""
Histórico de cambios de las capas (trigger de base de datos).

Cada capa con el histórico activo tiene su propia tabla en el esquema
``gvsigol_history`` de la base de datos de su conexión. Los triggers de la
capa guardan, en la misma transacción que la edición, la versión ANTERIOR de
cada registro:

- INSERT: solo la clave primaria (old_row NULL).
- UPDATE: la fila tal como estaba antes (jsonb, geometría en EWKB hex).
- DELETE: la fila borrada.

Con eso se reconstruye la capa en cualquier fecha T: un registro sin cambios
posteriores a T está como ahora; uno con cambios estaba como dice ``old_row``
del primer cambio posterior a T; si ese cambio es un INSERT no existía.

Los triggers son por sentencia (FOR EACH STATEMENT) con tablas de transición,
para que una edición masiva sea un solo INSERT ... SELECT. PostgreSQL no admite
tablas de transición en un trigger con varios eventos, así que se crean tres
triggers (INSERT, UPDATE, DELETE) que llaman a la misma función.

El usuario sale de ``gvsigol.user`` (lo fija gvsigol_core.db_session_user en
las conexiones del backend) y la etiqueta de la operación de ``gvsigol.label``
(ver :func:`set_operation_label`).
"""
import datetime
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import uuid

from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext as _
import psycopg2
import psycopg2.extensions
from psycopg2 import sql as sqlbuilder

logger = logging.getLogger('gvsigol')

HISTORY_SCHEMA = 'gvsigol_history'
HISTORY_FUNCTION = 'log_changes'
# Estructura (columnas) de cada tabla con histórico, anotada cada vez que cambia
COLUMNS_LOG = 'columns_log'
# Definición y configuración de las columnas que borra gvSIG Online, para recuperarlas igual
DROPPED_FIELDS = 'dropped_fields'
# Periodos en los que el historial de una tabla estuvo desactivado (huecos)
HISTORY_GAPS = 'history_gaps'
# Recursos multimedia (LayerResource) añadidos y quitados en las capas con historial
RESOURCE_LOG = 'resource_log'
# Copias de los ficheros de los recursos quitados (para poder recuperarlos), en MEDIA_ROOT
RESOURCE_COPIES_DIR = 'layer_history_resources'
RESOURCE_ADDED_LABEL = 'Recurso multimedia añadido: {}'
RESOURCE_DELETED_LABEL = 'Recurso multimedia eliminado: {}'
_local = threading.local()
LABEL_SETTING = 'gvsigol.label'
USER_SETTING = 'gvsigol.user'

# Un trigger por evento: (sufijo del nombre, evento, cláusula REFERENCING)
TRIGGER_EVENTS = (
    ('ins', 'INSERT', 'REFERENCING NEW TABLE AS new_rows'),
    ('upd', 'UPDATE', 'REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows'),
    ('del', 'DELETE', 'REFERENCING OLD TABLE AS old_rows'),
)
TRIGGER_PREFIX = 'gvsigol_history_'

PG_IDENTIFIER_MAX = 63


class LayerHistoryError(Exception):
    pass


def control_fields():
    """Campos de control que no cuentan como cambio (se ignoran al comparar)."""
    return [
        getattr(settings, 'VERSION_FIELD', 'feat_version_gvol'),
        getattr(settings, 'DATE_FIELD', 'feat_date_gvol'),
        'modified_by',
        'last_modification',
    ]


def _short_identifier(base, suffix=''):
    """Recorta un identificador a 63 caracteres manteniéndolo único con un hash."""
    name = base + suffix
    if len(name) <= PG_IDENTIFIER_MAX:
        return name
    digest = hashlib.md5(base.encode('utf-8')).hexdigest()[:8]
    keep = PG_IDENTIFIER_MAX - len(suffix) - len(digest) - 1
    return base[:keep] + '_' + digest + suffix


def history_table_name(schema, table):
    return _short_identifier('{}__{}'.format(schema, table))


def trigger_names():
    return [TRIGGER_PREFIX + suffix for suffix, _evt, _ref in TRIGGER_EVENTS]


def _postgis_schema(cursor):
    cursor.execute("""
        SELECT n.nspname FROM pg_extension e
        JOIN pg_namespace n ON n.oid = e.extnamespace
        WHERE e.extname = 'postgis'""")
    row = cursor.fetchone()
    return row[0] if row else None


# Variables de plantilla del código del disparador de histórico
PLACEHOLDERS = ('{history_schema}', '{st_asewkb}', '{control_fields}')


def default_function_code():
    """
    Código PL/pgSQL por defecto del disparador "Histórico de cambios" (ConnectionTrigger.sql_code).
    Se puede ver, editar y copiar a otras conexiones desde la configuración de la conexión.
    """
    return _FUNCTION_BODY.strip() + '\n'


def function_name(trigger):
    """Función del histórico en gvsigol_history: una por disparador (las copias no se pisan)."""
    safe = re.sub(r'[^a-z0-9_]', '_', (trigger.name or 'history').lower())
    return _short_identifier('fn_' + safe)


def render_function_code(conn, code, postgis_schema):
    ewkb = sqlbuilder.SQL('{}.st_asewkb').format(
        sqlbuilder.Identifier(postgis_schema or 'public')).as_string(conn)
    ctrl = sqlbuilder.SQL('ARRAY[{}]::text[]').format(
        sqlbuilder.SQL(', ').join([sqlbuilder.Literal(c) for c in control_fields()])).as_string(conn)
    schema = sqlbuilder.Identifier(HISTORY_SCHEMA).as_string(conn)
    return code.replace('{history_schema}', schema).replace('{st_asewkb}', ewkb) \
               .replace('{control_fields}', ctrl)


def function_sql(conn, postgis_schema, code=None, func_name=HISTORY_FUNCTION):
    """
    CREATE OR REPLACE de la función del histórico con el código del disparador.

    La función es SECURITY DEFINER para que también se registren las ediciones de
    otros roles de base de datos (QGIS, ETL...) que no tienen permiso sobre el
    histórico; por eso las funciones de PostGIS van cualificadas con su esquema.
    """
    body = render_function_code(conn, code or default_function_code(), postgis_schema)
    return sqlbuilder.SQL(
        'CREATE OR REPLACE FUNCTION {schema}.{func}() RETURNS trigger '
        'LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public '
        'AS {body}').format(
            schema=sqlbuilder.Identifier(HISTORY_SCHEMA),
            func=sqlbuilder.Identifier(func_name),
            body=sqlbuilder.Literal(body))


_FUNCTION_BODY = """
-- Histórico de cambios de gvSIG Online: guarda la versión ANTERIOR de cada registro
-- en la tabla de histórico de la capa (esquema gvsigol_history).
--
-- Se instala como tres triggers AFTER ... FOR EACH STATEMENT (INSERT, UPDATE y DELETE)
-- con tablas de transición: new_rows (INSERT/UPDATE) y old_rows (UPDATE/DELETE).
-- Argumentos: TG_ARGV[0] tabla de histórico, TG_ARGV[1] clave primaria,
-- TG_ARGV[2] columnas geométricas separadas por comas.
-- Variables de plantilla: {history_schema}, {st_asewkb}, {control_fields}.
-- El usuario sale de gvsigol.user y la etiqueta de la operación de gvsigol.label.
-- Si las columnas de la tabla han cambiado desde la última anotación, se anotan en
-- {history_schema}.columns_log. gvSIG Online anota él mismo cada cambio de columnas que
-- hace, así que si aquí se ve una diferencia es que la estructura se cambió por fuera
-- (pgAdmin, QGIS...): se anota como no controlada (tracked = false). Esos cambios no se
-- revierten al restaurar; se avisa de ellos.
DECLARE
    htable text := TG_ARGV[0];
    pkcol text := TG_ARGV[1];
    geoms text[] := CASE WHEN coalesce(TG_ARGV[2], '') = '' THEN ARRAY[]::text[]
                         ELSE string_to_array(TG_ARGV[2], ',') END;
    usr text := coalesce(nullif(current_setting('gvsigol.user', true), ''), session_user::text);
    lbl text := nullif(current_setting('gvsigol.label', true), '');
    -- Campos de control: cambiar solo estos no cuenta como cambio
    ctrl text[] := {control_fields};
    oexpr text := 'to_jsonb(o)';
    nexpr text := 'to_jsonb(n)';
    g text;
    cols jsonb;
BEGIN
    -- Estructura actual: [posición, nombre, tipo] de cada columna
    SELECT jsonb_agg(jsonb_build_array(a.attnum, a.attname::text, format_type(a.atttypid, a.atttypmod))
                     ORDER BY a.attnum)
      INTO cols
      FROM pg_attribute a
     WHERE a.attrelid = TG_RELID AND a.attnum > 0 AND NOT a.attisdropped;
    IF cols IS DISTINCT FROM (SELECT c.columns FROM {history_schema}.columns_log c
                              WHERE c.hist_table = htable ORDER BY c.id DESC LIMIT 1) THEN
        INSERT INTO {history_schema}.columns_log (hist_table, columns, tracked) VALUES (htable, cols, false);
    END IF;

    -- Las geometrías se guardan en EWKB hexadecimal (se recuperan exactas)
    FOREACH g IN ARRAY geoms LOOP
        oexpr := oexpr || format(' || jsonb_build_object(%L, encode({st_asewkb}(o.%I), ''hex''))', g, g);
        nexpr := nexpr || format(' || jsonb_build_object(%L, encode({st_asewkb}(n.%I), ''hex''))', g, g);
    END LOOP;

    IF TG_OP = 'INSERT' THEN
        -- Alta: solo la clave
        EXECUTE format(
            'INSERT INTO {history_schema}.%I (pk, op, usr, label) '
            'SELECT to_jsonb(n)->>%L, ''I'', $1, $2 FROM new_rows n',
            htable, pkcol) USING usr, lbl;
    ELSIF TG_OP = 'DELETE' THEN
        -- Borrado: la fila borrada
        EXECUTE format(
            'INSERT INTO {history_schema}.%I (pk, op, usr, label, old_row) '
            'SELECT j->>%L, ''D'', $1, $2, j FROM (SELECT %s AS j FROM old_rows o) s',
            htable, pkcol, oexpr) USING usr, lbl;
    ELSE
        -- Modificación: la fila anterior. Si cambia la clave se registra borrado + alta;
        -- si no cambia nada (salvo campos de control) no se guarda.
        EXECUTE format(
            'WITH od AS (SELECT %1$s AS j FROM old_rows o), '
            '     nd AS (SELECT %2$s AS j FROM new_rows n) '
            'INSERT INTO {history_schema}.%3$I (pk, op, usr, label, old_row) '
            'SELECT coalesce(od.j->>%4$L, nd.j->>%4$L), '
            '       CASE WHEN nd.j IS NULL THEN ''D'' WHEN od.j IS NULL THEN ''I'' ELSE ''U'' END, '
            '       $1, $2, od.j '
            'FROM od FULL JOIN nd ON (od.j->%4$L) = (nd.j->%4$L) '
            'WHERE od.j IS NULL OR nd.j IS NULL OR (od.j - $3) IS DISTINCT FROM (nd.j - $3)',
            oexpr, nexpr, htable, pkcol) USING usr, lbl, ctrl;
    END IF;
    RETURN NULL;
END;
"""

SAVE_COLUMN_FUNCTION = 'save_column_values'

# Guarda los valores de una columna antes de borrarla, como cambios 'C' (datos de
# columna) en el histórico de la tabla. Lo llama gvSIG Online antes de cada DROP COLUMN.
_SAVE_COLUMN_SQL = r"""
CREATE OR REPLACE FUNCTION {history_schema}.save_column_values(rel regclass, col text)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
DECLARE
    args text[];
    typ text;
    vexpr text;
    saved boolean;
    n integer := 0;
    usr text := coalesce(nullif(current_setting('gvsigol.user', true), ''), session_user::text);
    lbl text := nullif(current_setting('gvsigol.label', true), '');
BEGIN
    -- Tabla con histórico activo: argumentos del trigger (tabla de histórico, clave)
    SELECT string_to_array(encode(t.tgargs, 'escape'), '\000') INTO args
      FROM pg_trigger t
     WHERE t.tgrelid = rel AND t.tgname LIKE 'gvsigol\_history\_%' AND t.tgenabled <> 'D'
     LIMIT 1;
    IF args IS NULL THEN
        RETURN 0;
    END IF;
    SELECT format_type(a.atttypid, a.atttypmod) INTO typ
      FROM pg_attribute a
     WHERE a.attrelid = rel AND a.attname = col AND a.attnum > 0 AND NOT a.attisdropped;
    IF typ IS NULL OR col = args[2] THEN
        RETURN 0;
    END IF;
    -- Ya guardada en esta transacción (gvSIG Online y el event trigger)
    EXECUTE format('SELECT EXISTS (SELECT 1 FROM {history_schema}.%I '
                   'WHERE txid = txid_current() AND op = ''C'' AND old_row ? %L)', args[1], col)
       INTO saved;
    IF saved THEN
        RETURN 0;
    END IF;
    IF typ LIKE 'geometry%' THEN
        vexpr := format('to_jsonb(encode({st_asewkb}(t.%I), ''hex''))', col);
    ELSE
        vexpr := format('to_jsonb(t.%I)', col);
    END IF;
    -- Solo los registros con valor: el resto se restaura vacío igualmente
    EXECUTE format(
        'INSERT INTO {history_schema}.%I (pk, op, usr, label, old_row) '
        'SELECT t.%I::text, ''C'', $1, $2, jsonb_build_object(%L, to_jsonb(t.%I), %L, %s) '
        'FROM %s t WHERE t.%I IS NOT NULL',
        args[1], args[2], args[2], args[2], col, vexpr, rel, col) USING usr, lbl;
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END;
$fn$
"""

# Código del disparador de la primera versión (antes de ser editable)
LEGACY_SQL_CODE = '-- Generado por gvSIG Online (gvsigol_services.layer_history)'


def trigger_code(trigger):
    code = (getattr(trigger, 'sql_code', None) or '').strip()
    if not code or code == LEGACY_SQL_CODE:
        return default_function_code()
    return code


def ensure_columns_log(cursor):
    """Tabla (una por base de datos) con la estructura de cada tabla con histórico."""
    ident = sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG)
    cursor.execute(sqlbuilder.SQL("""
        CREATE TABLE IF NOT EXISTS {t} (
            id bigserial PRIMARY KEY,
            hist_table text NOT NULL,
            changed_at timestamptz NOT NULL DEFAULT now(),
            txid bigint NOT NULL DEFAULT txid_current(),
            columns jsonb NOT NULL
        )""").format(t=ident))
    cursor.execute(sqlbuilder.SQL('CREATE INDEX IF NOT EXISTS {idx} ON {t} (hist_table, changed_at)').format(
        idx=sqlbuilder.Identifier(COLUMNS_LOG + '_tbl'), t=ident))
    # Usuario y etiqueta de la operación: los valores por defecto los toman de la sesión,
    # tanto si anota el trigger como gvSIG Online (así una restauración que solo cambia
    # columnas también sale en la lista de operaciones)
    if not _columns_log_has_meta(cursor):
        cursor.execute(sqlbuilder.SQL("""
            ALTER TABLE {t}
                ADD COLUMN IF NOT EXISTS usr text
                    DEFAULT coalesce(nullif(current_setting('gvsigol.user', true), ''), session_user::text),
                ADD COLUMN IF NOT EXISTS label text
                    DEFAULT nullif(current_setting('gvsigol.label', true), '')""").format(t=ident))
    # tracked = false: cambio de columnas hecho fuera de gvSIG Online (detectado después)
    if not _columns_log_has(cursor, 'tracked'):
        cursor.execute(sqlbuilder.SQL(
            'ALTER TABLE {t} ADD COLUMN IF NOT EXISTS tracked boolean NOT NULL DEFAULT true').format(t=ident))
    cursor.execute(sqlbuilder.SQL('COMMENT ON TABLE {t} IS {c}').format(
        t=ident, c=sqlbuilder.Literal(
            'gvSIG Online: columnas [posición, nombre, tipo] de cada tabla con histórico, '
            'anotadas cuando cambian (para restaurar también la estructura). tracked = false: '
            'cambio hecho fuera de gvSIG Online')))


def _columns_log_has(cursor, column):
    cursor.execute("""
        SELECT count(*) FROM pg_attribute
        WHERE attrelid = to_regclass(%s) AND attname = %s AND NOT attisdropped""",
        [sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG).as_string(cursor.connection), column])
    return cursor.fetchone()[0] == 1


def _columns_log_has_meta(cursor):
    cursor.execute("""
        SELECT count(*) FROM pg_attribute
        WHERE attrelid = to_regclass(%s) AND attname IN ('usr', 'label') AND NOT attisdropped""",
        [sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG).as_string(cursor.connection)])
    return cursor.fetchone()[0] == 2


_CURRENT_COLUMNS_SQL = """
    SELECT coalesce(jsonb_agg(jsonb_build_array(a.attnum, a.attname::text,
                                                format_type(a.atttypid, a.atttypmod)) ORDER BY a.attnum),
                    '[]'::jsonb)
    FROM pg_attribute a
    WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped"""


def current_columns(cursor, schema, table):
    """Columnas actuales de la tabla: [[posición, nombre, tipo], ...]."""
    cursor.execute(_CURRENT_COLUMNS_SQL, [
        sqlbuilder.Identifier(schema, table).as_string(cursor.connection)])
    return cursor.fetchone()[0]


def log_columns(cursor, hist_table, schema, table, tracked=True):
    """
    Anota la estructura de la tabla si ha cambiado desde la última anotación.
    ``tracked=False``: el cambio se hizo fuera de gvSIG Online (se acaba de detectar).
    """
    cursor.execute(sqlbuilder.SQL("""
        INSERT INTO {log} (hist_table, columns, tracked)
        SELECT %s, cur.cols, %s FROM ({current}) cur(cols)
        WHERE cur.cols IS DISTINCT FROM (
            SELECT c.columns FROM {log} c WHERE c.hist_table = %s ORDER BY c.id DESC LIMIT 1)""").format(
            log=sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG),
            current=sqlbuilder.SQL(_CURRENT_COLUMNS_SQL)),
        [hist_table, bool(tracked), sqlbuilder.Identifier(schema, table).as_string(cursor.connection),
         hist_table])


def log_layer_columns(layer, label=None, tracked=True):
    """
    Anota la estructura de la capa tras un cambio de columnas hecho por gvSIG Online
    (añadir, borrar o renombrar un campo), para que la fecha quede exacta aunque no
    haya ediciones después. Con ``tracked=False`` anota los cambios hechos fuera de
    gvSIG Online que se acaban de detectar. Sin histórico activo no hace nada.
    No lanza excepciones.
    """
    try:
        lct = get_layer_history(layer)
        if not lct or not lct.history_table:
            return
        with _Tx(layer) as tx:
            ensure_columns_log(tx.con.cursor)
            if label:
                set_operation_label(tx.con.cursor, label)
            log_columns(tx.con.cursor, lct.history_table, tx.schema, tx.table, tracked=tracked)
    except Exception:
        logger.exception('Error logging layer history columns')


def drop_function(trigger):
    """
    Al borrar un disparador de histórico: quita su función de la base de datos de la
    conexión (sin CASCADE: si algún trigger aún la usa, se conserva). Las tablas de
    histórico y columns_log no se tocan. Devuelve (ok, mensaje).
    """
    con = None
    try:
        con, _params = trigger.connection.get_db_connection()
        if con is None:
            return False, _('Could not connect to database')
        con.cursor.execute(sqlbuilder.SQL('DROP FUNCTION IF EXISTS {s}.{f}()').format(
            s=sqlbuilder.Identifier(HISTORY_SCHEMA), f=sqlbuilder.Identifier(function_name(trigger))))
        return True, ''
    except Exception as e:
        logger.warning('Could not drop layer history function of trigger %s: %s', trigger.pk, e)
        return False, str(e)
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def ensure_infrastructure(cursor, trigger=None):
    """Crea (idempotente) el esquema, la tabla de estructura y la función del histórico."""
    cursor.execute(sqlbuilder.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(
        sqlbuilder.Identifier(HISTORY_SCHEMA)))
    ensure_columns_log(cursor)
    postgis_schema = _postgis_schema(cursor)
    code = trigger_code(trigger) if trigger is not None else default_function_code()
    func = function_name(trigger) if trigger is not None else HISTORY_FUNCTION
    cursor.execute(function_sql(cursor.connection, postgis_schema, code, func))
    cursor.execute(render_function_code(cursor.connection, _SAVE_COLUMN_SQL, postgis_schema))
    return func


def history_table_of(cursor, schema, table):
    """Tabla de histórico de una tabla con los triggers de histórico, o None."""
    cursor.execute("""
        SELECT (string_to_array(encode(t.tgargs, 'escape'), '\\000'))[1]
        FROM pg_trigger t
        WHERE t.tgrelid = to_regclass(%s) AND t.tgname LIKE %s
        LIMIT 1""", [sqlbuilder.Identifier(schema, table).as_string(cursor.connection),
                     TRIGGER_PREFIX.replace('_', '\\_') + '%'])
    row = cursor.fetchone()
    return row[0] if row else None


def log_table_columns(cursor, schema, table, tracked=True):
    """Anota la estructura de una tabla con histórico (en la transacción en curso)."""
    hist_table = history_table_of(cursor, schema, table)
    if not hist_table:
        return
    ensure_columns_log(cursor)
    log_columns(cursor, hist_table, schema, table, tracked=tracked)


def before_columns_change(cursor, schema, table):
    """
    Antes de que gvSIG Online cambie columnas: anota como no controlado lo que se haya
    cambiado por fuera hasta ahora, para no atribuírselo a esta operación. Va en la
    transacción en curso (la de la operación).
    """
    log_table_columns(cursor, schema, table, tracked=False)


def after_columns_change(cursor, schema, table):
    """Después de que gvSIG Online cambie columnas: anota la nueva estructura (controlada)."""
    log_table_columns(cursor, schema, table, tracked=True)


def external_columns_label():
    return str(_('Column changes made outside the platform'))


def before_drop_column(cursor, schema, table, column, username=None, label=None,
                       field_conf=None, enumeration=None):
    """
    Antes de un DROP COLUMN hecho por gvSIG Online: usuario y etiqueta de la operación
    (si se dan), valores de la columna guardados en el histórico y su definición
    (NOT NULL, valor por defecto) con la configuración del campo en la capa
    (``field_conf``, ``enumeration``), para recuperarla igual.
    """
    hist_table = history_table_of(cursor, schema, table)
    if not hist_table:
        return 0
    if label:
        set_operation_label(cursor, label)
    if username:
        cursor.execute('SELECT set_config(%s, %s, true)', [USER_SETTING, username])
    save_field_definition(cursor, hist_table, schema, table, column, field_conf, enumeration)
    return save_column_values(cursor, schema, table, column)


def ensure_dropped_fields(cursor):
    """Tabla (una por base de datos) con la definición de las columnas borradas por gvSIG Online."""
    ident = sqlbuilder.Identifier(HISTORY_SCHEMA, DROPPED_FIELDS)
    cursor.execute(sqlbuilder.SQL("""
        CREATE TABLE IF NOT EXISTS {t} (
            id bigserial PRIMARY KEY,
            hist_table text NOT NULL,
            changed_at timestamptz NOT NULL DEFAULT now(),
            txid bigint NOT NULL DEFAULT txid_current(),
            name text NOT NULL,
            attnum integer,
            not_null boolean NOT NULL DEFAULT false,
            default_expr text,
            field_conf jsonb,
            enumeration jsonb
        )""").format(t=ident))
    cursor.execute(sqlbuilder.SQL('CREATE INDEX IF NOT EXISTS {idx} ON {t} (hist_table, name, changed_at)').format(
        idx=sqlbuilder.Identifier(DROPPED_FIELDS + '_tbl'), t=ident))


def _dropped_fields_exists(cursor):
    cursor.execute('SELECT to_regclass(%s) IS NOT NULL',
                   [sqlbuilder.Identifier(HISTORY_SCHEMA, DROPPED_FIELDS).as_string(cursor.connection)])
    return cursor.fetchone()[0]


def save_field_definition(cursor, hist_table, schema, table, column, field_conf=None, enumeration=None):
    """
    Guarda cómo era una columna que gvSIG Online va a borrar: NOT NULL, valor por
    defecto y configuración del campo en la capa (obligatorio, visible, editable,
    GetFeatureInfo, títulos…) y su enumeración. Debe ir en la transacción del DROP.
    """
    cursor.execute("""
        SELECT a.attnum, a.attnotnull, pg_get_expr(d.adbin, d.adrelid)
        FROM pg_attribute a
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE a.attrelid = to_regclass(%s) AND a.attname = %s AND a.attnum > 0 AND NOT a.attisdropped""",
        [sqlbuilder.Identifier(schema, table).as_string(cursor.connection), column])
    row = cursor.fetchone()
    if not row:
        return
    ensure_dropped_fields(cursor)
    cursor.execute(sqlbuilder.SQL("""
        INSERT INTO {t} (hist_table, name, attnum, not_null, default_expr, field_conf, enumeration)
        VALUES (%s, %s, %s, %s, %s, %s, %s)""").format(t=sqlbuilder.Identifier(HISTORY_SCHEMA, DROPPED_FIELDS)),
        [hist_table, column, row[0], row[1], row[2],
         json.dumps(field_conf, default=str) if field_conf else None,
         json.dumps(enumeration, default=str) if enumeration else None])


def _layer_conf(layer):
    import ast
    conf = layer.conf
    if isinstance(conf, str):
        try:
            conf = ast.literal_eval(conf) if conf else {}
        except Exception:
            conf = {}
    return conf or {}


def layer_field_meta(layer, field):
    """(configuración del campo en la capa, enumeración) de un campo, para guardarlos al borrarlo."""
    from gvsigol_services.models import LayerFieldEnumeration
    field_conf = None
    for f in _layer_conf(layer).get('fields', []):
        if f.get('name') == field:
            field_conf = dict(f)
            break
    enumeration = None
    lfe = LayerFieldEnumeration.objects.filter(layer=layer, field=field).first()
    if lfe is not None:
        enumeration = {'enumeration_id': lfe.enumeration_id, 'multiple': bool(lfe.multiple)}
    return field_conf, enumeration


def save_column_values(cursor, schema, table, column):
    """
    Guarda en el histórico los valores de una columna que se va a borrar (cambios 'C'),
    para poder recuperarlos al restaurar o al deshacer el borrado. Si la tabla no tiene
    histórico activo no hace nada. Debe ir en la misma transacción que el DROP COLUMN.
    """
    cursor.execute('SELECT to_regprocedure(%s) IS NOT NULL',
                   ['{}.{}(regclass,text)'.format(HISTORY_SCHEMA, SAVE_COLUMN_FUNCTION)])
    if not cursor.fetchone()[0]:
        return 0
    cursor.execute(sqlbuilder.SQL('SELECT {s}.{f}(%s::regclass, %s)').format(
        s=sqlbuilder.Identifier(HISTORY_SCHEMA), f=sqlbuilder.Identifier(SAVE_COLUMN_FUNCTION)),
        [sqlbuilder.Identifier(schema, table).as_string(cursor.connection), column])
    return cursor.fetchone()[0]


def create_history_table(cursor, hist_table, src_schema, src_table):
    ident = sqlbuilder.Identifier(HISTORY_SCHEMA, hist_table)
    cursor.execute(sqlbuilder.SQL("""
        CREATE TABLE IF NOT EXISTS {t} (
            id bigserial PRIMARY KEY,
            pk text NOT NULL,
            op char(1) NOT NULL,
            changed_at timestamptz NOT NULL DEFAULT now(),
            txid bigint NOT NULL DEFAULT txid_current(),
            usr text,
            label text,
            old_row jsonb
        )""").format(t=ident))
    ensure_history_ops(cursor, hist_table)
    for suffix, cols in (('_chg', ['changed_at']), ('_pk', ['pk', 'changed_at']), ('_tx', ['txid'])):
        cursor.execute(sqlbuilder.SQL('CREATE INDEX IF NOT EXISTS {idx} ON {t} ({cols})').format(
            idx=sqlbuilder.Identifier(_short_identifier(hist_table, suffix)),
            t=ident,
            cols=sqlbuilder.SQL(', ').join([sqlbuilder.Identifier(c) for c in cols])))
    cursor.execute(sqlbuilder.SQL('COMMENT ON TABLE {t} IS {c}').format(
        t=ident,
        c=sqlbuilder.Literal('gvSIG Online: histórico de cambios de {}.{}'.format(src_schema, src_table))))


HISTORY_OPS = ('I', 'U', 'D', 'C')


def ensure_history_ops(cursor, hist_table):
    """
    Operaciones admitidas en la tabla de histórico: I alta, U modificación, D borrado
    y C datos de una columna borrada. Sustituye la restricción de las tablas creadas
    antes de existir 'C'.
    """
    ident = sqlbuilder.Identifier(HISTORY_SCHEMA, hist_table)
    name = _short_identifier(hist_table, '_op_check')
    cursor.execute("""
        SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid = %s::regclass AND contype = 'c'""", [ident.as_string(cursor.connection)])
    found = False
    for conname, definition in cursor.fetchall():
        if 'op' not in definition:
            continue
        if conname == name and "'C'" in definition:
            found = True
            continue
        cursor.execute(sqlbuilder.SQL('ALTER TABLE {t} DROP CONSTRAINT {c}').format(
            t=ident, c=sqlbuilder.Identifier(conname)))
    if not found:
        cursor.execute(sqlbuilder.SQL('ALTER TABLE {t} ADD CONSTRAINT {c} CHECK (op IN ({ops}))').format(
            t=ident, c=sqlbuilder.Identifier(name),
            ops=sqlbuilder.SQL(', ').join([sqlbuilder.Literal(o) for o in HISTORY_OPS])))


def drop_triggers(cursor, schema, table):
    for name in trigger_names():
        cursor.execute(sqlbuilder.SQL('DROP TRIGGER IF EXISTS {n} ON {t}').format(
            n=sqlbuilder.Identifier(name), t=sqlbuilder.Identifier(schema, table)))


def create_triggers(cursor, schema, table, hist_table, pk_column, geom_columns, func_name=HISTORY_FUNCTION):
    args = sqlbuilder.SQL(', ').join([
        sqlbuilder.Literal(hist_table),
        sqlbuilder.Literal(pk_column),
        sqlbuilder.Literal(','.join(geom_columns or [])),
    ])
    for suffix, event, referencing in TRIGGER_EVENTS:
        cursor.execute(sqlbuilder.SQL(
            'CREATE TRIGGER {n} AFTER {evt} ON {t} {ref} '
            'FOR EACH STATEMENT EXECUTE FUNCTION {fschema}.{func}({args})').format(
                n=sqlbuilder.Identifier(TRIGGER_PREFIX + suffix),
                evt=sqlbuilder.SQL(event),
                t=sqlbuilder.Identifier(schema, table),
                ref=sqlbuilder.SQL(referencing),
                fschema=sqlbuilder.Identifier(HISTORY_SCHEMA),
                func=sqlbuilder.Identifier(func_name),
                args=args))


def set_triggers_enabled(cursor, schema, table, enabled):
    action = sqlbuilder.SQL('ENABLE' if enabled else 'DISABLE')
    for name in trigger_names():
        cursor.execute(sqlbuilder.SQL('ALTER TABLE {t} {a} TRIGGER {n}').format(
            t=sqlbuilder.Identifier(schema, table), a=action, n=sqlbuilder.Identifier(name)))


def installed_triggers(cursor, schema, table):
    """Nombres de los triggers de histórico presentes en la tabla y si están activos."""
    cursor.execute("""
        SELECT t.tgname, t.tgenabled <> 'D'
        FROM pg_trigger t
        JOIN pg_class c ON c.oid = t.tgrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = %s AND t.tgname LIKE %s""",
        [schema, table, TRIGGER_PREFIX + '%'])
    return dict(cursor.fetchall())


def _table_kind(cursor, schema, table):
    cursor.execute("""
        SELECT c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = %s""", [schema, table])
    row = cursor.fetchone()
    return row[0] if row else None


class _Tx(object):
    """Abre la conexión de la capa en una transacción (Introspect va en autocommit)."""

    def __init__(self, layer):
        self.layer = layer

    def __enter__(self):
        self.con, self.table, self.schema = self.layer.get_db_connection()
        if self.con is None:
            raise LayerHistoryError(_('Could not connect to database'))
        self.con.conn.autocommit = False
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            if exc_type is None:
                self.con.conn.commit()
            else:
                self.con.conn.rollback()
        finally:
            self.con.close()
        return False


def _check_layer(layer):
    ds = layer.datastore
    if ds is None or ds.connection is None:
        raise LayerHistoryError(_('Layer datastore has no associated connection'))
    if ds.connection.type != 'PostGIS':
        raise LayerHistoryError(_('Change history is only supported for PostGIS connections'))


# --- Periodos sin historial (huecos) ----------------------------------------

def ensure_history_gaps(cursor):
    """Tabla (una por base de datos) con los periodos en que el historial estuvo desactivado."""
    ident = sqlbuilder.Identifier(HISTORY_SCHEMA, HISTORY_GAPS)
    cursor.execute(sqlbuilder.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(sqlbuilder.Identifier(HISTORY_SCHEMA)))
    cursor.execute(sqlbuilder.SQL("""
        CREATE TABLE IF NOT EXISTS {t} (
            id bigserial PRIMARY KEY,
            hist_table text NOT NULL,
            started_at timestamptz NOT NULL DEFAULT now(),
            ended_at timestamptz,
            approx boolean NOT NULL DEFAULT false
        )""").format(t=ident))
    cursor.execute(sqlbuilder.SQL('CREATE INDEX IF NOT EXISTS {idx} ON {t} (hist_table, started_at)').format(
        idx=sqlbuilder.Identifier(HISTORY_GAPS + '_tbl'), t=ident))
    cursor.execute(sqlbuilder.SQL('COMMENT ON TABLE {t} IS {c}').format(
        t=ident, c=sqlbuilder.Literal(
            'gvSIG Online: periodos en que el historial de cada tabla estuvo desactivado (sus cambios '
            'no se guardaron). ended_at vacío: sigue desactivado. approx: inicio aproximado (último '
            'cambio guardado), en huecos anteriores a que se anotaran')))


def _relation_exists(cursor, schema, name):
    cursor.execute('SELECT to_regclass(%s) IS NOT NULL',
                   [sqlbuilder.Identifier(schema, name).as_string(cursor.connection)])
    return cursor.fetchone()[0]


def open_gap(cursor, hist_table):
    """El historial de la tabla deja de guardar cambios: empieza un hueco (si no hay uno abierto)."""
    if not hist_table or not _relation_exists(cursor, HISTORY_SCHEMA, hist_table):
        return
    ensure_history_gaps(cursor)
    cursor.execute(sqlbuilder.SQL("""
        INSERT INTO {t} (hist_table)
        SELECT %s WHERE NOT EXISTS (SELECT 1 FROM {t} WHERE hist_table = %s AND ended_at IS NULL)""").format(
            t=sqlbuilder.Identifier(HISTORY_SCHEMA, HISTORY_GAPS)), [hist_table, hist_table])


def _last_activity(cursor, hist_table):
    """Último momento con constancia de que el historial funcionaba (cambio o anotación)."""
    cursor.execute(sqlbuilder.SQL('SELECT max(changed_at) FROM {h}').format(
        h=sqlbuilder.Identifier(HISTORY_SCHEMA, hist_table)))
    last = cursor.fetchone()[0]
    if _relation_exists(cursor, HISTORY_SCHEMA, COLUMNS_LOG):
        cursor.execute(sqlbuilder.SQL('SELECT max(changed_at) FROM {log} WHERE hist_table = %s').format(
            log=sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG)), [hist_table])
        other = cursor.fetchone()[0]
        if other is not None and (last is None or other > last):
            last = other
    return last


def close_gap(cursor, hist_table, had_history):
    """
    El historial vuelve a guardar cambios: se cierra el hueco abierto. Si la tabla ya
    tenía historial (``had_history``) pero no consta ningún hueco abierto, se estuvo
    desactivado sin anotarlo (antes de existir esta tabla): se anota un hueco
    aproximado desde el último cambio guardado. Devuelve True si había un hueco.
    """
    ensure_history_gaps(cursor)
    gaps = sqlbuilder.Identifier(HISTORY_SCHEMA, HISTORY_GAPS)
    cursor.execute(sqlbuilder.SQL(
        'UPDATE {t} SET ended_at = now() WHERE hist_table = %s AND ended_at IS NULL').format(t=gaps),
        [hist_table])
    if cursor.rowcount:
        return True
    if not had_history:
        return False
    last = _last_activity(cursor, hist_table)
    if last is None:
        return False
    cursor.execute(sqlbuilder.SQL(
        'INSERT INTO {t} (hist_table, started_at, ended_at, approx) VALUES (%s, %s, now(), true)').format(t=gaps),
        [hist_table, last])
    return True


def history_gaps(cursor, hist_table, after=None):
    """
    Huecos del historial de una tabla, del más antiguo al más reciente:
    [{'date_from', 'date_to' (None: sigue desactivado), 'approx'}]. Con ``after``, solo
    los que terminan después de esa fecha (los que afectan a restaurar a ella).
    """
    if not hist_table or not _relation_exists(cursor, HISTORY_SCHEMA, HISTORY_GAPS):
        return []
    where = sqlbuilder.SQL('')
    params = [hist_table]
    if after is not None:
        where = sqlbuilder.SQL('AND (ended_at IS NULL OR ended_at > %s)')
        params.append(_aware(after))
    cursor.execute(sqlbuilder.SQL("""
        SELECT started_at, ended_at, approx FROM {t}
        WHERE hist_table = %s {w} ORDER BY started_at, id""").format(
            t=sqlbuilder.Identifier(HISTORY_SCHEMA, HISTORY_GAPS), w=where), params)
    return [{'date_from': r[0], 'date_to': r[1], 'approx': r[2]} for r in cursor.fetchall()]


def backfill_gaps(layer_trigger, margin_seconds=60):
    """
    Anota los huecos de una capa que se desactivó antes de que se anotaran: si tiene
    cambios guardados anteriores a la activación actual y ningún hueco anotado, estuvo
    desactivada entre el último de esos cambios (aproximado) y la activación actual.
    Si está instalada pero con los triggers desactivados, abre un hueco desde el último
    cambio. Devuelve el número de huecos anotados.
    """
    hist_table = layer_trigger.history_table
    if not hist_table or not layer_trigger.is_installed:
        return 0
    with _Tx(layer_trigger.layer) as tx:
        cur = tx.con.cursor
        if not _relation_exists(cur, HISTORY_SCHEMA, hist_table):
            return 0
        ensure_history_gaps(cur)
        gaps = sqlbuilder.Identifier(HISTORY_SCHEMA, HISTORY_GAPS)
        cur.execute(sqlbuilder.SQL('SELECT count(*) FROM {t} WHERE hist_table = %s').format(t=gaps), [hist_table])
        if cur.fetchone()[0]:
            return 0
        added = 0
        installed_at = layer_trigger.installed_at
        if installed_at is not None:
            limit = installed_at - datetime.timedelta(seconds=margin_seconds)
            cur.execute(sqlbuilder.SQL('SELECT max(changed_at) FROM {h} WHERE changed_at < %s').format(
                h=sqlbuilder.Identifier(HISTORY_SCHEMA, hist_table)), [limit])
            last = cur.fetchone()[0]
            if _relation_exists(cur, HISTORY_SCHEMA, COLUMNS_LOG):
                cur.execute(sqlbuilder.SQL(
                    'SELECT max(changed_at) FROM {log} WHERE hist_table = %s AND changed_at < %s').format(
                        log=sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG)), [hist_table, limit])
                other = cur.fetchone()[0]
                if other is not None and (last is None or other > last):
                    last = other
            if last is not None:
                cur.execute(sqlbuilder.SQL(
                    'INSERT INTO {t} (hist_table, started_at, ended_at, approx) VALUES (%s, %s, %s, true)').format(
                        t=gaps), [hist_table, last, installed_at])
                added += 1
        if not layer_trigger.is_enabled:
            last = _last_activity(cur, hist_table)
            cur.execute(sqlbuilder.SQL(
                'INSERT INTO {t} (hist_table, started_at, approx) VALUES (%s, coalesce(%s, now()), true)').format(
                    t=gaps), [hist_table, last])
            added += 1
        return added


def _gap_warnings(gaps):
    return [dict(g, type='history_gap') for g in gaps]


# --- Recursos multimedia (LayerResource) --------------------------------------
#
# Los recursos (imágenes, PDF...) de un registro no están en su tabla sino en la base de
# datos de gvSIG Online y en ficheros. Cada vez que se añade o se quita uno en una capa
# con historial se anota en gvsigol_history.resource_log (con una copia del fichero si
# se quita) y al restaurar o deshacer se vuelve a quitar o a crear.

def ensure_resource_log(cursor):
    """Tabla (una por base de datos) con los recursos multimedia añadidos y quitados."""
    ident = sqlbuilder.Identifier(HISTORY_SCHEMA, RESOURCE_LOG)
    cursor.execute(sqlbuilder.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(sqlbuilder.Identifier(HISTORY_SCHEMA)))
    cursor.execute(sqlbuilder.SQL("""
        CREATE TABLE IF NOT EXISTS {t} (
            id bigserial PRIMARY KEY,
            hist_table text NOT NULL,
            changed_at timestamptz NOT NULL DEFAULT now(),
            txid bigint NOT NULL DEFAULT txid_current(),
            usr text DEFAULT coalesce(nullif(current_setting('gvsigol.user', true), ''), session_user::text),
            label text DEFAULT nullif(current_setting('gvsigol.label', true), ''),
            pk text NOT NULL,
            action text NOT NULL CHECK (action IN ('add', 'delete')),
            resource jsonb NOT NULL
        )""").format(t=ident))
    cursor.execute(sqlbuilder.SQL('CREATE INDEX IF NOT EXISTS {idx} ON {t} (hist_table, txid)').format(
        idx=sqlbuilder.Identifier(RESOURCE_LOG + '_tbl'), t=ident))
    cursor.execute(sqlbuilder.SQL('COMMENT ON TABLE {t} IS {c}').format(
        t=ident, c=sqlbuilder.Literal(
            'gvSIG Online: recursos multimedia (LayerResource) añadidos y quitados en las tablas con '
            'historial. resource.copy: copia del fichero (en MEDIA_ROOT) para poder recuperarlo')))


def _resource_log_exists(cursor):
    return _relation_exists(cursor, HISTORY_SCHEMA, RESOURCE_LOG)


def _media_root():
    return settings.MEDIA_ROOT


def _abs_media(rel_path):
    if not rel_path:
        return None
    return rel_path if os.path.isabs(rel_path) else os.path.join(_media_root(), rel_path)


def _copy_resource_file(rel_path, layer_id):
    """Copia el fichero de un recurso al almacén del historial; devuelve la ruta relativa o None."""
    src = _abs_media(rel_path)
    if not src or not os.path.isfile(src):
        return None
    target_dir = os.path.join(_media_root(), RESOURCE_COPIES_DIR, str(layer_id))
    os.makedirs(target_dir, exist_ok=True)
    target = os.path.join(target_dir, '{}_{}'.format(uuid.uuid4().hex[:12], os.path.basename(src)))
    shutil.copyfile(src, target)
    try:
        from gvsigol_services import utils as services_utils
        services_utils.set_default_permissions(target)
    except Exception:
        pass
    return os.path.relpath(target, _media_root())


def _resource_data(res, copy=None):
    return {
        'id': res.pk, 'feature': res.feature, 'type': res.type, 'path': res.path,
        'title': res.title or os.path.basename(res.path or ''),
        'created': res.created.isoformat() if getattr(res, 'created', None) else None,
        'copy': copy,
    }


def _write_resource_event(cursor, hist_table, action, data, label=None, username=None):
    ensure_resource_log(cursor)
    title = data.get('title') or ''
    if label is None:
        label = (RESOURCE_ADDED_LABEL if action == 'add' else RESOURCE_DELETED_LABEL).format(title)
    cols = [sqlbuilder.Identifier(c) for c in ('hist_table', 'pk', 'action', 'resource', 'label')]
    vals = [hist_table, str(data['feature']), action, json.dumps(data, default=str), label[:250]]
    if username:
        cols.append(sqlbuilder.Identifier('usr'))
        vals.append(username)
    cursor.execute(sqlbuilder.SQL('INSERT INTO {t} ({cols}) VALUES ({vals})').format(
        t=sqlbuilder.Identifier(HISTORY_SCHEMA, RESOURCE_LOG),
        cols=sqlbuilder.SQL(', ').join(cols),
        vals=sqlbuilder.SQL(', ').join([sqlbuilder.Placeholder()] * len(vals))), vals)


def _active_history(layer):
    """LayerConnectionTrigger de histórico de la capa si está guardando cambios, o None."""
    try:
        lct = get_layer_history(layer)
    except Exception:
        return None
    if lct is None or not lct.is_enabled or not lct.history_table:
        return None
    return lct


def on_resource_saved(resource):
    """Señal: se ha añadido un recurso multimedia a un registro."""
    if getattr(_local, 'suppress', False):
        return
    lct = _active_history(resource.layer)
    if lct is None:
        return
    try:
        with _Tx(resource.layer) as tx:
            _write_resource_event(tx.con.cursor, lct.history_table, 'add', _resource_data(resource))
    except Exception:
        logger.exception('Layer history: cannot log the resource added to layer %s', resource.layer_id)


def on_resource_deleted(resource):
    """Señal: se ha quitado un recurso multimedia (su fichero todavía existe: se copia)."""
    if getattr(_local, 'suppress', False):
        return
    try:
        layer = resource.layer
    except Exception:
        return  # se está borrando la capa
    lct = _active_history(layer)
    if lct is None:
        return
    try:
        copy = _copy_resource_file(resource.path, layer.id)
        with _Tx(layer) as tx:
            _write_resource_event(tx.con.cursor, lct.history_table, 'delete', _resource_data(resource, copy))
    except Exception:
        logger.exception('Layer history: cannot log the resource deleted from layer %s', layer.id)


def _resource_events(ctx, mode, value, pks=None, txid=None):
    if not _resource_log_exists(ctx.cursor):
        return []
    where = [sqlbuilder.SQL('hist_table = %s')]
    params = [ctx.lct.history_table]
    if txid is not None:
        where.append(sqlbuilder.SQL('txid = %s'))
        params.append(int(txid))
    elif mode == 'txid':
        where.append(sqlbuilder.SQL('txid = %s'))
        params.append(int(value))
    else:
        where.append(sqlbuilder.SQL('changed_at > %s'))
        params.append(_aware(value))
    if pks:
        where.append(sqlbuilder.SQL('pk = ANY(%s)'))
        params.append([str(p) for p in pks])
    ctx.cursor.execute(sqlbuilder.SQL("""
        SELECT id, changed_at, usr, label, pk, action, resource, txid FROM {t}
        WHERE {w} ORDER BY id""").format(
            t=sqlbuilder.Identifier(HISTORY_SCHEMA, RESOURCE_LOG), w=sqlbuilder.SQL(' AND ').join(where)), params)
    return [{'id': r[0], 'date': r[1], 'usr': r[2], 'label': r[3], 'pk': r[4], 'action': r[5],
             'resource': r[6], 'txid': r[7]} for r in ctx.cursor.fetchall()]


def backfill_resource_events(layer_trigger):
    """
    Recursos multimedia añadidos o quitados antes de que se anotaran en resource_log, a
    partir de lo que guardaba FeatureVersions (operaciones 4 y 5) desde la primera
    activación del historial: así también se pueden quitar o recuperar al restaurar.
    Cada uno es una operación propia (txid negativo). No hace nada si la capa ya tiene
    recursos anotados. Devuelve cuántos anota.
    """
    try:
        from gvsigol_plugin_featureapi.models import FeatureVersions
    except Exception:
        return 0
    from gvsigol_services.models import LayerResource
    hist_table = layer_trigger.history_table
    if not hist_table:
        return 0
    layer = layer_trigger.layer
    media_url = getattr(settings, 'MEDIA_URL', '') or ''
    with _Tx(layer) as tx:
        cur = tx.con.cursor
        since = first_activation(cur, hist_table)
        if since is None:
            return 0
        ensure_resource_log(cur)
        rlog = sqlbuilder.Identifier(HISTORY_SCHEMA, RESOURCE_LOG)
        cur.execute(sqlbuilder.SQL('SELECT count(*) FROM {t} WHERE hist_table = %s').format(t=rlog), [hist_table])
        if cur.fetchone()[0]:
            return 0
        added = 0
        for fv in FeatureVersions.objects.filter(layer=layer, operation__in=(4, 5), date__gte=since).order_by('date', 'id'):
            rel = (fv.resource or '').strip()
            if media_url and rel.startswith(media_url):
                rel = rel[len(media_url):]
            rel = rel.lstrip('/')
            if not rel:
                continue
            if fv.operation == 4:
                res = LayerResource.objects.filter(layer=layer, feature=fv.feat_id, path=rel).order_by('id').first()
                if res is None:
                    continue  # ya no existe: no hay nada que quitar
                action, data = 'add', _resource_data(res)
            else:
                if not os.path.isfile(_abs_media(rel)):
                    continue  # sin la copia del historial no se puede recuperar
                ext = os.path.splitext(rel)[1].lower()
                rtype = LayerResource.EXTERNAL_IMAGE if ext in ('.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp', '.tif', '.tiff') \
                    else LayerResource.EXTERNAL_PDF if ext == '.pdf' else LayerResource.EXTERNAL_FILE
                data = {'id': -fv.id, 'feature': fv.feat_id, 'type': rtype, 'path': rel,
                        'title': os.path.basename(rel), 'created': None, 'copy': rel}
                action = 'delete'
            label = (RESOURCE_ADDED_LABEL if action == 'add' else RESOURCE_DELETED_LABEL).format(data['title'])
            cur.execute(sqlbuilder.SQL("""
                INSERT INTO {t} (hist_table, changed_at, txid, usr, label, pk, action, resource)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""").format(t=rlog),
                [hist_table, fv.date, -fv.id, fv.usr or '', label[:250], str(fv.feat_id), action,
                 json.dumps(data, default=str)])
            added += 1
        return added


def operation_resources(layer, txid):
    """Recursos multimedia añadidos o quitados en una operación."""
    with LayerHistoryContext(layer) as ctx:
        return [{'action': e['action'], 'pk': e['pk'], 'title': e['resource'].get('title'),
                 'type': e['resource'].get('type'), 'date': e['date']}
                for e in _resource_events(ctx, None, None, txid=txid)]


def _resource_plan(ctx, mode, value, pks):
    """
    Recursos que hay que quitar o volver a crear para dejar los registros como estaban:
    {'remove': [recursos actuales], 'restore': [datos guardados], 'missing': [sin copia]}.
    El estado de cada recurso es el anterior a su primer cambio desde el momento al que se vuelve.
    """
    from gvsigol_services.models import LayerResource
    plan = {'remove': [], 'restore': [], 'missing': []}
    first = {}
    for e in _resource_events(ctx, mode, value, pks):
        key = e['resource'].get('id')
        if key is not None and key not in first:
            first[key] = e
    for key, e in first.items():
        exists = LayerResource.objects.filter(id=key, layer_id=ctx.layer.id).first()
        if e['action'] == 'add':
            if exists is not None:
                plan['remove'].append(exists)
        elif exists is None:
            data = e['resource']
            src = _abs_media(data.get('copy'))
            (plan['restore'] if src and os.path.isfile(src) else plan['missing']).append(data)
    return plan


def _apply_resource_plan(ctx, plan, username, label):
    """Quita y vuelve a crear los recursos (anotándolo en la operación de la restauración)."""
    from gvsigol_services.models import LayerResource
    from gvsigol_services import utils as services_utils
    _local.suppress = True
    try:
        for res in plan['remove']:
            copy = _copy_resource_file(res.path, ctx.layer.id)
            data = _resource_data(res, copy)
            path = res.path
            res.delete()
            src = _abs_media(path)
            if src and os.path.isfile(src) and not LayerResource.objects.filter(path=path).exists():
                os.remove(src)
            _write_resource_event(ctx.cursor, ctx.lct.history_table, 'delete', data,
                                  label=label, username=username or None)
        for data in plan['restore']:
            src = _abs_media(data['copy'])
            target_dir = services_utils.get_resources_dir(ctx.layer.id, data.get('type'))
            name = os.path.basename(data.get('path') or src)
            prefix, suffix = os.path.splitext(name)
            fd, target = tempfile.mkstemp(suffix=suffix, prefix=prefix + '_', dir=target_dir)
            os.close(fd)
            shutil.copyfile(src, target)
            try:
                services_utils.set_default_permissions(target)
            except Exception:
                pass
            res = LayerResource(layer=ctx.layer, feature=int(data['feature']), type=data.get('type') or 4,
                                path=os.path.relpath(target, _media_root()), title=data.get('title') or '')
            res.save()
            _write_resource_event(ctx.cursor, ctx.lct.history_table, 'add', dict(_resource_data(res), restored_from=data.get('id')),
                                  label=label, username=username or None)
    finally:
        _local.suppress = False


def move_resources(cursor, layer, from_pks, to_pk, label=None):
    """
    Pasa al registro ``to_pk`` los recursos multimedia de los registros ``from_pks``
    (p. ej. al unir elementos de la edición) y devuelve cuántos ha movido.

    Usa la BD de Django; quien llama lo envuelve en ``transaction.atomic()`` junto al
    COMMIT de la edición. Con el historial activo, el movimiento se anota con ``cursor``
    (la transacción de la edición: mismo txid y etiqueta), así que «Deshacer operación»
    lo revierte. Se anota como en una restauración, porque el historial deshace cada
    recurso por separado: alta en ``to_pk`` (mismo fichero) y baja del recurso antiguo
    (con copia del fichero para poder recuperarlo).
    """
    from gvsigol_services.models import LayerResource
    from_pks = [int(pk) for pk in from_pks if int(pk) != int(to_pk)]
    if not from_pks:
        return 0
    resources = list(LayerResource.objects.filter(layer_id=layer.id, feature__in=from_pks).order_by('id'))
    if not resources:
        return 0
    lct = _active_history(layer)
    if lct is None:
        return LayerResource.objects.filter(id__in=[r.id for r in resources]).update(feature=int(to_pk))
    _local.suppress = True
    try:
        for old in resources:
            new = LayerResource(layer=layer, feature=int(to_pk), type=old.type, path=old.path, title=old.title)
            new.save()
            _write_resource_event(cursor, lct.history_table, 'add',
                                  dict(_resource_data(new), moved_from=old.id), label=label)
            copy = _copy_resource_file(old.path, layer.id)
            data = _resource_data(old, copy)
            old.delete()  # el fichero sigue: lo usa el recurso nuevo
            _write_resource_event(cursor, lct.history_table, 'delete', data, label=label)
    finally:
        _local.suppress = False
    return len(resources)


# --- Instalación ---------------------------------------------------------------

def install(layer_trigger):
    """
    Instala el histórico en la capa del LayerConnectionTrigger: infraestructura,
    tabla de histórico de la capa y los tres triggers. Devuelve (ok, mensaje).
    """
    layer = layer_trigger.layer
    try:
        _check_layer(layer)
        from gvsigol_services.models import ConnectionTrigger, LayerConnectionTrigger
        other = LayerConnectionTrigger.objects.filter(
            layer=layer, trigger__kind=ConnectionTrigger.KIND_HISTORY, is_installed=True
        ).exclude(pk=layer_trigger.pk).first()
        if other:
            raise LayerHistoryError(
                _('The layer already has another change history trigger: %(name)s') % {'name': other.trigger.name})
        with _Tx(layer) as tx:
            cur = tx.con.cursor
            if _table_kind(cur, tx.schema, tx.table) not in ('r', 'p'):
                raise LayerHistoryError(_('Change history can only be enabled on tables (not on views)'))
            pks = tx.con.get_pk_columns(tx.table, schema=tx.schema)
            if len(pks) != 1:
                raise LayerHistoryError(_('Change history requires a single-column primary key'))
            geoms = tx.con.get_geometry_columns(tx.table, schema=tx.schema)
            hist_table = layer_trigger.history_table or history_table_name(tx.schema, tx.table)
            # ¿Se vuelve a activar? (la tabla de historial ya existía y no tenía los triggers)
            had_history = _relation_exists(cur, HISTORY_SCHEMA, hist_table)
            was_active = any(installed_triggers(cur, tx.schema, tx.table).values())
            func = ensure_infrastructure(cur, layer_trigger.trigger)
            create_history_table(cur, hist_table, tx.schema, tx.table)
            reactivated = False
            if not was_active and layer_trigger.is_enabled:
                reactivated = close_gap(cur, hist_table, had_history)
            # Lo que cambió en las columnas mientras estuvo desactivado no lo hizo el historial
            log_columns(cur, hist_table, tx.schema, tx.table, tracked=not reactivated)
            drop_triggers(cur, tx.schema, tx.table)
            create_triggers(cur, tx.schema, tx.table, hist_table, pks[0], geoms, func)
            if not layer_trigger.is_enabled:
                set_triggers_enabled(cur, tx.schema, tx.table, False)
                open_gap(cur, hist_table)
        layer_trigger.history_table = hist_table
        layer_trigger.is_installed = True
        layer_trigger.installed_at = timezone.now()
        layer_trigger.save()
        return True, _('Change history enabled successfully')
    except LayerHistoryError as e:
        return False, str(e)
    except Exception as e:
        logger.exception('Error installing layer history')
        return False, str(e)


def uninstall(layer_trigger, force=False):
    """
    Quita los triggers de histórico de la capa. La tabla de histórico NO se borra.
    """
    if not force and not layer_trigger.is_installed:
        return True, _('Trigger was not installed')
    layer = layer_trigger.layer
    try:
        _check_layer(layer)
        with _Tx(layer) as tx:
            if installed_triggers(tx.con.cursor, tx.schema, tx.table):
                open_gap(tx.con.cursor, layer_trigger.history_table or
                         history_table_of(tx.con.cursor, tx.schema, tx.table))
            drop_triggers(tx.con.cursor, tx.schema, tx.table)
        if layer_trigger.pk:
            layer_trigger.is_installed = False
            layer_trigger.installed_at = None
            layer_trigger.save()
        return True, _('Change history disabled successfully')
    except LayerHistoryError as e:
        return False, str(e)
    except Exception as e:
        logger.exception('Error uninstalling layer history')
        return False, str(e)


def set_enabled(layer_trigger, enabled):
    if not layer_trigger.is_installed:
        return False, _('Trigger is not installed')
    try:
        _check_layer(layer_trigger.layer)
        with _Tx(layer_trigger.layer) as tx:
            cur = tx.con.cursor
            hist_table = layer_trigger.history_table
            if enabled:
                if close_gap(cur, hist_table, False):
                    log_columns(cur, hist_table, tx.schema, tx.table, tracked=False)
            else:
                open_gap(cur, hist_table)
            set_triggers_enabled(cur, tx.schema, tx.table, enabled)
        return True, (_('Trigger enabled successfully') if enabled else _('Trigger disabled successfully'))
    except LayerHistoryError as e:
        return False, str(e)
    except Exception as e:
        logger.exception('Error toggling layer history')
        return False, str(e)


def get_layer_history(layer):
    """
    LayerConnectionTrigger de histórico de la capa si está instalado, o None.
    (Activo = instalado y habilitado; ver :func:`is_history_active`.)
    """
    from gvsigol_services.models import ConnectionTrigger, LayerConnectionTrigger
    return LayerConnectionTrigger.objects.filter(
        layer=layer, trigger__kind=ConnectionTrigger.KIND_HISTORY, is_installed=True
    ).select_related('trigger').first()


def is_history_active(layer):
    lct = get_layer_history(layer)
    return bool(lct and lct.is_enabled and lct.history_table)


def set_operation_label(cursor, label):
    """
    Etiqueta las filas de histórico que escriba la transacción en curso
    (p. ej. "Calculadora: campo area"). Se limita a la transacción (is_local);
    en autocommit solo afecta a la sentencia siguiente si va en la misma.
    """
    cursor.execute('SELECT set_config(%s, %s, true)', [LABEL_SETTING, (label or '')[:250]])


# ---------------------------------------------------------------------------
# Lectura del histórico
# ---------------------------------------------------------------------------

OP_CODES = {'I': 1, 'U': 2, 'D': 3}


class LayerHistoryContext(object):
    """
    Conexión a la BD de una capa con histórico, con los nombres ya resueltos:
    tabla de datos, tabla de histórico, clave primaria y columnas geométricas.
    Uso: ``with LayerHistoryContext(layer) as ctx: ...`` (transacción propia).
    """

    def __init__(self, layer, lct=None):
        from gvsigol_services.models import Layer
        if not isinstance(layer, Layer):
            layer = Layer.objects.select_related('datastore').get(id=int(layer))
        self.layer = layer
        self.lct = lct or get_layer_history(layer)
        if self.lct is None or not self.lct.history_table:
            raise LayerHistoryError(_('The layer has no change history'))
        self._tx = _Tx(layer)

    def __enter__(self):
        tx = self._tx.__enter__()
        self.con = tx.con
        self.cursor = tx.con.cursor
        self.schema = tx.schema
        self.table = tx.table
        pks = self.con.get_pk_columns(self.table, schema=self.schema)
        if len(pks) != 1:
            self._tx.__exit__(LayerHistoryError, None, None)
            raise LayerHistoryError(_('Change history requires a single-column primary key'))
        self.pk = pks[0]
        self.geoms = self.con.get_geometry_columns(self.table, schema=self.schema) or []
        _prepare(self)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return self._tx.__exit__(exc_type, exc_val, exc_tb)

    @property
    def data_ident(self):
        return sqlbuilder.Identifier(self.schema, self.table)

    @property
    def hist_ident(self):
        return sqlbuilder.Identifier(HISTORY_SCHEMA, self.lct.history_table)

    def row_json(self, alias):
        """Expresión jsonb de una fila con las geometrías en EWKB hex (como old_row)."""
        expr = sqlbuilder.SQL('to_jsonb({a})').format(a=sqlbuilder.Identifier(alias))
        for g in self.geoms:
            expr = sqlbuilder.SQL(
                "{e} || jsonb_build_object({gl}, encode(ST_AsEWKB({a}.{gi}), 'hex'))").format(
                    e=expr, gl=sqlbuilder.Literal(g), a=sqlbuilder.Identifier(alias),
                    gi=sqlbuilder.Identifier(g))
        return expr


def _ewkb_hex_to_ewkt(value):
    if not value:
        return None
    try:
        from django.contrib.gis.geos import GEOSGeometry
        return GEOSGeometry(value).ewkt
    except Exception:
        return None


def legacy_feature_changes(layer, feat_id=None, operations=None, since=None):
    """
    Cambios en el formato de FeatureVersions (compatibilidad de los endpoints
    /versions/, /createdfeatures/, /updatedfeatures/ y /deletedfeatures/):
    las modificaciones y los borrados llevan el estado del registro ANTES del cambio
    (como guarda ahora FeatureVersions) y las altas, el registro creado.

    operations: códigos 1 (alta), 2 (modificación), 3 (borrado).
    """
    with LayerHistoryContext(layer) as ctx:
        where = [sqlbuilder.SQL('TRUE')]
        params = []
        inner_where = sqlbuilder.SQL('')
        inner_params = []
        if feat_id is not None:
            inner_where = sqlbuilder.SQL('AND pk = %s')
            inner_params.append(str(feat_id))
        if operations:
            codes = [op for op, code in OP_CODES.items() if code in operations]
            where.append(sqlbuilder.SQL('h.op = ANY(%s)'))
            params.append(codes)
        if since is not None:
            if timezone.is_naive(since):
                # Como el ORM con FeatureVersions: hora local de gvSIG Online
                since = timezone.make_aware(since)
            where.append(sqlbuilder.SQL('h.changed_at >= %s'))
            params.append(since)
        query = sqlbuilder.SQL("""
            WITH h AS (
                SELECT id, pk, op, changed_at, usr, old_row,
                       lead(old_row) OVER w AS next_old,
                       lead(op) OVER w AS next_op,
                       row_number() OVER w AS seq
                FROM {hist} WHERE op <> 'C' {inner_where}
                WINDOW w AS (PARTITION BY pk ORDER BY id)
            )
            SELECT h.pk, h.op, h.changed_at, h.usr, h.seq,
                   CASE WHEN h.op <> 'I' THEN h.old_row
                        WHEN h.next_op IS NOT NULL THEN h.next_old
                        ELSE {current} END AS state
            FROM h LEFT JOIN {data} t ON t.{pk}::text = h.pk
            WHERE {where}
            ORDER BY h.id""").format(
                hist=ctx.hist_ident, inner_where=inner_where, current=ctx.row_json('t'),
                data=ctx.data_ident, pk=sqlbuilder.Identifier(ctx.pk),
                where=sqlbuilder.SQL(' AND ').join(where))
        ctx.cursor.execute(query, inner_params + params)
        rows = ctx.cursor.fetchall()
        exclude = set([ctx.pk, getattr(settings, 'VERSION_FIELD', 'feat_version_gvol')] + list(ctx.geoms))
        version_field = getattr(settings, 'VERSION_FIELD', 'feat_version_gvol')
        geom = ctx.geoms[0] if ctx.geoms else None
        result = []
        for pk, op, changed_at, usr, seq, state in rows:
            state = state or {}
            version = state.get(version_field) or seq
            result.append({
                'version': version,
                'wkb_geometry': _ewkb_hex_to_ewkt(state.get(geom)) if geom else None,
                'fields': str({k: v for k, v in state.items() if k not in exclude}),
                'date': changed_at,
                'feat_id': int(pk) if str(pk).lstrip('-').isdigit() else pk,
                'layer_id': ctx.layer.id,
                'usr': usr or '',
                'operation': OP_CODES[op],
                'resource': None,
            })
        return result


# ---------------------------------------------------------------------------
# Consulta: operaciones y versiones
# ---------------------------------------------------------------------------

def _aware(value):
    if value is not None and timezone.is_naive(value):
        return timezone.make_aware(value)
    return value


def _clean_row(ctx, row):
    """old_row para mostrar: sin geometría en hex (se da aparte en EWKT)."""
    if row is None:
        return None, None
    geom = ctx.geoms[0] if ctx.geoms else None
    fields = {k: v for k, v in row.items() if k not in ctx.geoms}
    return fields, (_ewkb_hex_to_ewkt(row.get(geom)) if geom else None)


def list_operations(layer, date_from=None, date_to=None, user=None, limit=50, offset=0):
    """
    Operaciones (transacciones) que han cambiado la capa, de la más reciente a la
    más antigua: fecha, usuario, etiqueta, número de altas/modificaciones/borrados y
    si cambiaron columnas. Incluye las que solo cambiaron columnas (p. ej. una
    restauración que quita un campo). Devuelve (total, lista).
    """
    with LayerHistoryContext(layer) as ctx:
        def filters(prefix):
            where = [sqlbuilder.SQL('TRUE')]
            params = []
            if date_from is not None:
                where.append(sqlbuilder.SQL(prefix + 'changed_at >= %s'))
                params.append(_aware(date_from))
            if date_to is not None:
                where.append(sqlbuilder.SQL(prefix + 'changed_at <= %s'))
                params.append(_aware(date_to))
            if user:
                where.append(sqlbuilder.SQL(prefix + 'usr = %s'))
                params.append(user)
            return sqlbuilder.SQL(' AND ').join(where), params

        h_where, h_params = filters('h.')
        log = sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG)
        with_log = _columns_log_exists(ctx) and _columns_log_has_meta(ctx.cursor)
        if with_log:
            c_where, c_params = filters('c.')
            tracked = 'c.tracked' if _columns_log_has(ctx.cursor, 'tracked') else 'TRUE'
            # La primera anotación es la estructura al activar el histórico, no una operación.
            # Los cambios de columnas hechos fuera de gvSIG Online no son operaciones: no
            # salen en la lista (se avisa de ellos arriba del panel y al restaurar)
            columns_ops = sqlbuilder.SQL("""
                UNION ALL
                SELECT c.txid, min(c.changed_at), string_agg(DISTINCT c.usr, ', '),
                       string_agg(DISTINCT c.label, ', '), 0, 0, 0, 0, 0
                FROM {log} c
                WHERE c.hist_table = %s AND {w} AND {tracked}
                  AND c.id > (SELECT min(id) FROM {log} WHERE hist_table = %s)
                  AND NOT EXISTS (SELECT 1 FROM {h} x WHERE x.txid = c.txid)
                GROUP BY c.txid""").format(log=log, h=ctx.hist_ident, w=c_where, tracked=sqlbuilder.SQL(tracked))
            columns_params = [ctx.lct.history_table] + c_params + [ctx.lct.history_table]
            flag_sql = """EXISTS (
                SELECT 1 FROM {log} c WHERE c.hist_table = %s AND c.txid = o.txid AND {cond}
                  AND c.id > (SELECT min(id) FROM {log} WHERE hist_table = %s))"""
            columns_flag = sqlbuilder.SQL(flag_sql).format(log=log, cond=sqlbuilder.SQL(tracked)) + \
                sqlbuilder.SQL(', ') + \
                sqlbuilder.SQL(flag_sql).format(log=log, cond=sqlbuilder.SQL('NOT ' + tracked))
            flag_params = [ctx.lct.history_table] * 4
        else:
            columns_ops, columns_params = sqlbuilder.SQL(''), []
            columns_flag, flag_params = sqlbuilder.SQL('FALSE, FALSE'), []
        # Recursos multimedia: operación propia (subir la versión del registro no es un cambio
        # de datos) o dentro de la operación en que se hicieron (p. ej. una restauración)
        rlog = sqlbuilder.Identifier(HISTORY_SCHEMA, RESOURCE_LOG)
        if _resource_log_exists(ctx.cursor):
            r_where, r_params = filters('r.')
            not_columns = sqlbuilder.SQL('')
            nc_params = []
            if with_log:
                not_columns = sqlbuilder.SQL("""
                  AND NOT EXISTS (SELECT 1 FROM {log} c WHERE c.hist_table = %s AND c.txid = r.txid AND {tracked}
                                    AND c.id > (SELECT min(id) FROM {log} WHERE hist_table = %s))""").format(
                    log=log, tracked=sqlbuilder.SQL(tracked))
                nc_params = [ctx.lct.history_table, ctx.lct.history_table]
            columns_ops = columns_ops + sqlbuilder.SQL("""
                UNION ALL
                SELECT r.txid, min(r.changed_at), string_agg(DISTINCT r.usr, ', '),
                       string_agg(DISTINCT r.label, ', '), 0, 0, 0, 0, 0
                FROM {rlog} r
                WHERE r.hist_table = %s AND {w}
                  AND NOT EXISTS (SELECT 1 FROM {h} x WHERE x.txid = r.txid) {nc}
                GROUP BY r.txid""").format(rlog=rlog, h=ctx.hist_ident, w=r_where, nc=not_columns)
            columns_params = columns_params + [ctx.lct.history_table] + r_params + nc_params
            resource_cols = sqlbuilder.SQL("""
                (SELECT count(*) FROM {rlog} r WHERE r.hist_table = %s AND r.txid = o.txid),
                (SELECT string_agg(DISTINCT r.label, ', ') FROM {rlog} r WHERE r.hist_table = %s AND r.txid = o.txid)""").format(
                rlog=rlog)
            resource_params = [ctx.lct.history_table, ctx.lct.history_table]
        else:
            resource_cols, resource_params = sqlbuilder.SQL('0, NULL'), []
        ops_sql = sqlbuilder.SQL("""
            SELECT h.txid, min(h.changed_at) AS changed_at, string_agg(DISTINCT h.usr, ', ') AS usr,
                   string_agg(DISTINCT h.label, ', ') AS label,
                   count(*) FILTER (WHERE h.op = 'I') AS ins,
                   count(*) FILTER (WHERE h.op = 'U') AS upd,
                   count(*) FILTER (WHERE h.op = 'D') AS del,
                   count(DISTINCT h.pk) FILTER (WHERE h.op <> 'C') AS features,
                   count(*) FILTER (WHERE h.op = 'C') AS saved
            FROM {h} h WHERE {w}
            GROUP BY h.txid
            {columns_ops}""").format(h=ctx.hist_ident, w=h_where, columns_ops=columns_ops)
        ops_params = h_params + columns_params
        ctx.cursor.execute(sqlbuilder.SQL('SELECT count(*) FROM ({ops}) o').format(ops=ops_sql), ops_params)
        total = ctx.cursor.fetchone()[0]
        ctx.cursor.execute(sqlbuilder.SQL("""
            SELECT o.*, {flag}, {res} FROM ({ops}) o
            ORDER BY o.changed_at DESC, o.txid DESC
            LIMIT %s OFFSET %s""").format(ops=ops_sql, flag=columns_flag, res=resource_cols),
            flag_params + resource_params + ops_params + [int(limit), int(offset)])
        ops = [{
            'txid': r[0], 'date': r[1], 'usr': r[2], 'label': r[3] or r[12],
            'inserted': r[4], 'updated': r[5], 'deleted': r[6], 'features': r[7],
            'saved_values': r[8], 'columns_changed': bool(r[9]), 'outside_columns': bool(r[10]),
            'resources': r[11] or 0,
        } for r in ctx.cursor.fetchall()]
        return total, ops


def operation_columns(layer, txid):
    """
    Cambios de columnas de una operación: {'created', 'removed', 'renamed'} los que hizo
    gvSIG Online y {'outside': avisos} los hechos fuera de gvSIG Online que se detectaron
    al registrarla; None si no hay ninguno.
    """
    with LayerHistoryContext(layer) as ctx:
        result = None
        changed = _columns_changed_by(ctx, txid)
        if changed is not None:
            diff = _diff_columns(changed[0], changed[1], set())
            result = {
                'created': [n for n, _t in diff['add']],
                'removed': list(diff['drop']),
                'renamed': [[a, b] for a, b in diff['rename']],
            }
        snaps = _snapshots(ctx)
        outside = []
        for i in range(1, len(snaps)):
            if snaps[i][2] == int(txid) and not snaps[i][4]:
                step = _step_changes(snaps[i - 1][3], snaps[i][3])
                if _has_step_changes(step):
                    outside.append((snaps[i][1], step))
        if outside:
            result = result or {'created': [], 'removed': [], 'renamed': []}
            result['outside'] = _outside_warnings(outside)
        return result


def _changes_sql(ctx, where_sql, page=None, order='DESC'):
    """SELECT de los cambios con el estado anterior y el posterior de cada registro."""
    page = page or sqlbuilder.SQL('')
    # Los cambios 'C' (valores de una columna borrada) solo tienen esa columna: no
    # cuentan como estado posterior del cambio anterior y no tienen "después"
    query = sqlbuilder.SQL("""
        WITH h AS (
            SELECT id, pk, op, changed_at, txid, usr, label, old_row,
                   lead(old_row) OVER w AS next_old,
                   lead(op) OVER w AS next_op
            FROM {hist} WHERE op <> 'C'
            WINDOW w AS (PARTITION BY pk ORDER BY id)
            UNION ALL
            SELECT id, pk, op, changed_at, txid, usr, label, old_row, NULL, NULL
            FROM {hist} WHERE op = 'C'
        )
        SELECT h.id, h.pk, h.op, h.changed_at, h.txid, h.usr, h.label, h.old_row,
               CASE WHEN h.op IN ('D', 'C') THEN NULL
                    WHEN h.next_op IS NOT NULL THEN h.next_old
                    ELSE {current} END AS new_row
        FROM h LEFT JOIN {data} t ON t.{pk} = CAST(h.pk AS {pktype})
        WHERE {where}
        ORDER BY h.id {order}{page}""").format(
            hist=ctx.hist_ident, current=ctx.row_json('t'), data=ctx.data_ident,
            pk=sqlbuilder.Identifier(ctx.pk), pktype=sqlbuilder.SQL(ctx.pk_type),
            where=where_sql, page=page, order=sqlbuilder.SQL('ASC' if order == 'ASC' else 'DESC'))
    return query


def _changes_query(ctx, where_sql, params, limit=None, offset=0):
    """Cambios con el estado anterior y el posterior de cada registro."""
    page = sqlbuilder.SQL('')
    if limit is not None:
        page = sqlbuilder.SQL(' LIMIT {} OFFSET {}').format(
            sqlbuilder.Literal(int(limit)), sqlbuilder.Literal(int(offset)))
    query = _changes_sql(ctx, where_sql, page)
    ctx.cursor.execute(query, params)
    result = []
    for (hid, pk, op, changed_at, txid, usr, label, old_row, new_row) in ctx.cursor.fetchall():
        before, before_geom = _clean_row(ctx, old_row)
        after, after_geom = _clean_row(ctx, new_row)
        changed = None
        if before is not None and after is not None:
            ignore = set(control_fields())
            changed = sorted(k for k in set(before) | set(after)
                             if k not in ignore and before.get(k) != after.get(k))
            if before_geom != after_geom and ctx.geoms:
                changed.append(ctx.geoms[0])
        result.append({
            'id': hid, 'pk': pk, 'operation': op, 'date': changed_at, 'txid': txid,
            'usr': usr, 'label': label,
            'before': before, 'before_geometry': before_geom,
            'after': after, 'after_geometry': after_geom,
            'changed_fields': changed,
        })
    return result


def _structure_changes(ctx, date_from=None, date_to=None, user=None):
    """
    Altas y bajas de columnas anotadas en el registro de estructura, en orden
    cronológico. La primera anotación es la estructura al activar el histórico.
    """
    if not _columns_log_exists(ctx):
        return []
    with_meta = _columns_log_has_meta(ctx.cursor)
    tracked = 'tracked' if _columns_log_has(ctx.cursor, 'tracked') else 'TRUE'
    ctx.cursor.execute(sqlbuilder.SQL("""
        SELECT changed_at, txid, {meta}, columns, {tracked}
        FROM {log} WHERE hist_table = %s ORDER BY id""").format(
            log=sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG),
            meta=sqlbuilder.SQL('usr, label' if with_meta else 'NULL, NULL'),
            tracked=sqlbuilder.SQL(tracked)), [ctx.lct.history_table])
    rows = ctx.cursor.fetchall()
    result = []
    previous = None
    for changed_at, txid, usr, label, columns, is_tracked in rows:
        names = [c[1] for c in (columns or []) if isinstance(c, (list, tuple)) and len(c) > 1]
        if previous is not None:
            keep = True
            if date_from is not None and changed_at < _aware(date_from):
                keep = False
            if date_to is not None and changed_at > _aware(date_to):
                keep = False
            if user and usr != user:
                keep = False
            if keep:
                for name in names:
                    if name not in previous:
                        result.append(_export_row(changed_at, usr, label, txid, 'column_added', '', name))
                for name in previous:
                    if name not in names:
                        result.append(_export_row(changed_at, usr, label, txid, 'column_removed', '', name))
                if not is_tracked:
                    for row in result:
                        if row['txid'] == txid:
                            row['outside'] = True
        previous = names
    return result


def _export_row(date, usr, label, txid, change, pk, field, before=None, after=None):
    return {'date': date, 'usr': usr, 'label': label, 'txid': txid, 'change': change,
            'pk': pk, 'field': field, 'before': before, 'after': after, 'outside': False}


EXPORT_BATCH = 2000


def iter_export_rows(layer, date_from=None, date_to=None, user=None):
    """
    Historial completo de la capa para auditoría, en orden cronológico: una fila
    por campo modificado (con el valor anterior y el nuevo), una por alta o borrado
    de registro (con todos sus valores), una por columna borrada con sus valores
    guardados y una por cada alta o baja de columna. La geometría solo se indica
    (no se vuelca). Generador: lee la tabla de histórico por lotes.
    """
    with LayerHistoryContext(layer) as ctx:
        structure = _structure_changes(ctx, date_from, date_to, user)
        where = [sqlbuilder.SQL('TRUE')]
        params = []
        if date_from is not None:
            where.append(sqlbuilder.SQL('h.changed_at >= %s'))
            params.append(_aware(date_from))
        if date_to is not None:
            where.append(sqlbuilder.SQL('h.changed_at <= %s'))
            params.append(_aware(date_to))
        if user:
            where.append(sqlbuilder.SQL('h.usr = %s'))
            params.append(user)
        query = _changes_sql(ctx, sqlbuilder.SQL(' AND ').join(where), order='ASC')
        geom = ctx.geoms[0] if ctx.geoms else None
        ignore = set(control_fields())
        cursor = ctx.con.conn.cursor(name='gvsigol_history_export')
        cursor.itersize = EXPORT_BATCH
        try:
            cursor.execute(query, params)
            pending = list(structure)
            while True:
                batch = cursor.fetchmany(EXPORT_BATCH)
                if not batch:
                    break
                for (_hid, pk, op, changed_at, txid, usr, label, old_row, new_row) in batch:
                    while pending and pending[0]['date'] <= changed_at:
                        yield pending.pop(0)
                    before = {k: v for k, v in (old_row or {}).items() if k != geom and k not in ignore}
                    after = {k: v for k, v in (new_row or {}).items() if k != geom and k not in ignore}
                    if op == 'I':
                        values = {k: v for k, v in after.items() if v is not None}
                        yield _export_row(changed_at, usr, label, txid, 'insert', pk, '', after=values or None)
                    elif op == 'D':
                        values = {k: v for k, v in before.items() if v is not None}
                        yield _export_row(changed_at, usr, label, txid, 'delete', pk, '', before=values or None)
                    elif op == 'C':
                        for name, value in before.items():
                            yield _export_row(changed_at, usr, label, txid, 'column_values', pk, name, before=value)
                    else:
                        fields = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
                        for name in fields:
                            yield _export_row(changed_at, usr, label, txid, 'update', pk, name,
                                              before.get(name), after.get(name))
                        if geom and new_row is not None and (old_row or {}).get(geom) != new_row.get(geom):
                            yield _export_row(changed_at, usr, label, txid, 'geometry', pk, geom)
            for row in pending:
                yield row
        finally:
            cursor.close()


def operation_changes(layer, txid, limit=500, offset=0):
    with LayerHistoryContext(layer) as ctx:
        return _changes_query(ctx, sqlbuilder.SQL('h.txid = %s'), [int(txid)], limit, offset)


def feature_history(layer, pk):
    """Versiones de un registro (también de los borrados), de la más reciente a la más antigua."""
    with LayerHistoryContext(layer) as ctx:
        return _changes_query(ctx, sqlbuilder.SQL('h.pk = %s'), [str(pk)])


def deleted_features(layer, date_from=None, limit=100, offset=0):
    """Registros borrados que no se han vuelto a crear (candidatos a recuperar)."""
    with LayerHistoryContext(layer) as ctx:
        where = [sqlbuilder.SQL("h.op = 'D' AND h.next_op IS NULL AND t.{pk} IS NULL").format(
            pk=sqlbuilder.Identifier(ctx.pk))]
        params = []
        if date_from is not None:
            where.append(sqlbuilder.SQL('h.changed_at >= %s'))
            params.append(_aware(date_from))
        return _changes_query(ctx, sqlbuilder.SQL(' AND ').join(where), params, limit, offset)


# ---------------------------------------------------------------------------
# Restauración y deshacer
# ---------------------------------------------------------------------------

PLAN_TABLE = '_gvsigol_history_plan'


class RestoreConflict(LayerHistoryError):
    """Deshacer pisaría cambios posteriores de los mismos registros."""

    def __init__(self, message, pks):
        super().__init__(message)
        self.pks = pks


def _table_columns(ctx):
    """[(nombre, tipo, insertable)] de las columnas de la tabla de datos."""
    ctx.cursor.execute("""
        SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attgenerated = '', a.attidentity
        FROM pg_attribute a
        WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attnum""", [ctx.data_ident.as_string(ctx.con.conn)])
    return ctx.cursor.fetchall()


def _prepare(ctx):
    cols = _table_columns(ctx)
    ctx.columns = cols
    ctx.pk_type = next((c[1] for c in cols if c[0] == ctx.pk), 'text')
    ctx.pk_identity_always = any(c[0] == ctx.pk and c[3] == 'a' for c in cols)


def _build_plan(ctx, mode, value, pks=None, key_map=None):
    """
    Tabla temporal con la acción para cada registro afectado: el primer cambio
    posterior a la fecha (restaurar) o el primero de la transacción (deshacer)
    dice cómo estaba el registro antes.

    ``key_map`` traduce nombres de columna de old_row ({nombre_guardado: nombre_al_restaurar})
    cuando la restauración deshace renombrados.
    """
    plan = sqlbuilder.Identifier(PLAN_TABLE)
    ctx.cursor.execute(sqlbuilder.SQL('DROP TABLE IF EXISTS {p}').format(p=plan))
    where = [sqlbuilder.SQL('changed_at > %s') if mode == 'date' else sqlbuilder.SQL('txid = %s')]
    params = [_aware(value) if mode == 'date' else int(value)]
    if pks:
        where.append(sqlbuilder.SQL('pk = ANY(%s)'))
        params.append([str(p) for p in pks])
    ctx.cursor.execute(sqlbuilder.SQL("""
        CREATE TEMP TABLE {p} ON COMMIT DROP AS
        SELECT DISTINCT ON (pk) pk, op, old_row, id
        FROM {h} WHERE {w}
        ORDER BY pk, (op = 'C'), id""").format(
            p=plan, h=ctx.hist_ident, w=sqlbuilder.SQL(' AND ').join(where)), params)
    key_map = key_map or {}
    if key_map:
        key_expr = sqlbuilder.SQL('CASE e.key {whens} ELSE e.key END').format(
            whens=sqlbuilder.SQL(' ').join([
                sqlbuilder.SQL('WHEN {} THEN {}').format(sqlbuilder.Literal(k), sqlbuilder.Literal(v))
                for k, v in key_map.items()]))
    else:
        key_expr = sqlbuilder.SQL('e.key')
    # El old_row del primer cambio no tiene las columnas que no existían entonces (o
    # con el nombre de entonces), y los cambios 'C' solo tienen la columna borrada: para
    # cada columna se toma el valor del primer cambio (posterior a la fecha, o de la
    # transacción al deshacer) que la tiene, es decir, el que tenía antes de cambiarla.
    source = sqlbuilder.SQL('{h} h').format(h=ctx.hist_ident)
    hwhere = sqlbuilder.SQL(' AND ').join(
        [sqlbuilder.SQL("h.op <> 'I'")] + [sqlbuilder.SQL('h.') + w for w in where])
    hparams = params
    ctx.cursor.execute(sqlbuilder.SQL("""
        UPDATE {p} p SET old_row = m.merged
        FROM (
            SELECT s.pk, jsonb_object_agg(s.key, s.value) AS merged
            FROM (
                SELECT DISTINCT ON (h.pk, {key}) h.pk, {key} AS key, e.value
                FROM {src} CROSS JOIN LATERAL jsonb_each(h.old_row) e
                WHERE {w}
                ORDER BY h.pk, {key}, h.id
            ) s GROUP BY s.pk
        ) m
        WHERE m.pk = p.pk AND p.op <> 'I'""").format(
            p=plan, key=key_expr, src=source, w=hwhere), hparams)


def _restorable_columns(ctx):
    ctrl = set(control_fields())
    keep = getattr(ctx, 'keep_columns', set())
    return [c for c in ctx.columns if c[2] and c[0] not in ctrl and c[0] != ctx.pk and c[0] not in keep]


def _mark_differs(ctx):
    """
    Marca en el plan los registros con algún campo guardado distinto del valor actual.
    La fila actual (con la geometría en EWKB) se calcula una sola vez por registro.
    """
    plan = sqlbuilder.Identifier(PLAN_TABLE)
    cols = [c[0] for c in _restorable_columns(ctx)]
    ctx.cursor.execute(sqlbuilder.SQL(
        'ALTER TABLE {p} ADD COLUMN IF NOT EXISTS differs boolean NOT NULL DEFAULT false').format(p=plan))
    ctx.cursor.execute(sqlbuilder.SQL("""
        UPDATE {p} p SET differs = EXISTS (
            SELECT 1 FROM jsonb_each(p.old_row) e
            WHERE e.key = ANY(%s) AND e.value IS DISTINCT FROM (c.cur -> e.key))
        FROM {data} t CROSS JOIN LATERAL (SELECT {row} AS cur OFFSET 0) c
        WHERE t.{pk} = CAST(p.pk AS {pktype}) AND p.op <> 'I'""").format(
            p=plan, data=ctx.data_ident, row=ctx.row_json('t'),
            pk=sqlbuilder.Identifier(ctx.pk), pktype=sqlbuilder.SQL(ctx.pk_type)), [cols])


def _plan_counts(ctx):
    _mark_differs(ctx)
    ctx.cursor.execute(sqlbuilder.SQL("""
        SELECT count(*) FILTER (WHERE p.op = 'I' AND t.{pk} IS NOT NULL),
               count(*) FILTER (WHERE p.op <> 'I' AND t.{pk} IS NOT NULL AND p.differs),
               count(*) FILTER (WHERE p.op NOT IN ('I', 'C') AND t.{pk} IS NULL)
        FROM {p} p LEFT JOIN {data} t ON t.{pk} = CAST(p.pk AS {pktype})""").format(
            pk=sqlbuilder.Identifier(ctx.pk),
            p=sqlbuilder.Identifier(PLAN_TABLE), data=ctx.data_ident,
            pktype=sqlbuilder.SQL(ctx.pk_type)))
    deleted, updated, inserted = ctx.cursor.fetchone()
    return {'deleted': deleted, 'updated': updated, 'inserted': inserted}


def _control_assignments(ctx, username, source):
    """SET/valores de los campos de control al restaurar (la versión siempre avanza)."""
    names = {c[0] for c in ctx.columns}
    version = getattr(settings, 'VERSION_FIELD', 'feat_version_gvol')
    date = getattr(settings, 'DATE_FIELD', 'feat_date_gvol')
    out = []
    if version in names:
        out.append((version, sqlbuilder.SQL('COALESCE({s}.{v}, 0) + 1').format(
            s=sqlbuilder.Identifier(source), v=sqlbuilder.Identifier(version))))
    for name in (date, 'last_modification'):
        if name in names:
            out.append((name, sqlbuilder.SQL('now()')))
    if 'modified_by' in names:
        out.append(('modified_by', sqlbuilder.Literal(username)))
    return out


def _apply_plan(ctx, username):
    cols = _restorable_columns(ctx)
    pk = sqlbuilder.Identifier(ctx.pk)
    plan = sqlbuilder.Identifier(PLAN_TABLE)
    pktype = sqlbuilder.SQL(ctx.pk_type)
    _mark_differs(ctx)

    # 1. Registros que no existían: se borran
    ctx.cursor.execute(sqlbuilder.SQL(
        "DELETE FROM {data} t USING {p} p WHERE t.{pk} = CAST(p.pk AS {pktype}) AND p.op = 'I'").format(
            data=ctx.data_ident, p=plan, pk=pk, pktype=pktype))
    deleted = ctx.cursor.rowcount

    # 2. Registros modificados: se vuelven a los valores guardados (una columna que
    #    no está en old_row ni en cambios posteriores conserva su valor)
    updated = 0
    if cols:
        sets = [sqlbuilder.SQL('{c} = CASE WHEN p.old_row ? {k} THEN r.{c} ELSE t.{c} END').format(
            c=sqlbuilder.Identifier(c[0]), k=sqlbuilder.Literal(c[0])) for c in cols]
        sets += [sqlbuilder.SQL('{c} = {v}').format(c=sqlbuilder.Identifier(n), v=v)
                 for n, v in _control_assignments(ctx, username, 't')]
        ctx.cursor.execute(sqlbuilder.SQL("""
            UPDATE {data} t SET {sets}
            FROM {p} p CROSS JOIN LATERAL jsonb_populate_record(NULL::{data}, p.old_row) r
            WHERE t.{pk} = CAST(p.pk AS {pktype}) AND p.op <> 'I' AND p.differs""").format(
                data=ctx.data_ident, sets=sqlbuilder.SQL(', ').join(sets), p=plan, pk=pk,
                pktype=pktype))
        updated = ctx.cursor.rowcount

    # 3. Registros borrados: se vuelven a crear con su misma clave (los que solo
    #    tienen datos de una columna borrada, no: no hay el registro completo)
    control = _control_assignments(ctx, username, 'r')
    control_names = [n for n, _v in control]
    insert_cols = [ctx.pk] + [c[0] for c in cols] + control_names
    values = [sqlbuilder.SQL('r.{}').format(sqlbuilder.Identifier(n)) for n in [ctx.pk] + [c[0] for c in cols]]
    values += [v for _n, v in control]
    ctx.cursor.execute(sqlbuilder.SQL("""
        INSERT INTO {data} ({cols}) {overriding}
        SELECT {values}
        FROM {p} p CROSS JOIN LATERAL jsonb_populate_record(NULL::{data}, p.old_row) r
        WHERE p.op NOT IN ('I', 'C') AND NOT EXISTS (
            SELECT 1 FROM {data} t WHERE t.{pk} = CAST(p.pk AS {pktype}))""").format(
            data=ctx.data_ident,
            cols=sqlbuilder.SQL(', ').join([sqlbuilder.Identifier(c) for c in insert_cols]),
            overriding=sqlbuilder.SQL('OVERRIDING SYSTEM VALUE' if ctx.pk_identity_always else ''),
            values=sqlbuilder.SQL(', ').join(values), p=plan, pk=pk, pktype=pktype))
    inserted = ctx.cursor.rowcount
    return {'deleted': deleted, 'updated': updated, 'inserted': inserted}


# --- Estructura (columnas) -------------------------------------------------

def _columns_log_exists(ctx):
    ctx.cursor.execute('SELECT to_regclass(%s) IS NOT NULL', [
        sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG).as_string(ctx.con.conn)])
    return ctx.cursor.fetchone()[0]


def _columns_snapshot(ctx, where, params, order='DESC'):
    ctx.cursor.execute(sqlbuilder.SQL(
        'SELECT columns FROM {log} WHERE hist_table = %s AND {w} ORDER BY id {o} LIMIT 1').format(
            log=sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG), w=where, o=sqlbuilder.SQL(order)),
        [ctx.lct.history_table] + list(params))
    row = ctx.cursor.fetchone()
    return row[0] if row else None


def _columns_changed_by(ctx, txid):
    """
    (antes, después) de la estructura si la operación ``txid`` cambió columnas
    (p. ej. la calculadora al crear un campo); si no, None.
    """
    if not _columns_log_exists(ctx):
        return None
    tracked = sqlbuilder.SQL(' AND tracked') if _columns_log_has(ctx.cursor, 'tracked') else sqlbuilder.SQL('')
    after = _columns_snapshot(ctx, sqlbuilder.SQL('txid = %s') + tracked, [int(txid)])
    if after is None:
        return None
    ctx.cursor.execute(sqlbuilder.SQL(
        'SELECT min(id) FROM {log} WHERE hist_table = %s AND txid = %s{tracked}').format(
            log=sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG), tracked=tracked),
        [ctx.lct.history_table, int(txid)])
    first_id = ctx.cursor.fetchone()[0]
    # La anterior, aunque sea no controlada (lo que se cambió por fuera justo antes)
    before = _columns_snapshot(ctx, sqlbuilder.SQL('id < %s'), [first_id])
    if before is None:
        return None
    return before, after


# --- Cambios de columnas hechos fuera de gvSIG Online ------------------------

def _snapshots(ctx):
    """Anotaciones de estructura de la capa: [(id, fecha, txid, columnas, controlada)]."""
    if not _columns_log_exists(ctx):
        return []
    tracked = sqlbuilder.SQL('tracked') if _columns_log_has(ctx.cursor, 'tracked') else sqlbuilder.SQL('TRUE')
    ctx.cursor.execute(sqlbuilder.SQL(
        'SELECT id, changed_at, txid, columns, {tracked} FROM {log} WHERE hist_table = %s ORDER BY id').format(
            tracked=tracked, log=sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG)), [ctx.lct.history_table])
    return ctx.cursor.fetchall()


def _step_changes(before, after):
    """
    Qué cambió de ``before`` a ``after``: {'added': [nombre], 'removed': [nombre],
    'renamed': [(antes, después)], 'retyped': [nombre]}.
    """
    diff = _diff_columns(before, after, set())
    renamed = dict(diff['rename'])
    old_types = {c[1]: c[2] for c in before}
    new_types = {c[1]: c[2] for c in after}
    retyped = [n for n in new_types if n in old_types and n not in renamed
               and old_types[n] and new_types[n] and old_types[n] != new_types[n]]
    added = [n for n, _t in diff['add']] + [n for n in diff['skipped'] if n in new_types]
    return {'added': added, 'removed': list(diff['drop']), 'renamed': [list(r) for r in diff['rename']],
            'retyped': retyped}


def _has_step_changes(step):
    return any(step[k] for k in ('added', 'removed', 'renamed', 'retyped'))


def _revert_step(desired, before, after, keep=()):
    """
    Deshace sobre ``desired`` (estructura objetivo) un cambio controlado before→after.
    Las columnas de ``keep`` (añadidas por fuera después) no se quitan ni se renombran
    aunque coincidan en nombre con una que creó gvSIG Online antes.
    """
    back = _diff_columns(after, before, set())
    names = {c[1] for c in desired}
    renames = {a: b for a, b in back['rename'] if a in names and b not in names and a not in keep}
    drops = {n for n in back['drop'] if n in names and n not in keep}
    result = []
    for c in desired:
        if c[1] in drops:
            continue
        result.append([c[0], renames.get(c[1], c[1]), c[2]])
    present = {c[1] for c in result}
    for name, sql_type in back['add']:
        if name not in present:
            result.append([None, name, sql_type])
    return result


def _outside_warnings(steps, current_names=None):
    """
    Avisos de los cambios no controlados: [{'type', 'columns', 'date'}]. Con
    ``current_names`` (columnas actuales) se omiten los que ya no importan: columnas
    añadidas, renombradas o con el tipo cambiado por fuera que ya no existen (p. ej.
    las quitó después una restauración). Las borradas por fuera se avisan siempre:
    sus datos no se pueden recuperar.
    """
    warnings = []
    for date, step in steps:
        for key, wtype in (('added', 'outside_added'), ('removed', 'outside_removed'),
                           ('renamed', 'outside_renamed'), ('retyped', 'outside_retyped')):
            cols = step[key]
            if current_names is not None and key != 'removed':
                cols = [c for c in cols if (c[1] if key == 'renamed' else c) in current_names]
            if cols:
                warnings.append({'type': wtype, 'columns': cols, 'date': date})
    return warnings


def _column_plan(ctx, mode, value, pks):
    """
    Qué hacer con las columnas al restaurar (``mode`` 'date') o deshacer ('txid'):
    {'changes': cambios de columnas a aplicar (solo los controlados) o None,
     'key_map': {nombre guardado: nombre en la tabla restaurada},
     'keep': columnas cuyos datos no se tocan (añadidas o con el tipo cambiado por fuera),
     'warnings': avisos de lo que no se puede recuperar}.

    Los cambios de columnas hechos fuera de gvSIG Online no se revierten: una columna
    añadida por fuera se queda como está, una borrada por fuera no se puede recuperar y
    una renombrada por fuera conserva el nombre nuevo (sus valores sí se restauran).
    """
    plan = {'changes': None, 'key_map': {}, 'keep': set(), 'warnings': [], 'target_names': None}
    snaps = _snapshots(ctx)
    if not snaps:
        return plan
    protected = _protected_columns(ctx)
    current = current_columns(ctx.cursor, ctx.schema, ctx.table)

    tracked_by_txid = None
    if mode == 'date':
        date = _aware(value)
        base = 0
        for i, snap in enumerate(snaps):
            if snap[1] <= date:
                base = i
        first_step = base + 1
    else:
        tracked_by_txid = _columns_changed_by(ctx, value)
        in_tx = [i for i, snap in enumerate(snaps) if snap[2] == int(value)]
        if in_tx:
            first_step = in_tx[0]
        else:
            ctx.cursor.execute(sqlbuilder.SQL('SELECT min(changed_at) FROM {h} WHERE txid = %s').format(
                h=ctx.hist_ident), [int(value)])
            when = ctx.cursor.fetchone()[0]
            first_step = next((i for i, snap in enumerate(snaps) if when is not None and snap[1] > when),
                              len(snaps))

    # Columnas que había en el momento al que se vuelve
    point = snaps[min(max(first_step - 1, 0), len(snaps) - 1)][3]
    target_names = {c[1] for c in point}

    revert_tracked = mode == 'date' and not pks
    desired = [list(c) for c in current]
    names = {c[1]: c[1] for c in current}  # nombre en un momento -> nombre en la tabla final
    outside = []
    for i in range(len(snaps) - 1, max(first_step, 1) - 1, -1):
        before, after = snaps[i - 1][3], snaps[i][3]
        is_tracked = snaps[i][4]
        if mode == 'txid' and snaps[i][2] == int(value):
            continue  # los cambios de la propia operación los deshace _undo_column_changes
        step = _step_changes(before, after)
        if not _has_step_changes(step):
            continue
        if is_tracked and revert_tracked:
            desired = _revert_step(desired, before, after, plan['keep'])
            continue
        # Se conserva: los valores guardados con el nombre de antes van al nombre actual
        for old, new in step['renamed']:
            if new in names:
                names[old] = names[new]
        if not is_tracked:
            outside.append((snaps[i][1], step))
            for name in step['added'] + step['retyped']:
                if name in names:
                    plan['keep'].add(names[name])
    outside.reverse()
    plan['warnings'] = _outside_warnings(outside, {c[1] for c in current})

    if revert_tracked:
        changes = _diff_columns(current, desired, protected | plan['keep'])
        changes['skipped'] = [n for n in changes['skipped'] if n not in plan['keep']]
        plan['changes'] = changes
        # Las anotaciones posteriores a un renombrado usan el nombre nuevo
        plan['key_map'].update({a: b for a, b in changes['rename']})
    elif tracked_by_txid is not None:
        changes = _undo_column_changes(current, tracked_by_txid[0], tracked_by_txid[1], protected | plan['keep'])
        changes['skipped'] = [n for n in changes['skipped'] if n not in plan['keep']]
        plan['changes'] = changes
        plan['key_map'].update({a: b for a, b in changes['rename']})
    plan['key_map'].update({k: v for k, v in names.items() if k != v and k not in plan['key_map']})
    plan['target_names'] = {plan['key_map'].get(n, n) for n in target_names}
    return plan


def _columns_changed_at(ctx, txid):
    if not _columns_log_exists(ctx):
        return None
    ctx.cursor.execute(sqlbuilder.SQL('SELECT min(changed_at) FROM {log} WHERE hist_table = %s AND txid = %s').format(
        log=sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG)), [ctx.lct.history_table, int(txid)])
    return ctx.cursor.fetchone()[0]


def _missing_features(ctx):
    """
    Registros que según el historial existen pero no están en la tabla: se borraron sin
    pasar por los triggers (TRUNCATE, triggers desactivados...).
    """
    ctx.cursor.execute(sqlbuilder.SQL("""
        SELECT count(*) FROM (
            SELECT DISTINCT ON (pk) pk, op FROM {h} WHERE op <> 'C' ORDER BY pk, id DESC
        ) l
        WHERE l.op <> 'D' AND NOT EXISTS (SELECT 1 FROM {data} t WHERE t.{pk}::text = l.pk)""").format(
            h=ctx.hist_ident, data=ctx.data_ident, pk=sqlbuilder.Identifier(ctx.pk)))
    return ctx.cursor.fetchone()[0]


def _triggers_off(ctx):
    """Los triggers de histórico faltan o están desactivados en la base de datos."""
    if not ctx.lct.is_enabled:
        return False
    found = installed_triggers(ctx.cursor, ctx.schema, ctx.table)
    expected = {TRIGGER_PREFIX + suffix for suffix, _e, _r in TRIGGER_EVENTS}
    return not expected.issubset(found) or not all(found[n] for n in expected)


def _unrestorable_values(ctx, target_names=None):
    """
    Columnas que existían en el momento al que se vuelve (``target_names``) y tienen
    valores guardados en el plan, pero ya no están en la tabla.
    """
    ctx.cursor.execute(sqlbuilder.SQL(
        "SELECT DISTINCT k FROM {p} p CROSS JOIN LATERAL jsonb_object_keys(p.old_row) k WHERE p.op <> 'I'").format(
            p=sqlbuilder.Identifier(PLAN_TABLE)))
    present = {c[0] for c in ctx.columns}
    return sorted(r[0] for r in ctx.cursor.fetchall()
                  if r[0] not in present and (target_names is None or r[0] in target_names))


def untracked_changes(layer):
    """
    Cambios de la capa que el historial no controla, para avisar en el visor:
    {'columns': avisos de cambios de columnas hechos fuera de gvSIG Online,
     'missing_features': registros que desaparecieron sin quedar en el historial,
     'triggers_off': los triggers de histórico faltan o están desactivados}.
    Antes anota la estructura actual si alguien la ha cambiado por fuera.
    """
    log_layer_columns(layer, label=external_columns_label(), tracked=False)
    with LayerHistoryContext(layer) as ctx:
        snaps = _snapshots(ctx)
        outside = []
        for i in range(1, len(snaps)):
            if not snaps[i][4]:
                step = _step_changes(snaps[i - 1][3], snaps[i][3])
                if _has_step_changes(step):
                    outside.append((snaps[i][1], step))
        current = {c[1] for c in current_columns(ctx.cursor, ctx.schema, ctx.table)}
        return {
            'columns': _outside_warnings(outside, current),
            'gaps': [g for g in history_gaps(ctx.cursor, ctx.lct.history_table) if g['date_to'] is not None],
            'missing_features': _missing_features(ctx),
            'triggers_off': _triggers_off(ctx),
        }


def _diff_columns(current, target, protected):
    """
    Cambios para pasar de las columnas ``current`` a ``target`` (listas de
    [posición, nombre, tipo]). Se emparejan primero por nombre y luego por posición
    (un renombrado conserva la posición). Devuelve {'rename': [(actual, destino)],
    'drop': [nombre], 'add': [(nombre, tipo)], 'skipped': [nombre]}.
    """
    cur = {c[1]: c for c in current}
    tgt = {c[1]: c for c in target}
    same = set(cur) & set(tgt)
    cur_rest = {n: c for n, c in cur.items() if n not in same}
    tgt_rest = {n: c for n, c in tgt.items() if n not in same}
    tgt_by_num = {c[0]: c for c in tgt_rest.values() if c[0] is not None}
    renames = []
    for name, c in sorted(cur_rest.items(), key=lambda kv: kv[1][0] or 0):
        t = tgt_by_num.get(c[0])
        if t is not None and t[1] not in cur:
            renames.append((name, t[1]))
            tgt_rest.pop(t[1], None)
            tgt_by_num.pop(c[0], None)
    renamed = {a for a, _b in renames}
    drops, skipped = [], []
    for name in sorted(cur_rest, key=lambda n: cur_rest[n][0] or 0):
        if name in renamed:
            continue
        (skipped if name in protected else drops).append(name)
    adds = []
    for name, t in sorted(tgt_rest.items(), key=lambda kv: kv[1][0] or 0):
        if t[2]:
            adds.append((name, t[2]))
        else:
            skipped.append(name)  # sin tipo conocido (anotación reconstruida)
    return {'rename': renames, 'drop': drops, 'add': adds, 'skipped': skipped}


def _undo_column_changes(current, before, after, protected):
    """Deshace solo los cambios de columnas de una operación que siguen tal cual."""
    diff = _diff_columns(after, before, protected)
    names = {c[1] for c in current}
    return {
        'rename': [(a, b) for a, b in diff['rename'] if a in names and b not in names],
        'drop': [n for n in diff['drop'] if n in names],
        'add': [(n, t) for n, t in diff['add'] if n not in names],
        'skipped': diff['skipped'],
    }


def _has_column_changes(changes):
    return bool(changes and (changes['rename'] or changes['drop'] or changes['add']))


def _protected_columns(ctx):
    return set([ctx.pk] + list(ctx.geoms) + control_fields())


def _saved_field(ctx, name, mode, value):
    """
    Cómo era una columna borrada por gvSIG Online que se vuelve a crear: el borrado de
    la operación que se deshace (``mode`` 'txid') o el primero después de la fecha a la
    que se restaura ('date'). None si no consta.
    """
    if not _dropped_fields_exists(ctx.cursor):
        return None
    if mode == 'txid':
        cond, param = sqlbuilder.SQL('txid = %s'), int(value)
    else:
        cond, param = sqlbuilder.SQL('changed_at > %s'), _aware(value)
    ctx.cursor.execute(sqlbuilder.SQL("""
        SELECT not_null, default_expr, field_conf, enumeration FROM {t}
        WHERE hist_table = %s AND name = %s AND {cond}
        ORDER BY changed_at, id LIMIT 1""").format(
            t=sqlbuilder.Identifier(HISTORY_SCHEMA, DROPPED_FIELDS), cond=cond),
        [ctx.lct.history_table, name, param])
    row = ctx.cursor.fetchone()
    if not row:
        return None
    return {'notnull': bool(row[0]), 'default': row[1], 'field_conf': row[2], 'enumeration': row[3]}


def _apply_column_changes(ctx, changes, phase, mode=None, value=None):
    """
    Fase 'before' (renombrar y añadir, antes de los datos) o 'after' (borrar). Una
    columna que se vuelve a crear recupera su valor por defecto; el NOT NULL se pone
    después de restaurar los datos (_finish_readded). Quedan en ``ctx.readded``.
    """
    data = ctx.data_ident
    if phase == 'before':
        ctx.readded = {}
        for old, new in changes['rename']:
            ctx.cursor.execute(sqlbuilder.SQL('ALTER TABLE {t} RENAME COLUMN {a} TO {b}').format(
                t=data, a=sqlbuilder.Identifier(old), b=sqlbuilder.Identifier(new)))
        for name, sql_type in changes['add']:
            ctx.cursor.execute(sqlbuilder.SQL('ALTER TABLE {t} ADD COLUMN {c} {typ}').format(
                t=data, c=sqlbuilder.Identifier(name), typ=sqlbuilder.SQL(sql_type)))
            saved = _saved_field(ctx, name, mode, value) if mode else None
            if saved is None:
                continue
            saved['default_restored'] = None
            if saved['default']:
                # El valor por defecto puede depender de algo que ya no existe (p. ej. la
                # secuencia de la columna, que se borró con ella)
                ctx.cursor.execute('SAVEPOINT gvsigol_history_default')
                try:
                    ctx.cursor.execute(sqlbuilder.SQL('ALTER TABLE {t} ALTER COLUMN {c} SET DEFAULT {d}').format(
                        t=data, c=sqlbuilder.Identifier(name), d=sqlbuilder.SQL(saved['default'])))
                    ctx.cursor.execute('RELEASE SAVEPOINT gvsigol_history_default')
                    saved['default_restored'] = True
                except psycopg2.Error:
                    ctx.cursor.execute('ROLLBACK TO SAVEPOINT gvsigol_history_default')
                    saved['default_restored'] = False
            ctx.readded[name] = saved
    else:
        for name in changes['drop']:
            field_conf, enumeration = layer_field_meta(ctx.layer, name)
            save_field_definition(ctx.cursor, ctx.lct.history_table, ctx.schema, ctx.table, name,
                                  field_conf, enumeration)
            save_column_values(ctx.cursor, ctx.schema, ctx.table, name)
            ctx.cursor.execute(sqlbuilder.SQL('ALTER TABLE {t} DROP COLUMN {c}').format(
                t=data, c=sqlbuilder.Identifier(name)))


def _finish_readded(ctx):
    """
    Tras restaurar los datos: las columnas que se han vuelto a crear y eran NOT NULL lo
    vuelven a ser si ningún registro ha quedado vacío; si no, se quedan admitiendo
    vacíos y se avisa. Devuelve los avisos.
    """
    warnings = []
    for name, saved in sorted((getattr(ctx, 'readded', None) or {}).items()):
        if saved.get('default_restored') is False:
            warnings.append({'type': 'default_not_restored', 'columns': [name], 'default': saved['default']})
        saved['nullable'] = True
        if not saved['notnull']:
            continue
        col = sqlbuilder.Identifier(name)
        ctx.cursor.execute(sqlbuilder.SQL('SELECT count(*) FROM {t} WHERE {c} IS NULL').format(
            t=ctx.data_ident, c=col))
        nulls = ctx.cursor.fetchone()[0]
        if nulls:
            warnings.append({'type': 'restored_nullable', 'columns': [name], 'count': nulls})
            continue
        ctx.cursor.execute(sqlbuilder.SQL('ALTER TABLE {t} ALTER COLUMN {c} SET NOT NULL').format(
            t=ctx.data_ident, c=col))
        saved['nullable'] = False
    return warnings


def _column_result(changes):
    if not changes:
        return {'dropped': [], 'added': [], 'renamed': [], 'skipped': []}
    return {
        'dropped': list(changes['drop']),
        'added': [n for n, _t in changes['add']],
        'renamed': [[a, b] for a, b in changes['rename']],
        'skipped': list(changes['skipped']),
    }


def _restore_field_conf(layer, conf, name, saved):
    """Vuelve a poner la configuración que tenía en la capa un campo que se ha vuelto a crear."""
    from gvsigol_services.models import Enumeration, LayerFieldEnumeration
    field_conf = saved.get('field_conf')
    if field_conf:
        entry = dict(field_conf)
        entry['name'] = name
        entry['nullable'] = saved.get('nullable', True)
        if not entry['nullable']:
            entry['mandatory'] = True
        fields = [f for f in conf.get('fields', []) if f.get('name') != name]
        fields.append(entry)
        conf['fields'] = fields
    enum = saved.get('enumeration')
    if enum and enum.get('enumeration_id') and \
            Enumeration.objects.filter(id=enum['enumeration_id']).exists() and \
            not LayerFieldEnumeration.objects.filter(layer=layer, field=name).exists():
        LayerFieldEnumeration.objects.create(layer=layer, field=name, enumeration_id=enum['enumeration_id'],
                                             multiple=bool(enum.get('multiple')))


def _refresh_layer_after_columns(layer, changes, readded=None):
    """
    Tras cambiar columnas: configuración de campos de la capa (la de antes, en los que
    se vuelven a crear), enumeraciones y disparadores de los campos borrados, y
    GeoServer. Si algo falla se registra pero la restauración ya está hecha.
    """
    from gvsigol_services.models import LayerConnectionTrigger, LayerFieldEnumeration, Trigger
    try:
        conf = _layer_conf(layer)
        for old, new in changes['rename']:
            for f in conf.get('fields', []):
                if f.get('name') == old:
                    f['name'] = new
            LayerFieldEnumeration.objects.filter(layer=layer, field=old).update(field=new)
        layer.conf = conf
        for name in changes['drop']:
            LayerFieldEnumeration.objects.filter(layer=layer, field=name).delete()
            for trigger in Trigger.objects.filter(layer=layer, field=name):
                try:
                    trigger.drop()
                except Exception:
                    logger.exception('Error dropping field trigger')
                trigger.delete()
            LayerConnectionTrigger.objects.filter(layer=layer, field_name=name).delete()
        for name, saved in (readded or {}).items():
            try:
                _restore_field_conf(layer, conf, name, saved)
            except Exception:
                logger.exception('Error restoring field conf of %s', name)
        layer.conf = conf
        layer.save()
    except Exception:
        logger.exception('Error updating layer conf after restoring columns')
    try:
        from gvsigol_services import geographic_servers
        gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
        expose_pks = gs.datastore_check_exposed_pks(layer.datastore)
        gs.reload_featuretype(layer, nativeBoundingBox=False, latLonBoundingBox=False)
        gs.reload_nodes()
        layer.get_config_manager().refresh_field_conf(include_pks=expose_pks)
        layer.save()
    except Exception:
        logger.exception('Error refreshing GeoServer after restoring columns')


def _run_restore(layer, mode, value, pks, dry_run, username, label, check_conflicts=False):
    # Cambios de columnas hechos fuera de gvSIG Online que no constan todavía
    log_layer_columns(layer, label=external_columns_label(), tracked=False)
    with LayerHistoryContext(layer) as ctx:
        cplan = _column_plan(ctx, mode, value, pks)
        changes = cplan['changes']
        warnings = list(cplan['warnings'])
        if not pks:
            missing = _missing_features(ctx)
            if missing:
                warnings.append({'type': 'features_deleted_outside', 'count': missing})
        if _triggers_off(ctx):
            warnings.append({'type': 'triggers_off'})
        # Periodos sin historial entre el momento al que se vuelve y ahora
        if mode == 'date':
            point = value
        else:
            ctx.cursor.execute(sqlbuilder.SQL('SELECT min(changed_at) FROM {h} WHERE txid = %s').format(
                h=ctx.hist_ident), [int(value)])
            point = ctx.cursor.fetchone()[0]
            if point is None:
                point = (_columns_changed_at(ctx, value) or timezone.now())
        warnings.extend(_gap_warnings(
            [g for g in history_gaps(ctx.cursor, ctx.lct.history_table, after=point) if g['date_to'] is not None]))
        ctx.keep_columns = cplan['keep']
        _prepare(ctx)
        _build_plan(ctx, mode, value, pks, key_map=cplan['key_map'])
        if check_conflicts:
            # Deshacer: los registros de la transacción no deben tener cambios posteriores
            ctx.cursor.execute(sqlbuilder.SQL("""
                SELECT DISTINCT h.pk FROM {h} h JOIN {p} p ON p.pk = h.pk
                WHERE h.txid <> %s AND h.id > p.id AND p.op <> 'C' ORDER BY h.pk LIMIT 100""").format(
                    h=ctx.hist_ident, p=sqlbuilder.Identifier(PLAN_TABLE)), [int(value)])
            conflicts = [r[0] for r in ctx.cursor.fetchall()]
            if conflicts:
                raise RestoreConflict(
                    _('Some features were modified after this operation; undoing it would overwrite those changes'),
                    conflicts)
        rplan = _resource_plan(ctx, mode, value, pks)
        if rplan['missing']:
            warnings.append({'type': 'resources_not_restorable',
                             'columns': [d.get('title') or '' for d in rplan['missing']],
                             'count': len(rplan['missing'])})
        resource_counts = {'resources_removed': len(rplan['remove']), 'resources_restored': len(rplan['restore'])}
        if dry_run:
            if _has_column_changes(changes):
                # Vista previa con la estructura ya restaurada, sin confirmar nada
                _apply_column_changes(ctx, changes, 'before', mode, value)
                _prepare(ctx)
            counts = _plan_counts(ctx)
            lost = _unrestorable_values(ctx, cplan['target_names'])
            if lost:
                warnings.append({'type': 'values_not_restorable', 'columns': lost})
            readded = getattr(ctx, 'readded', None) or {}
            if any(v['notnull'] or v.get('default_restored') is False for v in readded.values()):
                # Para saber si se podrá volver a poner el NOT NULL hay que restaurar los
                # datos: se hace y se deshace (no se confirma nada)
                _apply_plan(ctx, username or '')
                warnings.extend(_finish_readded(ctx))
            ctx.con.conn.rollback()
            return dict(counts, dry_run=True, columns=_column_result(changes), warnings=warnings, **resource_counts)
        ctx.cursor.execute('SELECT set_config(%s, %s, true)', [LABEL_SETTING, label[:250]])
        if username:
            ctx.cursor.execute('SELECT set_config(%s, %s, true)', [USER_SETTING, username])
        if _has_column_changes(changes):
            _apply_column_changes(ctx, changes, 'before', mode, value)
            # Se anota ya: el trigger no debe tomarlo por un cambio hecho por fuera
            log_columns(ctx.cursor, ctx.lct.history_table, ctx.schema, ctx.table)
            _prepare(ctx)
        lost = _unrestorable_values(ctx, cplan['target_names'])
        if lost:
            warnings.append({'type': 'values_not_restorable', 'columns': lost})
        result = _apply_plan(ctx, username or '')
        warnings.extend(_finish_readded(ctx))
        if rplan['remove'] or rplan['restore']:
            _apply_resource_plan(ctx, rplan, username, label)
        if _has_column_changes(changes):
            # Se borran al final: antes, la restauración de los datos deja sus valores
            # en el histórico y la operación se puede deshacer
            _apply_column_changes(ctx, changes, 'after')
            log_columns(ctx.cursor, ctx.lct.history_table, ctx.schema, ctx.table)
    if _has_column_changes(changes):
        _refresh_layer_after_columns(ctx.layer, changes, getattr(ctx, 'readded', None))
    return dict(result, dry_run=False, columns=_column_result(changes), warnings=warnings, **resource_counts)


def first_activation(cursor, hist_table):
    """Primera activación del historial de una tabla: su primera anotación o cambio guardado."""
    if not hist_table or not _relation_exists(cursor, HISTORY_SCHEMA, hist_table):
        return None
    cursor.execute(sqlbuilder.SQL('SELECT min(changed_at) FROM {h}').format(
        h=sqlbuilder.Identifier(HISTORY_SCHEMA, hist_table)))
    first = cursor.fetchone()[0]
    if _relation_exists(cursor, HISTORY_SCHEMA, COLUMNS_LOG):
        cursor.execute(sqlbuilder.SQL('SELECT min(changed_at) FROM {log} WHERE hist_table = %s').format(
            log=sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG)), [hist_table])
        other = cursor.fetchone()[0]
        if other is not None and (first is None or other < first):
            first = other
    return first


def history_since(layer_trigger, cursor=None):
    """
    Fecha más antigua a la que se puede restaurar: la primera activación del historial
    (aunque después se desactivara y se volviera a activar; los huecos se avisan) o,
    con retención, el corte de la purga. Antes no hay cambios guardados: restaurar a
    una fecha anterior deja la capa como estaba en ese momento.
    """
    since = layer_trigger.installed_at
    try:
        if cursor is not None:
            first = first_activation(cursor, layer_trigger.history_table)
        else:
            with _Tx(layer_trigger.layer) as tx:
                first = first_activation(tx.con.cursor, layer_trigger.history_table)
        if first is not None and (since is None or first < since):
            since = first
    except Exception:
        logger.exception('Error reading the first activation of the layer history')
    if layer_trigger.retention_days:
        cutoff = timezone.now() - datetime.timedelta(days=layer_trigger.retention_days)
        if since is None or cutoff > since:
            since = cutoff
    return since


def restore_to_date(layer, date, pks=None, dry_run=False, username=None):
    """
    Deja la capa (o solo los registros ``pks``) como estaba en ``date``: los datos y,
    si es la capa entera, también las columnas (se borran las creadas después, se
    vuelven a crear las borradas y se deshacen los renombrados). Una fecha anterior
    al inicio del histórico se lleva a ese inicio. La restauración también queda en
    el histórico, así que se puede deshacer.
    Devuelve {'deleted', 'updated', 'inserted', 'dry_run', 'date', 'columns'}.
    """
    from gvsigol_services.models import Layer
    if not isinstance(layer, Layer):
        layer = Layer.objects.select_related('datastore').get(id=int(layer))
    date = _aware(date)
    lct = get_layer_history(layer)
    since = history_since(lct) if lct else None
    if since is not None and date < since:
        date = since
    label = 'Restauración a {}'.format(timezone.localtime(date).strftime('%d/%m/%Y %H:%M:%S'))
    if pks:
        label += ' ({} registros)'.format(len(pks))
    result = _run_restore(layer, 'date', date, pks, dry_run, username, label)
    result['date'] = date
    return result


def undo_operation(layer, txid, dry_run=False, username=None, force=False):
    """
    Deshace una operación (transacción) concreta, también los cambios de columnas
    que hiciera (p. ej. el campo que creó la calculadora). Si algún registro se
    cambió después, lanza RestoreConflict salvo con ``force``.
    """
    label = 'Deshacer operación {}'.format(txid)
    return _run_restore(layer, 'txid', txid, None, dry_run, username, label, check_conflicts=not force)


def backfill_columns_log(layer_trigger):
    """
    Reconstruye las anotaciones de estructura de una capa que ya tenía histórico antes
    de existir columns_log: el conjunto de columnas de cada operación sale de las
    claves de old_row (tipos de las columnas que siguen existiendo) y se termina con
    la estructura actual. No hace nada si la capa ya tiene anotaciones.
    """
    layer = layer_trigger.layer
    if not layer_trigger.history_table:
        return 0
    with _Tx(layer) as tx:
        cur = tx.con.cursor
        ensure_columns_log(cur)
        log = sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG)
        cur.execute(sqlbuilder.SQL('SELECT count(*) FROM {log} WHERE hist_table = %s').format(log=log),
                    [layer_trigger.history_table])
        if cur.fetchone()[0]:
            return 0
        now_cols = current_columns(cur, tx.schema, tx.table)
        by_name = {c[1]: c for c in now_cols}
        cur.execute(sqlbuilder.SQL("""
            SELECT DISTINCT ON (txid) txid, changed_at, old_row
            FROM {h} WHERE op <> 'I' AND old_row IS NOT NULL
            ORDER BY txid, id""").format(h=sqlbuilder.Identifier(HISTORY_SCHEMA, layer_trigger.history_table)))
        rows = sorted(cur.fetchall(), key=lambda r: r[1])
        last = None
        inserted = 0
        for txid, changed_at, old_row in rows:
            keys = sorted(old_row.keys(), key=lambda k: (by_name[k][0] if k in by_name else 10 ** 6, k))
            snap = [by_name[k] if k in by_name else [None, k, None] for k in keys]
            if snap != last:
                cur.execute(sqlbuilder.SQL(
                    'INSERT INTO {log} (hist_table, changed_at, txid, columns) VALUES (%s, %s, %s, %s)').format(log=log),
                    [layer_trigger.history_table, changed_at, txid, json.dumps(snap)])
                inserted += 1
                last = snap
        if now_cols != last:
            cur.execute(sqlbuilder.SQL('INSERT INTO {log} (hist_table, columns) VALUES (%s, %s)').format(log=log),
                        [layer_trigger.history_table, json.dumps(now_cols)])
            inserted += 1
        return inserted


# ---------------------------------------------------------------------------
# Retención y tamaño
# ---------------------------------------------------------------------------

def purge(layer_trigger, retention_days=None):
    """
    Borra del histórico de la capa los cambios más antiguos que la retención
    (días). Sin retención no borra nada. Devuelve el número de filas borradas.
    Después de purgar no se puede restaurar a fechas anteriores al corte.
    """
    days = retention_days if retention_days is not None else layer_trigger.retention_days
    if not days or not layer_trigger.history_table:
        return 0
    _check_layer(layer_trigger.layer)
    with _Tx(layer_trigger.layer) as tx:
        tx.con.cursor.execute(sqlbuilder.SQL(
            "DELETE FROM {h} WHERE changed_at < now() - make_interval(days => %s)").format(
                h=sqlbuilder.Identifier(HISTORY_SCHEMA, layer_trigger.history_table)), [int(days)])
        deleted = tx.con.cursor.rowcount
        # Anotaciones de estructura anteriores al corte, salvo la última (la estructura en el corte)
        ensure_columns_log(tx.con.cursor)
        tx.con.cursor.execute(sqlbuilder.SQL("""
            DELETE FROM {log} WHERE hist_table = %s AND id < (
                SELECT max(id) FROM {log}
                WHERE hist_table = %s AND changed_at < now() - make_interval(days => %s))""").format(
                    log=sqlbuilder.Identifier(HISTORY_SCHEMA, COLUMNS_LOG)),
            [layer_trigger.history_table, layer_trigger.history_table, int(days)])
        if _resource_log_exists(tx.con.cursor):
            rlog = sqlbuilder.Identifier(HISTORY_SCHEMA, RESOURCE_LOG)
            tx.con.cursor.execute(sqlbuilder.SQL(
                "DELETE FROM {t} WHERE hist_table = %s AND changed_at < now() - make_interval(days => %s) "
                "RETURNING resource->>'copy'").format(t=rlog), [layer_trigger.history_table, int(days)])
            copies = {r[0] for r in tx.con.cursor.fetchall() if r[0]}
            if copies:
                tx.con.cursor.execute(sqlbuilder.SQL(
                    "SELECT DISTINCT resource->>'copy' FROM {t} WHERE resource->>'copy' = ANY(%s)").format(t=rlog),
                    [list(copies)])
                still_used = {r[0] for r in tx.con.cursor.fetchall()}
                for rel in copies - still_used:
                    try:
                        path = _abs_media(rel)
                        if path and os.path.isfile(path) and RESOURCE_COPIES_DIR in path:
                            os.remove(path)
                    except Exception:
                        logger.exception('Layer history: cannot remove the resource copy %s', rel)
        if _relation_exists(tx.con.cursor, HISTORY_SCHEMA, HISTORY_GAPS):
            tx.con.cursor.execute(sqlbuilder.SQL(
                "DELETE FROM {t} WHERE hist_table = %s AND ended_at < now() - make_interval(days => %s)").format(
                    t=sqlbuilder.Identifier(HISTORY_SCHEMA, HISTORY_GAPS)),
                [layer_trigger.history_table, int(days)])
        if _dropped_fields_exists(tx.con.cursor):
            tx.con.cursor.execute(sqlbuilder.SQL(
                "DELETE FROM {t} WHERE hist_table = %s AND changed_at < now() - make_interval(days => %s)").format(
                    t=sqlbuilder.Identifier(HISTORY_SCHEMA, DROPPED_FIELDS)),
                [layer_trigger.history_table, int(days)])
        return deleted


def purge_all():
    """Aplica la retención de todas las capas con histórico. Devuelve {layer_id: filas}."""
    from gvsigol_services.models import ConnectionTrigger, LayerConnectionTrigger
    result = {}
    lcts = LayerConnectionTrigger.objects.filter(
        trigger__kind=ConnectionTrigger.KIND_HISTORY, retention_days__isnull=False,
        history_table__isnull=False).select_related('layer', 'layer__datastore', 'trigger')
    for lct in lcts:
        try:
            result[lct.layer_id] = purge(lct)
        except Exception:
            logger.exception('Error purging history of layer %s', lct.layer_id)
    return result


def history_stats(layer_trigger):
    """Filas, tamaño en disco (bytes) y cambio más antiguo de la tabla de histórico."""
    if not layer_trigger.history_table:
        return None
    _check_layer(layer_trigger.layer)
    with _Tx(layer_trigger.layer) as tx:
        ident = sqlbuilder.Identifier(HISTORY_SCHEMA, layer_trigger.history_table)
        tx.con.cursor.execute(sqlbuilder.SQL(
            'SELECT count(*), min(changed_at), pg_total_relation_size(%s::regclass) FROM {h}').format(h=ident),
            [ident.as_string(tx.con.conn)])
        rows, oldest, size = tx.con.cursor.fetchone()
        return {'rows': rows, 'oldest': oldest, 'size': size}


# ---------------------------------------------------------------------------
# Activación desde las propiedades de la capa
# ---------------------------------------------------------------------------

def history_trigger_for_layer(layer, create=True):
    """
    Disparador de histórico de la conexión de la capa. En la conexión del sistema se
    crea si no existe; en las externas tiene que haberse copiado antes.
    """
    from gvsigol_services.models import ConnectionTrigger
    ds = layer.datastore
    if ds is None or ds.connection is None or ds.connection.type != 'PostGIS':
        return None
    if create:
        return ConnectionTrigger.ensure_history_trigger(ds.connection)
    return ConnectionTrigger.objects.filter(
        connection=ds.connection, kind=ConnectionTrigger.KIND_HISTORY).order_by('id').first()


def is_history_configured(layer):
    """La capa tiene asignado un disparador de histórico (activo o no)."""
    from gvsigol_services.models import ConnectionTrigger, LayerConnectionTrigger
    return LayerConnectionTrigger.objects.filter(
        layer=layer, trigger__kind=ConnectionTrigger.KIND_HISTORY).exists()


def set_layer_history(layer, enabled, username=''):
    """
    Activa o desactiva el histórico de una capa (casilla de las propiedades de la capa).
    Activar = asignar el disparador de histórico de su conexión e instalarlo (lo mismo que
    hacerlo desde la configuración de la capa). Desactivar = quitar la asignación y los
    triggers; la tabla de histórico se conserva. Devuelve (ok, mensaje).
    """
    from gvsigol_services.models import ConnectionTrigger, LayerConnectionTrigger
    current = LayerConnectionTrigger.objects.filter(
        layer=layer, trigger__kind=ConnectionTrigger.KIND_HISTORY).select_related('trigger').first()
    if not enabled:
        if current is None:
            return True, ''
        ok, msg = current.uninstall() if current.is_installed else (True, '')
        if not ok:
            return False, msg
        current.delete()
        return True, _('Change history disabled successfully')

    if current is not None:
        if not current.is_installed:
            current.is_enabled = True
            current.save(update_fields=['is_enabled'])
            return current.install()
        if not current.is_enabled:
            ok, msg = current.enable()
            if ok:
                current.is_enabled = True
                current.save(update_fields=['is_enabled'])
            return ok, msg
        return True, ''

    trigger = history_trigger_for_layer(layer)
    if trigger is None:
        return False, _('This connection has no change history trigger. Copy it from the system '
                        'connection in the connection configuration.')
    lct = LayerConnectionTrigger.objects.create(
        layer=layer, trigger=trigger, created_by=username or '', is_enabled=True)
    ok, msg = lct.install()
    if not ok:
        lct.delete()
    return ok, msg
