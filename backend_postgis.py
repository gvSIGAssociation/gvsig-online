# -*- coding: utf-8 -*-

'''
    gvSIG Online.
    Copyright (C) 2010-2017 SCOLAB.

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU Affero General Public License as
    published by the Free Software Foundation, either version 3 of the
    License, or (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU Affero General Public License for more details.

    You should have received a copy of the GNU Affero General Public License
    along with this program.  If not, see <http://www.gnu.org/licenses/>.
'''

'''
@author: Cesar Martinez <cmartinez@scolab.es>
'''

"""
Postgis_introspect: a standalone library to do Postgresql/Postgis
introspection using Pythonic style.

This library easily gets the table names, the column names of a
specific table, the available geometry columns, etc.
"""

import psycopg2
from psycopg2 import sql as sqlbuilder
from psycopg2.extensions import quote_ident
import re
import random, string
import logging

logger = logging.getLogger(__name__)

# Subtypes accepted by GeoServer bindings in backend_geoserver.getGeoserverBindings
_GEOMETRY_SUBTYPES_GEOSERVER = frozenset({
    'POINT', 'MULTIPOINT', 'LINESTRING', 'MULTILINESTRING', 'POLYGON', 'MULTIPOLYGON',
})


def _normalize_geometry_subtype_for_geoserver(label):
    """
    Map PostGIS ST_GeometryType / typmod / geometry_columns labels to a plain
    OGC name that matches GeoServer/JTS bindings (MULTIPOLYGON, MULTILINESTRING, ...).

    Accepts dimension variants such as MULTILINESTRINGM, ST_MultiPolygonZ,
    or "MultiLineString M" / "MultiLineString ZM".
    """
    if not label:
        return None
    s = str(label).strip().upper()
    if s.startswith('ST_'):
        s = s[3:]
    # geometry_columns / typmod: MULTILINESTRINGM; WKT-style: "MULTILINESTRING M"
    s = re.sub(r'\s+', '', s)
    for suffix in ('ZM', 'Z', 'M'):
        if len(s) > len(suffix) and s.endswith(suffix):
            base = s[: -len(suffix)]
            if base in _GEOMETRY_SUBTYPES_GEOSERVER:
                return force_multi_geometry_subtype(base)
    if s in _GEOMETRY_SUBTYPES_GEOSERVER:
        return force_multi_geometry_subtype(s)
    return None


def force_multi_geometry_subtype(label):
    """
    gvSIG Online layers must never use unconstrained GEOMETRY nor single-part
    Point/LineString/Polygon typmods — always the Multi* equivalent.
    """
    if not label:
        return None
    s = str(label).strip().upper()
    if s.startswith('ST_'):
        s = s[3:]
    s = re.sub(r'\s+', '', s)
    for suffix in ('ZM', 'Z', 'M'):
        if len(s) > len(suffix) and s.endswith(suffix):
            s = s[: -len(suffix)]
            break
    mapping = {
        'POINT': 'MULTIPOINT',
        'MULTIPOINT': 'MULTIPOINT',
        'LINESTRING': 'MULTILINESTRING',
        'MULTILINESTRING': 'MULTILINESTRING',
        'POLYGON': 'MULTIPOLYGON',
        'MULTIPOLYGON': 'MULTIPOLYGON',
    }
    return mapping.get(s)


def _geometry_typmod_subtype_is_generic(raw_subtype):
    """True for unconstrained / SRID-only typmod: geometry, geometry(Geometry,srid), etc."""
    if raw_subtype is None:
        return True
    s = str(raw_subtype).strip().upper()
    return s in ('GEOMETRY', 'GEOM')


def _geometry_format_type_needs_concrete_subtype(format_type_str):
    """
    True if pg_attribute format_type is not already a single GeoServer-friendly subtype
    (e.g. geometry(Geometry,32619) from OGR still needs narrowing; geometry(MULTIPOLYGON,32619) does not).
    """
    if not format_type_str:
        return True
    ft = format_type_str.strip()
    if re.match(r'^geometry\s*$', ft, flags=re.IGNORECASE):
        return True
    m = re.search(r'geometry\s*\(\s*([^,)\s]+)', ft, flags=re.IGNORECASE)
    if not m:
        return True
    raw = m.group(1)
    if _geometry_typmod_subtype_is_generic(raw):
        return True
    return _normalize_geometry_subtype_for_geoserver(raw) is None

plainIdentifierPattern = re.compile("^[a-zA-Z][a-zA-Z0-9_]*$")
plainSchemaIdentifierPattern = re.compile("^[a-zA-Z][a-zA-Z0-9_]*(.[a-zA-Z][a-zA-Z0-9_]*)?$")

class SqlJoinFields():
    def __init__(self, join_field1, join_field2):
        self.join_field1 = join_field1
        self.join_field2 = join_field2


class SqlFrom():
    """ Used to define View FROM table and joins """
    INNER_JOIN = 'INNER'
    LEFT_OUTER = 'LEFT OUTER'
    RIGHT_OUTER = 'RIGHT OUTER'
    VALID_JOIN_TYPES = (INNER_JOIN, LEFT_OUTER, RIGHT_OUTER)
    def __init__(self, schema, table, table_alias, join_fields=None, join_type=INNER_JOIN):
        self.schema = schema
        self.table = table
        self.table_alias = table_alias
        self.join_fields = join_fields
        self.join_type = join_type
    def to_json(self):
        r = {
            "schema": self.schema,
            "name": self.table,
            "alias": self.table_alias
        }
        if self.join_fields and len(self.join_fields)>0:
            r["join_type"] = self.join_type
            r["join_field1"] = self.join_fields[0].join_field1.to_json()
            r["join_field2"] = self.join_fields[0].join_field2.to_json()
        return r

class SqlField():
    """ Used to define View fields and alias """
    def __init__(self, table_alias, field, alias=None, expression=None):
        self.table_alias = table_alias
        self.field = field
        self.alias = alias
        self.expression = expression

    def to_json(self):
        r = {
            "table_alias": self.table_alias,
            "name": self.field
        }
        if self.alias:
            r["alias"] = self.alias
        if self.expression is not None:
            r["generated"] = True
        return r


SQLVIEW_GENERATED_PK_ALIAS = 'gvol_pk'


class SqlViewFieldError(Exception):
    """Structured error while preparing SqlView SELECT fields."""
    def __init__(self, code, **params):
        self.code = code
        self.params = params
        super().__init__(code)


def uniquify_sql_alias(base, used):
    alias = base or 'field'
    if alias not in used:
        used.add(alias)
        return alias
    n = 1
    while True:
        candidate = '%s_%d' % (alias, n)
        if candidate not in used:
            used.add(candidate)
            return candidate
        n += 1


def _sqlview_qualified_column(table_alias, field_name):
    return sqlbuilder.SQL('{alias}.{field}').format(
        alias=sqlbuilder.Identifier(table_alias),
        field=sqlbuilder.Identifier(field_name),
    )


def build_generated_pk_expression(components):
    """
    Stable unique integer key for each view row.

    Uses ROW_NUMBER() ordered by the source PK columns so each join result
    gets a distinct bigint even when source PKs repeat after a 1-N join.
    """
    order_parts = []
    for table_alias, field_name in components:
        order_parts.append(_sqlview_qualified_column(table_alias, field_name))
    if not order_parts:
        return None
    return sqlbuilder.SQL('ROW_NUMBER() OVER (ORDER BY {order})').format(
        order=sqlbuilder.SQL(', ').join(order_parts),
    )


def prepare_sqlview_select_fields(field_objs, main_table, pks, geometry_keys,
                                  geometry_choice=None, pk_choice=None, table_pks=None):
    """
    Prepare SELECT fields for a SqlView:
    - at most one geometry column
    - PK is either a chosen field, the main-table PK (default), or a generated unique key
    """
    pks = list(pks or [])
    geometry_keys = set(tuple(k) for k in (geometry_keys or []))
    field_objs = list(field_objs or [])
    table_pks = table_pks or {}
    pk_choice = pk_choice or {}

    def _key(field_obj):
        return (field_obj.table_alias, field_obj.field)

    selected_geoms = [f for f in field_objs if _key(f) in geometry_keys]
    chosen = None
    if geometry_choice and geometry_choice.get('table_alias') and geometry_choice.get('name'):
        chosen_key = (
            geometry_choice.get('table_alias'),
            geometry_choice.get('name'),
        )
        if chosen_key not in geometry_keys:
            raise SqlViewFieldError('unknown_geometry', field=chosen_key[1])
        chosen = next((f for f in field_objs if _key(f) == chosen_key), None)
        if chosen is None:
            chosen = SqlField(
                chosen_key[0],
                chosen_key[1],
                geometry_choice.get('alias') or chosen_key[1],
            )
            field_objs.append(chosen)
    elif len(selected_geoms) == 1:
        chosen = selected_geoms[0]
    elif len(selected_geoms) > 1:
        raise SqlViewFieldError('multiple_geometry')

    if chosen is not None:
        keep_geom = _key(chosen)
        field_objs = [
            f for f in field_objs
            if _key(f) not in geometry_keys or _key(f) == keep_geom
        ]

    mode = (pk_choice.get('mode') or '').strip().lower()
    generated_field = None
    required_pk_keys = []

    if mode == 'generated':
        components = []
        for alias, pk_names in (table_pks or {}).items():
            for pk_name in (pk_names or []):
                components.append((alias, pk_name))
        if not components:
            for pk in pks:
                components.append((main_table, pk))
        if not components:
            raise SqlViewFieldError('missing_pk', field='')
        expr = build_generated_pk_expression(components)
        generated_field = SqlField('', SQLVIEW_GENERATED_PK_ALIAS, SQLVIEW_GENERATED_PK_ALIAS, expression=expr)
        generated_field._pk_components = [
            {'table_alias': a, 'name': n} for a, n in components
        ]
    elif mode == 'field' and pk_choice.get('table_alias') and pk_choice.get('name'):
        required_pk_keys = [(pk_choice.get('table_alias'), pk_choice.get('name'))]
    else:
        required_pk_keys = [(main_table, pk) for pk in pks]

    for table_alias, pk_name in required_pk_keys:
        match = next((f for f in field_objs if f.table_alias == table_alias and f.field == pk_name), None)
        if match is None:
            field_objs.append(SqlField(table_alias, pk_name, pk_name))

    used = set()
    alias_map = {}
    if generated_field is not None:
        generated_field.alias = uniquify_sql_alias(generated_field.alias or SQLVIEW_GENERATED_PK_ALIAS, used)

    for table_alias, pk_name in required_pk_keys:
        match = next((f for f in field_objs if f.table_alias == table_alias and f.field == pk_name), None)
        if match is None:
            raise SqlViewFieldError('missing_pk', field=pk_name)
        alias_map[(table_alias, pk_name)] = uniquify_sql_alias(match.alias or pk_name, used)

    result = []
    if generated_field is not None:
        result.append(generated_field)

    for field_obj in field_objs:
        key = _key(field_obj)
        if key in alias_map:
            alias = alias_map[key]
        else:
            alias = uniquify_sql_alias(field_obj.alias or field_obj.field, used)
            alias_map[key] = alias
        result.append(SqlField(field_obj.table_alias, field_obj.field, alias, expression=field_obj.expression))

    if generated_field is not None:
        pk_aliases = [generated_field.alias]
        pk_json = {
            'mode': 'generated',
            'alias': generated_field.alias,
            'components': generated_field._pk_components,
        }
    else:
        pk_aliases = [alias_map[k] for k in required_pk_keys]
        pk_json = {
            'mode': 'field',
            'table_alias': required_pk_keys[0][0] if required_pk_keys else main_table,
            'name': required_pk_keys[0][1] if required_pk_keys else None,
            'alias': pk_aliases[0] if pk_aliases else None,
        }
        if not required_pk_keys:
            raise SqlViewFieldError('missing_pk', field='')

    geom_json = None
    if chosen is not None:
        alias = alias_map[_key(chosen)]
        geom_json = {
            'table_alias': chosen.table_alias,
            'name': chosen.field,
            'alias': alias,
        }
    return result, pk_aliases, geom_json, pk_json


# Operators accepted in structured SqlView WHERE definitions
SQLVIEW_WHERE_OPS = frozenset({
    '=', '<>', '<', '>', '<=', '>=', 'LIKE', 'ILIKE',
    'IS NULL', 'IS NOT NULL', 'IN', 'CONTAINS', 'NOT CONTAINS',
})
SQLVIEW_WHERE_NULL_OPS = frozenset({'IS NULL', 'IS NOT NULL'})
SQLVIEW_WHERE_JOINERS = frozenset({'AND', 'OR'})


def _sqlview_where_condition(condition):
    """
    Compile one structured WHERE condition to psycopg2.sql composable.
    Expected keys: table_alias, name, op; optional value.
    """
    table_alias = (condition.get('table_alias') or '').strip()
    field_name = (condition.get('name') or '').strip()
    operator = str(condition.get('op') or '').strip().upper()
    value = condition.get('value')

    if not table_alias or not field_name or operator not in SQLVIEW_WHERE_OPS:
        return None

    column = _sqlview_qualified_column(table_alias, field_name)

    if operator in SQLVIEW_WHERE_NULL_OPS:
        return sqlbuilder.SQL('({col} {op})').format(
            col=column, op=sqlbuilder.SQL(operator))

    if operator == 'IN':
        values = value if isinstance(value, (list, tuple)) else \
            [v.strip() for v in str(value or '').split(',') if v.strip()]
        if not values:
            return None
        cleaned = []
        for raw in values:
            text = str(raw).strip()
            if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
                text = text[1:-1]
            cleaned.append(text)
        return sqlbuilder.SQL('({col} IN ({vals}))').format(
            col=column,
            vals=sqlbuilder.SQL(', ').join(
                [sqlbuilder.Literal(v) for v in cleaned]),
        )

    if operator in ('CONTAINS', 'NOT CONTAINS'):
        values = value if isinstance(value, (list, tuple)) else [value]
        like = sqlbuilder.SQL('NOT ILIKE') if operator == 'NOT CONTAINS' else sqlbuilder.SQL('ILIKE')
        joiner = sqlbuilder.SQL(' AND ') if operator == 'NOT CONTAINS' else sqlbuilder.SQL(' OR ')
        parts = [
            sqlbuilder.SQL('{col} {like} {val}').format(
                col=column, like=like,
                val=sqlbuilder.Literal('%{0}%'.format('' if v is None else v)),
            )
            for v in values
        ]
        return sqlbuilder.SQL('({0})').format(joiner.join(parts))

    if operator in ('=', '<>', '<', '>', '<=', '>=', 'LIKE', 'ILIKE'):
        return sqlbuilder.SQL('({col} {op} {val})').format(
            col=column,
            op=sqlbuilder.SQL(operator),
            val=sqlbuilder.Literal('' if value is None else str(value)),
        )
    return None


def _sqlview_is_where_group(item):
    if not isinstance(item, dict):
        return False
    if item.get('type') == 'group':
        return True
    return 'conditions' in item and not item.get('table_alias') and not item.get('name')


def build_sqlview_where(where_def):
    """
    Build a WHERE clause from a structured definition.

    Leaves: {"table_alias", "name", "op", "value"?}
    Groups:  {"type": "group", "operator": "AND"|"OR", "conditions": [...]}
    Root:    {"operator": "AND"|"OR", "conditions": [leaf|group, ...]}
    """
    if not where_def or not isinstance(where_def, dict):
        return None
    conditions = where_def.get('conditions') or []
    if not conditions:
        return None
    joiner_key = str(where_def.get('operator') or 'AND').strip().upper()
    if joiner_key not in SQLVIEW_WHERE_JOINERS:
        joiner_key = 'AND'
    joiner = sqlbuilder.SQL(' OR ') if joiner_key == 'OR' else sqlbuilder.SQL(' AND ')

    parts = []
    for item in conditions:
        if not isinstance(item, dict):
            continue
        if _sqlview_is_where_group(item):
            compiled = build_sqlview_where(item)
        else:
            compiled = _sqlview_where_condition(item)
        if compiled is not None:
            parts.append(compiled)
    if not parts:
        return None
    return sqlbuilder.SQL('({0})').format(joiner.join(parts))


class TableInfo():
    def __init__(self, column_names, column_info, pks) -> None:
        self._info_dict = column_info
        self._columns = column_names
        self._pks = pks

    def get_columns(self):
        """Gets the list of column names"""
        return self._columns

    def get_column_info(self, column_name):
        """
        Gets a dictionary describing the column using the
        following entries: 'order', 'name', 'type', 'length',
        'precision', 'scale'. 'nullable', 'is_pk', 'is_serial'
        """
        return self._info_dict.get(column_name)

    def get_pks(self):
        """Gets the list of the primary key column names"""
        return self._pks

    def get_pk(self):
        """
        Gets the primary key, assuming it is not a composite key.
        If the table primary key is composite, then returns the
        first found primary key. Returns None if there is not
        primary key
        """
        try:
            return self._pks[0]
        except:
            return None
        

    

class Introspect:
    def __init__(self, database, host='localhost', port='5432', user='postgres', password='postgres', timeout=5):
        self.conn = None
        self.database = database
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.__enter__(timeout=timeout)

    def __enter__(self, timeout=5):
        if not self.conn:
            self.conn = psycopg2.connect(database=self.database, user=self.user, password=self.password, host=self.host, port=self.port, connect_timeout=timeout)
            delattr(self, 'user')
            delattr(self, 'password')
            self.conn.set_isolation_level(psycopg2.extensions.ISOLATION_LEVEL_AUTOCOMMIT)
            self.cursor = self.conn.cursor()
            # Las vistas filtradas por usuario leen gvsigol.user (ver gvsigol_core.db_session_user)
            from gvsigol_core.db_session_user import apply_session_user
            apply_session_user(self.cursor)
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.conn:
            self.conn.close()
        return exc_type is None
    
    def get_schemas(self):
        """Obtiene la lista de esquemas disponibles en la base de datos."""
        self.cursor.execute("""
        SELECT schema_name FROM information_schema.schemata
        WHERE schema_name NOT LIKE 'pg_%' 
        AND schema_name != 'information_schema'
        ORDER BY schema_name
        """)
        return [r[0] for r in self.cursor.fetchall()]
    
    def schema_exists(self, schema_name):
        """Verifica si un esquema existe en la base de datos."""
        self.cursor.execute("""
        SELECT 1 FROM information_schema.schemata
        WHERE schema_name = %s
        """, [schema_name])
        return self.cursor.rowcount > 0
    
    def create_schema(self, schema_name):
        """Crea un nuevo esquema en la base de datos si no existe."""
        # Validar nombre del esquema (solo caracteres válidos)
        import re
        if not re.match(r'^[a-zA-Z_][a-zA-Z0-9_]*$', schema_name):
            raise ValueError(f"Invalid schema name: {schema_name}")
        
        if not self.schema_exists(schema_name):
            # Usar sql.Identifier para evitar inyección SQL
            from psycopg2 import sql
            self.cursor.execute(
                sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema_name))
            )
            return True
        return False
    
    def get_tables(self, schema='public'):
        self.cursor.execute("""
        SELECT table_name FROM information_schema.tables
        WHERE table_schema = %s 
        """, [schema])    
        return [r[0] for r in self.cursor.fetchall()]

    def table_exists(self, table_name, schema='public'):
        self.cursor.execute("""
        SELECT 1 FROM information_schema.tables
        WHERE table_name = %s and table_schema = %s 
        """, [table_name, schema])
        return (self.cursor.rowcount == 1)

    def object_exists(self, schema, object_name):
        """
        Returns True if an object (table, view, index, etc) with the
        provided name exists in the schema. Returns False otherwise.
        """
        self.cursor.execute("""
        SELECT FROM pg_catalog.pg_class c
        JOIN   pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE  n.nspname = %s
        AND    c.relname = %s
        """, [schema, object_name])
        return (self.cursor.rowcount == 1)
    
    def get_geometry_tables(self, schema='public'):
        self.cursor.execute("""
        SELECT f_table_name FROM  public.geometry_columns
        WHERE f_table_schema = %s GROUP BY f_table_name;
        """, [schema])
        return [r[0] for r in self.cursor.fetchall()]

    def get_geography_tables(self, schema='public'):
        self.cursor.execute("""
        SELECT f_table_name FROM  public.geography_columns
        WHERE f_table_schema = %s GROUP BY f_table_name;
        """, [schema])
        return [r[0] for r in self.cursor.fetchall()]
    
    def get_geometry_columns(self, table, schema='public'):
        self.cursor.execute("""
        SELECT f_geometry_column
        FROM public.geometry_columns
        WHERE LOWER(f_table_schema) = LOWER(%s) AND LOWER(f_table_name) = LOWER(%s)
        """, [schema, table])
        return [r[0] for r in self.cursor.fetchall()]
    
    def get_geometry_columns_info(self, table=None, schema='public'):
        """
        Returns a tuple formed of:
         (f_table_schema, table_name, geom_column, coord_dimension, srid, type, key_column, fields)
        """
        if table:
            self.cursor.execute("""
            SELECT f_table_schema, f_table_name, f_geometry_column, coord_dimension, srid, type,
            array (SELECT a.attname AS data_type
                        FROM pg_index i
                        JOIN pg_attribute a ON a.attrelid = i.indrelid
                        AND a.attnum = ANY(i.indkey)
                        WHERE
                        i.indrelid = ('"'||replace(f_table_schema, '"', '""')||'"."'||replace(f_table_name, '"', '""')||'"')::regclass
                        AND i.indisprimary) key_column,
            array(SELECT column_name::text
                        FROM information_schema.columns
                        WHERE table_schema = f_table_schema 
                        AND table_name = f_table_name) fields
            FROM public.geometry_columns
            WHERE f_table_schema = %s AND f_table_name = %s
            """, [schema, table])
        else:
            self.cursor.execute("""
            SELECT f_table_schema, f_table_name, f_geometry_column, coord_dimension, srid, type,
            array (SELECT a.attname AS data_type
                        FROM pg_index i
                        JOIN pg_attribute a ON a.attrelid = i.indrelid
                        AND a.attnum = ANY(i.indkey)
                        WHERE
                        i.indrelid = ('"'||replace(f_table_schema, '"', '""')||'"."'||replace(f_table_name, '"', '""')||'"')::regclass
                        AND i.indisprimary) key_column,
            array(SELECT column_name::text
                        FROM information_schema.columns
                        WHERE table_schema = f_table_schema 
                        AND table_name = f_table_name) fields
            FROM public.geometry_columns
            WHERE f_table_schema = %s
            """, [schema])
        
        return [(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7]) for r in self.cursor.fetchall()]

    def resolve_concrete_geometry_type(self, schema, table, column):
        """
        When geometry_columns reports generic type GEOMETRY (typical after ogr2ogr GPKG load),
        return a concrete subtype string (POINT, MULTIPOLYGON, ...) compatible with GeoServer
        bindings, or None if it cannot be determined safely.
        """
        try:
            self.cursor.execute(
                """
                SELECT format_type(a.atttypid, a.atttypmod)
                FROM pg_attribute a
                JOIN pg_class c ON c.oid = a.attrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relname = %s AND a.attname = %s
                  AND a.attnum > 0 AND NOT a.attisdropped
                """,
                [schema, table, column],
            )
            row = self.cursor.fetchone()
            if row and row[0]:
                ft = row[0].strip()
                m = re.search(
                    r'geometry\s*\(\s*([^,)\s]+)',
                    ft,
                    flags=re.IGNORECASE,
                )
                if m:
                    raw = m.group(1)
                    if not _geometry_typmod_subtype_is_generic(raw):
                        sub = _normalize_geometry_subtype_for_geoserver(raw)
                        if sub:
                            return sub
            q = sqlbuilder.SQL(
                'SELECT ST_GeometryType({g}) FROM {sch}.{tbl} WHERE {g} IS NOT NULL LIMIT 1'
            ).format(
                g=sqlbuilder.Identifier(column),
                sch=sqlbuilder.Identifier(schema),
                tbl=sqlbuilder.Identifier(table),
            )
            self.cursor.execute(q)
            row = self.cursor.fetchone()
            if not row or not row[0]:
                return None
            return _normalize_geometry_subtype_for_geoserver(row[0])
        except Exception as ex:
            logger.warning(
                'resolve_concrete_geometry_type failed for %s.%s.%s: %s',
                schema, table, column, ex,
                exc_info=True,
            )
            return None

    def promote_untyped_geometry_columns(self, schema, table):
        """
        ALTER unrestricted geometry columns to geometry(Subtype, srid) when data is
        homogeneous enough to match a GeoServer-supported subtype.
        """
        for row in self.get_geometry_columns_info(table=table, schema=schema):
            geom_col = row[2]
            srid = row[4]
            gtype = row[5]
            self.cursor.execute(
                """
                SELECT format_type(a.atttypid, a.atttypmod)
                FROM pg_attribute a
                JOIN pg_class c ON c.oid = a.attrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relname = %s AND a.attname = %s
                  AND a.attnum > 0 AND NOT a.attisdropped
                """,
                [schema, table, geom_col],
            )
            ft_row = self.cursor.fetchone()
            format_type = (ft_row[0] or '').strip() if ft_row and ft_row[0] else ''
            generic_by_catalog = (
                not gtype
                or not str(gtype).strip()
                or str(gtype).upper() == 'GEOMETRY'
            )
            generic_by_typmod = _geometry_format_type_needs_concrete_subtype(format_type)
            if not (generic_by_catalog or generic_by_typmod):
                continue
            concrete = self.resolve_concrete_geometry_type(schema, table, geom_col)
            concrete = force_multi_geometry_subtype(concrete)
            if not concrete or concrete not in _GEOMETRY_SUBTYPES_GEOSERVER:
                continue
            try:
                srid_val = int(srid) if srid is not None else 0
            except (TypeError, ValueError):
                srid_val = 0
            m = re.search(r'geometry\s*\(\s*[^,)\s]+\s*,\s*(-?\d+)', format_type, flags=re.IGNORECASE)
            if m:
                try:
                    srid_val = int(m.group(1))
                except ValueError:
                    pass
            sub_sql = sqlbuilder.SQL(concrete)
            # ST_Multi: Polygon→MultiPolygon cast via typmod alone often fails in PostGIS.
            stmt = sqlbuilder.SQL(
                'ALTER TABLE {sch}.{tbl} ALTER COLUMN {geom} TYPE geometry({sub}, {srid}) '
                'USING ST_Multi({geom})::geometry({sub}, {srid})'
            ).format(
                sch=sqlbuilder.Identifier(schema),
                tbl=sqlbuilder.Identifier(table),
                geom=sqlbuilder.Identifier(geom_col),
                sub=sub_sql,
                srid=sqlbuilder.Literal(srid_val),
            )
            try:
                self.cursor.execute(stmt)
            except Exception as ex:
                logger.warning(
                    'promote_untyped_geometry_columns: ALTER failed for %s.%s.%s: %s',
                    schema, table, geom_col, ex,
                    exc_info=True,
                )

    def promote_untyped_geometry_columns_hint(self, schema, table, geom_subtype):
        """
        Like promote_untyped_geometry_columns but uses a caller-supplied *geom_subtype*
        (e.g. 'POINT', 'MULTIPOLYGON') instead of inspecting the data.
        Useful for empty tables where the subtype cannot be determined from rows.
        Only alters columns that are still generic (type == GEOMETRY or no typmod subtype).
        """
        for row in self.get_geometry_columns_info(table=table, schema=schema):
            geom_col = row[2]
            srid = row[4]
            gtype = (row[5] or '').strip().upper()
            if gtype and gtype != 'GEOMETRY':
                continue
            self.cursor.execute(
                """
                SELECT format_type(a.atttypid, a.atttypmod)
                FROM pg_attribute a
                JOIN pg_class c ON c.oid = a.attrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relname = %s AND a.attname = %s
                  AND a.attnum > 0 AND NOT a.attisdropped
                """,
                [schema, table, geom_col],
            )
            ft_row = self.cursor.fetchone()
            format_type = (ft_row[0] or '').strip() if ft_row and ft_row[0] else ''
            if not _geometry_format_type_needs_concrete_subtype(format_type):
                continue
            geom_subtype = force_multi_geometry_subtype(geom_subtype)
            if not geom_subtype or geom_subtype not in _GEOMETRY_SUBTYPES_GEOSERVER:
                continue
            m = re.search(r'geometry\s*\(\s*[^,)\s]+\s*,\s*(-?\d+)', format_type, flags=re.IGNORECASE)
            try:
                srid_val = int(m.group(1)) if m else (int(srid) if srid is not None else 0)
            except (TypeError, ValueError):
                srid_val = 0
            sub_sql = sqlbuilder.SQL(geom_subtype)
            stmt = sqlbuilder.SQL(
                'ALTER TABLE {sch}.{tbl} ALTER COLUMN {geom} TYPE geometry({sub}, {srid}) '
                'USING ST_Multi({geom})::geometry({sub}, {srid})'
            ).format(
                sch=sqlbuilder.Identifier(schema),
                tbl=sqlbuilder.Identifier(table),
                geom=sqlbuilder.Identifier(geom_col),
                sub=sub_sql,
                srid=sqlbuilder.Literal(srid_val),
            )
            try:
                self.cursor.execute(stmt)
                logger.debug(
                    'promote_untyped_geometry_columns_hint: set %s.%s.%s → geometry(%s,%s)',
                    schema, table, geom_col, geom_subtype, srid_val,
                )
            except Exception as ex:
                logger.warning(
                    'promote_untyped_geometry_columns_hint: ALTER failed for %s.%s.%s: %s',
                    schema, table, geom_col, ex,
                    exc_info=True,
                )

    def get_geometry_column_info(self, table=None, column=None, schema='public'):
        """
        Gives information about a geometry column. Use exact name.
        Returns a tuple formed of:
         (f_table_schema, table_name, geom_column, coord_dimension, srid, type, key_column, fields)
        """
        if table:
            self.cursor.execute("""
            SELECT f_table_schema, f_table_name, f_geometry_column, coord_dimension, srid, type,
            array (SELECT a.attname AS data_type
                        FROM pg_index i
                        JOIN pg_attribute a ON a.attrelid = i.indrelid
                        AND a.attnum = ANY(i.indkey)
                        WHERE
                        i.indrelid = ('"'||replace(f_table_schema, '"', '""')||'"."'||replace(f_table_name, '"', '""')||'"')::regclass
                        AND i.indisprimary) key_column,
            array(SELECT column_name::text
                        FROM information_schema.columns
                        WHERE table_schema = f_table_schema 
                        AND table_name = f_table_name) fields
            FROM public.geometry_columns
            WHERE f_table_schema = %s AND f_table_name = %s and f_geometry_column = %s
            """, [schema, table, column])
        
        return [(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7]) for r in self.cursor.fetchall()]

    
    def get_geography_columns(self, table, schema='public'):
        self.cursor.execute("""
        SELECT  f_geography_column, coord_dimension, srid, type
        FROM  public.geography_columns
        WHERE f_table_schema = %s AND f_table_name = %s
        """, [schema, table])        
        return [(r[0]) for r in self.cursor.fetchall()]

    def get_geography_columns_info(self, table=None, schema='public'):
        """
        Returns a tuple formed of:
         (f_table_schema, table_name, geom_column, coord_dimension, srid, type, key_column, fields)
        """
        if table:
            self.cursor.execute("""
            SELECT f_table_schema, f_table_name, f_geography_column, coord_dimension, srid, type,
            array (SELECT a.attname AS data_type
                        FROM pg_index i
                        JOIN pg_attribute a ON a.attrelid = i.indrelid
                        AND a.attnum = ANY(i.indkey)
                        WHERE
                        i.indrelid = ('"'||replace(f_table_schema, '"', '""')||'"."'||replace(f_table_name, '"', '""')||'"')::regclass
                        AND i.indisprimary) key_column,
            array(SELECT column_name::text
                        FROM information_schema.columns
                        WHERE table_schema = f_table_schema 
                        AND table_name = f_table_name) fields
            FROM public.geography_columns
            WHERE f_table_schema = %s AND f_table_name = %s
            """, [schema, table])
        else:
            self.cursor.execute("""
            SELECT f_table_schema, f_table_name, f_geography_column, coord_dimension, srid, type,
            array (SELECT a.attname AS data_type
                        FROM pg_index i
                        JOIN pg_attribute a ON a.attrelid = i.indrelid
                        AND a.attnum = ANY(i.indkey)
                        WHERE
                        i.indrelid = ('"'||replace(f_table_schema, '"', '""')||'"."'||replace(f_table_name, '"', '""')||'"')::regclass
                        AND i.indisprimary) key_column,
            array(SELECT column_name::text
                        FROM information_schema.columns
                        WHERE table_schema = f_table_schema 
                        AND table_name = f_table_name) fields
            FROM public.geography_columns
            WHERE f_table_schema = %s
            """, [schema])
        
        return [(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7]) for r in self.cursor.fetchall()]

    def is_view(self, schema, table):
        query = "SELECT COUNT(*) FROM information_schema.views WHERE table_schema = %s AND table_name = %s"
        self.cursor.execute(query, [schema, table])
        r = self.cursor.fetchone()
        return r[0] > 0
    
    def is_materialized_view(self, schema, table):
        query = "SELECT COUNT(*) FROM pg_matviews WHERE schemaname = %s AND matviewname = %s"
        self.cursor.execute(query, [schema, table])
        r = self.cursor.fetchone()
        return r[0] > 0
  
    def create_view(self, schema, view_name, from_tables, fields, where=None):
        """
        Creates a SQL view that joins N tables using a joining field from
        each consecutive pair. Only the provided fields will be included.
        Optional structured ``where`` dict adds a WHERE clause
        (see build_sqlview_where).
        """
        try:
            view_from_tables = []
            prev_table = None
            table_aliases = {}
            for idx, table in enumerate(from_tables):
                table_alias = table.table_alias
                if table_alias in table_aliases:
                    return False
                table_aliases[table_alias] = (table.schema, table.table)
                if prev_table is None:
                    f = sqlbuilder.SQL("""FROM {table_schema}.{table} {table_alias}""").format(
                        table_schema=sqlbuilder.Identifier(table.schema),
                        table=sqlbuilder.Identifier(table.table),
                        table_alias=sqlbuilder.Identifier(table_alias))
                    prev_table = table
                    prev_table_alias = table_alias
                else:
                    if table.join_type in SqlFrom.VALID_JOIN_TYPES:
                        join_type = table.join_type
                    else:
                        join_type = SqlFrom.INNER_JOIN
                    f = sqlbuilder.SQL("""{join_type} JOIN {table2_schema}.{table2} {table2_alias}

                    ON {table1_alias}.{join_field1} = {table2_alias}.{join_field2}""").format(
                        join_type=sqlbuilder.SQL(join_type),
                        table2_schema=sqlbuilder.Identifier(table.schema),
                        table2=sqlbuilder.Identifier(table.table),
                        table1_alias=sqlbuilder.Identifier(prev_table_alias),
                        join_field1=sqlbuilder.Identifier(table.join_fields[0].join_field1.field),
                        table2_alias=sqlbuilder.Identifier(table_alias),
                        join_field2=sqlbuilder.Identifier(table.join_fields[0].join_field2.field))
                    prev_table = table
                    prev_table_alias = table_alias
                view_from_tables.append(f)

            view_fields = []
            for field in fields:
                if getattr(field, 'expression', None) is not None:
                    field_sql = field.expression
                else:
                    field_sql = sqlbuilder.SQL("{table_alias}.{field}").format(
                        table_alias=sqlbuilder.Identifier(field.table_alias),
                        field=sqlbuilder.Identifier(field.field)
                    )
                if field.alias:
                    field_sql = sqlbuilder.SQL(" ").join([field_sql, sqlbuilder.SQL("{alias}").format(alias=sqlbuilder.Identifier(field.alias))])
                view_fields.append(field_sql)

            where_sql = build_sqlview_where(where)
            if where_sql is not None:
                where_clause = sqlbuilder.SQL(" WHERE {clause}").format(clause=where_sql)
            else:
                where_clause = sqlbuilder.SQL("")

            query = sqlbuilder.SQL("""
            CREATE VIEW {schema}.{view_name} AS
            SELECT {fields_sql}
            {view_from}{where_clause}
            """).format(
                schema=sqlbuilder.Identifier(schema),
                view_name=sqlbuilder.Identifier(view_name),
                fields_sql=sqlbuilder.SQL(', ').join(view_fields),
                view_from=sqlbuilder.SQL(" ").join(view_from_tables),
                where_clause=where_clause,
            )
            self.cursor.execute(query)
            self.last_error = None
            return True
        except Exception as e:
            self.last_error = str(e)
            logger.exception("error creating SQL view")
            print(str(e))
            return False

    def get_view_definition(self, schema, view_name):
        """SELECT de una vista existente (para poder restaurarla), o None."""
        try:
            self.cursor.execute(
                "SELECT pg_get_viewdef(format('%%I.%%I', %s, %s)::regclass, true)", [schema, view_name])
            row = self.cursor.fetchone()
            return row[0].strip().rstrip(';') if row and row[0] else None
        except Exception:
            logger.exception("error reading SQL view definition")
            return None

    def delete_view(self, schema, view_name):
        query = sqlbuilder.SQL("DROP VIEW IF EXISTS {schema}.{view}").format(
            schema=sqlbuilder.Identifier(schema),
            view=sqlbuilder.Identifier(view_name))
        self.cursor.execute(query,  [])

    def create_geoserver_pk_metadata_table(self, schema):
        try:
            query = sqlbuilder.SQL("""
                CREATE TABLE {schema}.gt_pk_metadata (
                    table_schema TEXT NOT NULL,
                    table_name TEXT NOT NULL,
                    pk_column TEXT NOT NULL,
                    pk_column_idx INTEGER,
                    pk_policy VARCHAR(32),
                    pk_sequence TEXT,
                    unique (table_schema, table_name, pk_column),
                    check (pk_policy in ('sequence', 'assigned', 'autogenerated'))
                )"""
            ).format(
                schema=sqlbuilder.Identifier(schema)
            )
            self.cursor.execute(query)
            return True
        except Exception as e:
            print(str(e))
            return False       

    def insert_geoserver_view_pk_columns(self, schema, table, pks):
        try:
            if not self.table_exists('gt_pk_metadata', schema=schema):
                self.create_geoserver_pk_metadata_table(schema)
            query = sqlbuilder.SQL("""
                INSERT INTO {schema}.gt_pk_metadata
                (table_schema, table_name, pk_column)
                VALUES (%s, %s, %s)
            """).format(
                schema=sqlbuilder.Identifier(schema)
            )
            for pk in pks:
                self.cursor.execute(query, [schema, table, pk])
            return True
        except Exception as e:
            import logging
            #logging.basicConfig()
            logger = logging.getLogger()
            logger.exception(str(e))
            print(str(e))
            return False
    
    def delete_geoserver_view_pk_columns(self, schema, table):
        try:
            if not self.table_exists('gt_pk_metadata', schema=schema):
                pass
            query = sqlbuilder.SQL("""
                DELETE FROM {schema}.gt_pk_metadata
                WHERE table_schema = %s AND table_name = %s
            """).format(
                schema=sqlbuilder.Identifier(schema)
            )
            self.cursor.execute(query, [schema, table])
            return True
        except Exception as e:
            print(str(e))
            return False

    def get_geoserver_view_pk_columns(self, schema, table):
        try:
            query = sqlbuilder.SQL("""
            SELECT pk_column FROM {schema}.gt_pk_metadata WHERE table_name = %s AND table_schema = %s
            """).format(schema=sqlbuilder.Identifier(schema))
            self.cursor.execute(query, [table, schema])
            return [r[0] for r in self.cursor.fetchall()]
        except:
            # the table may not exist, this is not an error
            return []

    def get_gt_pk_metadata_full_rows(self, schema, table):
        """Return full gt_pk_metadata rows for a view (all columns)."""
        try:
            if not self.table_exists('gt_pk_metadata', schema=schema):
                return []
            query = sqlbuilder.SQL(
                "SELECT table_schema, table_name, pk_column, pk_column_idx, pk_policy, pk_sequence "
                "FROM {schema}.gt_pk_metadata WHERE table_schema = %s AND table_name = %s"
            ).format(schema=sqlbuilder.Identifier(schema))
            self.cursor.execute(query, [schema, table])
            return [
                {
                    'table_schema': r[0], 'table_name': r[1], 'pk_column': r[2],
                    'pk_column_idx': r[3], 'pk_policy': r[4], 'pk_sequence': r[5],
                }
                for r in self.cursor.fetchall()
            ]
        except Exception:
            return []

    def insert_gt_pk_metadata_full_row(self, schema, view_name, row):
        """Insert one full row into gt_pk_metadata (creates table if missing)."""
        if not self.table_exists('gt_pk_metadata', schema=schema):
            self.create_geoserver_pk_metadata_table(schema)
        query = sqlbuilder.SQL("""
            INSERT INTO {schema}.gt_pk_metadata
            (table_schema, table_name, pk_column, pk_column_idx, pk_policy, pk_sequence)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (table_schema, table_name, pk_column) DO UPDATE
                SET pk_column_idx = EXCLUDED.pk_column_idx,
                    pk_policy     = EXCLUDED.pk_policy,
                    pk_sequence   = EXCLUDED.pk_sequence
        """).format(schema=sqlbuilder.Identifier(schema))
        self.cursor.execute(query, [
            schema,
            view_name,
            row.get('pk_column'),
            row.get('pk_column_idx'),
            row.get('pk_policy'),
            row.get('pk_sequence'),
        ])

    def get_view_definition(self, schema, view_name):
        """Return the SQL body of a view from information_schema, or None."""
        self.cursor.execute(
            "SELECT view_definition FROM information_schema.views "
            "WHERE table_schema = %s AND table_name = %s",
            [schema, view_name],
        )
        row = self.cursor.fetchone()
        return row[0] if row else None

    def find_view_in_any_schema(self, view_name):
        """
        Search all non-system schemas for a view with the given name.
        Returns (schema, sql) or (None, None) if not found.
        Uses pg_get_viewdef which is more reliable than information_schema.
        """
        self.cursor.execute(
            """
            SELECT n.nspname, pg_get_viewdef(c.oid, true)
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relname = %s
              AND c.relkind = 'v'
              AND n.nspname NOT IN ('information_schema', 'pg_catalog')
              AND n.nspname NOT LIKE 'pg_%%'
            ORDER BY n.nspname
            LIMIT 1
            """,
            [view_name],
        )
        row = self.cursor.fetchone()
        return (row[0], row[1]) if row else (None, None)

    def get_views_in_schema(self, schema, names):
        """Return the subset of *names* that are views in *schema*."""
        if not names:
            return set()
        placeholders = ','.join(['%s'] * len(names))
        self.cursor.execute(
            f"SELECT table_name FROM information_schema.views "
            f"WHERE table_schema = %s AND table_name IN ({placeholders})",
            [schema] + list(names),
        )
        return {row[0] for row in self.cursor.fetchall()}

    def create_view_from_sql(self, schema, view_name, sql, force_unique=False):
        """
        CREATE [OR REPLACE] VIEW schema.view_name AS <sql>.

        When force_unique=False (default):
          - If the name is free or already a VIEW: uses CREATE OR REPLACE VIEW
            (replaces the existing view in-place).
          - If the name is taken by a non-view object (table, etc.): appends a
            numeric suffix (_1, _2, …) until a free name is found.

        When force_unique=True (used during import to always produce a fresh layer):
          - Finds the first name that is entirely free in PostgreSQL (no object of
            ANY kind at schema.name), then uses CREATE VIEW (without OR REPLACE).
          - This guarantees that each import produces a new independent view rather
            than overwriting an existing one.

        Returns the actual view name used.
        """
        def _pg_name_free(name):
            self.cursor.execute(
                """
                SELECT 1 FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relname = %s
                """,
                [schema, name],
            )
            return self.cursor.fetchone() is None

        if force_unique:
            # Always create a brand-new view; never replace an existing one.
            suffix = 1
            candidate = view_name
            while not _pg_name_free(candidate):
                candidate = '%s_%d' % (view_name, suffix)
                suffix += 1
            view_name = candidate
            stmt = (
                sqlbuilder.SQL("CREATE VIEW {schema}.{view} AS ").format(
                    schema=sqlbuilder.Identifier(schema),
                    view=sqlbuilder.Identifier(view_name),
                )
                + sqlbuilder.SQL(sql)
            )
            self.cursor.execute(stmt)
            return view_name

        # Default path: replace existing views, suffix non-view conflicts.
        self.cursor.execute(
            """
            SELECT c.relkind
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND c.relname = %s
            """,
            [schema, view_name],
        )
        row = self.cursor.fetchone()
        if row and row[0] != 'v':
            # Name is taken by a table (r), materialized view (m), sequence (S), etc.
            suffix = 1
            candidate = '%s_%d' % (view_name, suffix)
            while not _pg_name_free(candidate):
                suffix += 1
                candidate = '%s_%d' % (view_name, suffix)
            view_name = candidate

        stmt = (
            sqlbuilder.SQL("CREATE OR REPLACE VIEW {schema}.{view} AS ").format(
                schema=sqlbuilder.Identifier(schema),
                view=sqlbuilder.Identifier(view_name),
            )
            + sqlbuilder.SQL(sql)
        )
        self.cursor.execute(stmt)
        return view_name

    def get_pk_columns(self, table, schema='public'):
        qualified_table = quote_ident(schema, self.conn) + "." + quote_ident(table, self.conn) 

        query = sqlbuilder.SQL("""
        SELECT a.attname AS field_name
                        FROM pg_index i
                        JOIN pg_attribute a ON a.attrelid = i.indrelid
                        AND a.attnum = ANY(i.indkey)
                        WHERE
                        i.indrelid = ({schema_table})::regclass
                        AND i.indisprimary
        """).format(schema_table=sqlbuilder.Literal(qualified_table))
        self.cursor.execute(query)
        pks = self.cursor.fetchall()
        
        # Si no hay clave primaria, buscar índice UNIQUE
        if len(pks) == 0:
            if self.is_view(schema, table):
                return self.get_geoserver_view_pk_columns(schema, table)
            
            # Buscar índices UNIQUE
            unique_query = sqlbuilder.SQL("""
            SELECT a.attname AS field_name
                            FROM pg_index i
                            JOIN pg_attribute a ON a.attrelid = i.indrelid
                            AND a.attnum = ANY(i.indkey)
                            WHERE
                            i.indrelid = ({schema_table})::regclass
                            AND i.indisunique
                            AND NOT i.indisprimary
                            ORDER BY i.indnatts ASC
                            LIMIT 1
            """).format(schema_table=sqlbuilder.Literal(qualified_table))
            self.cursor.execute(unique_query)
            unique_cols = self.cursor.fetchall()
            if len(unique_cols) > 0:
                return [r[0] for r in unique_cols]
        
        return [r[0] for r in pks]
    
    def get_fields(self, table, schema='public'):
        #self.cursor.execute("""
        #SELECT column_name FROM information_schema.columns
        #WHERE table_schema = %s AND table_name = %s 
        #""", [schema, table])

        self.cursor.execute("""
        SELECT a.attname AS column_name FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_attribute a ON a.attrelid = c.oid
        WHERE n.nspname = %s
        AND c.relname = %s
        AND a.attnum > 0
        AND NOT a.attisdropped;
        """, [schema, table])
               
        return [r[0] for r in self.cursor.fetchall()]

    def get_fields_by_datatype(self, datatype, table, schema='public'):
        if isinstance(datatype, list):
            datatype_sqls = []
            for i in datatype:
                datatype_sqls.append(sqlbuilder.SQL('data_type = {dt}').format(dt=sqlbuilder.Literal(i)))
            data_type_cond=sqlbuilder.SQL(" OR ").join(datatype_sqls)
        else:
            data_type_cond = sqlbuilder.SQL('data_type = {dt}').format(dt=sqlbuilder.Literal(datatype))
        
        query = sqlbuilder.SQL("""SELECT column_name FROM information_schema.columns
                       WHERE table_schema = %s AND table_name = %s AND ({data_type_cond})""").format(
            data_type_cond=data_type_cond
        )
        self.cursor.execute(query, [schema, table])
        return [r[0] for r in self.cursor.fetchall()]

    def _parse_sql_identifier(self, s, expected_next_char, pattern=plainIdentifierPattern):
        """
        Parses the provided string an returns a tuple with the parsed identifier and the rest of the string.
        Returns a tuple of empty strings if the provided string could not be properly parsed
        """
        if len(s) > 0 and s[0] != '"':
            # unquoted, normal identifier
            
            pos = s.find(expected_next_char)
            if pos > 0:
                identifier = s[:pos]
                if pattern.match(identifier):
                    return (identifier, s[pos+1:])
        else:
            s = s[1:]
            prev_escape_char = ''
            seq_name_list = []
            for idx, c in enumerate(s):
                if c == '"':
                    if prev_escape_char == '"':
                        seq_name_list.append('"')
                        prev_escape_char = ''
                    else:
                        prev_escape_char = '"'
                elif prev_escape_char != '"':
                    seq_name_list.append(c)
                else:
                    seq_name = ''.join(seq_name_list)
                    str_end = s[idx:]
                    break
            if len(str_end) > 0 and str_end[0] == expected_next_char:
                return (seq_name, str_end[1:])
        return ('', '')
    
    def _parse_sequence_name(self, definition):
        schema, seq_name, _ = self._parse_qualified_identifier(definition, "'", "nextval('")
        return (schema, seq_name)
    
    def _parse_function_def(self, definition):
        return self._parse_qualified_identifier(definition, "(", 'CREATE OR REPLACE FUNCTION ')
    
    def _parse_function_call(self, definition):
        if definition.startswith('EXECUTE FUNCTION'):
            (schema, func_name, end_str) = self._parse_qualified_identifier(definition, '(', 'EXECUTE FUNCTION ')
        else:
            (schema, func_name, end_str) = self._parse_qualified_identifier(definition, '(', 'EXECUTE PROCEDURE ')
        params = end_str[:-1]
        return (schema, func_name, params)

    def _parse_qualified_identifier(self, definition, end_char, skip_string):
        s = definition[len(skip_string):]
        
        # faster check for plain unquoted identifiers (common case)
        (schema_seq_name, str_end) =  self._parse_sql_identifier(s, end_char, plainSchemaIdentifierPattern)
        if len(schema_seq_name) > 0:
            parts = schema_seq_name.split(".")
            if len(parts) > 1:
                return (parts[0], parts[1], str_end)
            else:
                return ('', parts[0], str_end)

        # deep check for quoted identifiers
        (schema, str_end) =  self._parse_sql_identifier(s, '.')
        if schema != '':
            (seq_name, str_end) =  self._parse_sql_identifier(str_end, end_char)
        else:
            (seq_name, str_end) =  self._parse_sql_identifier(s, end_char)
        return (schema, seq_name, str_end)
        
    def sequence_exists(self, schema, sequence):
        query = """SELECT 1 FROM pg_class c
            LEFT JOIN pg_namespace n on c.relnamespace = n.oid
            WHERE c.relkind = 'S' AND n.nspname = %s AND relname = %s"""
        self.cursor.execute(query, [schema, sequence])
        return (self.cursor.rowcount > 0)
                 
    def get_sequences(self, table, schema='public'):
        """
        Returns a list of tuples, each tuple containing:
        (col_name, full_sequence_name, schema, sequence_name)
        """
        query = """SELECT column_name, column_default FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        AND column_default LIKE %s
        """
        self.cursor.execute(query, [schema, table, 'nextval%'])

        result = []
        for (col, col_default) in self.cursor.fetchall():
            try:
                seq_schema, seq_name = self._parse_sequence_name(col_default)
                if seq_name != '':
                    if seq_schema == '': # for non qualified sequences
                        seq_schema = schema
                    result.append((col, seq_schema, seq_name))
            except:
              pass

        return result

    def schema_exists(self, schema):
        self.cursor.execute("""
        SELECT count(*) FROM information_schema.schemata WHERE schema_name = %s
        """, [schema])
        results = self.cursor.fetchall()
        exists = results[0][0]
        return (exists > 0)
        
    def get_pk_sequences(self, table, schema='public'):
        seqs = self.get_sequences(table, schema)
        pks = self.get_pk_columns(table, schema)
        result = []
        for (col, schema, seq_name) in seqs:
            if col in pks:
              result.append((col, schema, seq_name))
        return result

    def update_pk_sequences(self, table, schema='public'):
        """
        Ensures the sequence start value is higher than any existing value for the column.
        We combine max(id) and last_value because we want to modify the sequence ONLY if
        'last_value' is smaller than the maximum id value.
        """
        seqs = self.get_pk_sequences(table, schema)
        sql = """SELECT setval({seq}, s3.next_val) FROM
                    (SELECT GREATEST(max_id, last_value) next_val from
                    (SELECT last_value from {seq_schema}.{seq_name}) s1,
                    (SELECT MAX({col}) max_id from {schema}.{table}) s2) s3"""
        for (col, seq_schema, seq_name) in seqs:
            full_sequence = quote_ident(seq_schema, self.conn) + "." + quote_ident(seq_name, self.conn)
            query = sqlbuilder.SQL(sql).format(
                seq=sqlbuilder.Literal(full_sequence),
                seq_schema=sqlbuilder.Identifier(seq_schema),
                seq_name=sqlbuilder.Identifier(seq_name),
                col=sqlbuilder.Identifier(col),
                schema=sqlbuilder.Identifier(schema),
                table=sqlbuilder.Identifier(table))
            self.cursor.execute(query)

    def get_table_info(self, table, schema='public'):
        """
        Gets a TableInfo object describing the columns of the table:
        column names, primary keys, column properties (order, column name,
        type, length, precission, scale, whether it is nullable, whether it
        is a primary key and whether it is serial).

        This method queries pg_attribute to be able to query normal tables and
        materialized views. Primary keys declared in gt_pk_metadata table are
        considered when the queried relation is a view and has no real primary
        keys.

        See also: TableInfo
        """
        qualified_table = quote_ident(schema, self.conn) + "." + quote_ident(table, self.conn) 
        sql = sqlbuilder.SQL("""
        SELECT q1.*, q2.attname IS NOT NULL AS is_pk, (q2.owned_seq IS NOT NULL AND q2.attname IS NOT NULL) AS is_serial
        FROM (
        SELECT a.attnum, a.attname,
        CASE WHEN t.typelem <> 0 AND t.typlen = -1 THEN 'ARRAY'
                ELSE format_type(a.atttypid, null)
        END,
        information_schema._pg_char_max_length(a.atttypid, a.atttypmod),
        information_schema._pg_numeric_precision(a.atttypid, a.atttypmod),
        information_schema._pg_numeric_scale(a.atttypid, a.atttypmod),
        a.attnotnull
        FROM pg_attribute a
        JOIN (pg_class c JOIN pg_namespace nc ON (c.relnamespace = nc.oid)) ON a.attrelid = c.oid
        JOIN (pg_type t JOIN pg_namespace nt ON (t.typnamespace = nt.oid)) ON a.atttypid = t.oid
        WHERE a.attnum > 0
        AND NOT a.attisdropped
        AND nc.nspname = %s
        AND c.relname = %s
        ) q1
        LEFT OUTER JOIN 
        (SELECT a.attname, pg_get_serial_sequence('{schema}.{table}', a.attname) AS owned_seq
                    FROM pg_index i
                    JOIN pg_attribute a ON a.attrelid = i.indrelid
                    AND a.attnum = ANY(i.indkey)
                    WHERE
                    i.indrelid = ({schema_table})::regclass
                    AND i.indisprimary
            ) q2
                    ON q1.attname = q2.attname
                    ORDER BY q1.attnum

        """).format(
            schema_table=sqlbuilder.Literal(qualified_table),
                schema=sqlbuilder.Identifier(schema),
                table=sqlbuilder.Identifier(table)
            )
        self.cursor.execute(sql, [schema, table])
        columns = []
        pks = []
        col_info = {}
        for r in self.cursor.fetchall():
            field_def = {
                'order':r[0],
                'name': r[1],
                'type': r[2],
                'length': r[3],
                'precision': r[4],
                'scale': r[5],
                'nullable': False if r[6] else True,
                'is_pk': r[7],
                'is_serial': r[8]
            }
            col_info[r[1]] = field_def
            columns.append(r[1])
            if field_def['is_pk']:
                pks.append(r[1])
        
        # Si no hay PK, buscar alternativas
        if len(pks) == 0:
            # Para vistas, consultar gt_pk_metadata
            if self.is_view(schema, table):
                pk_info = self.get_geoserver_view_pk_columns(schema, table)
                if len(pk_info) > 0:
                    for pk in pk_info:
                        pks.append(pk)
            
            # Para vistas materializadas y tablas sin PK, buscar índice UNIQUE
            if len(pks) == 0 and (self.is_materialized_view(schema, table) or not self.is_view(schema, table)):
                unique_query = sqlbuilder.SQL("""
                SELECT a.attname AS field_name
                                FROM pg_index i
                                JOIN pg_attribute a ON a.attrelid = i.indrelid
                                AND a.attnum = ANY(i.indkey)
                                WHERE
                                i.indrelid = ({schema_table})::regclass
                                AND i.indisunique
                                AND NOT i.indisprimary
                                ORDER BY i.indnatts ASC
                                LIMIT 1
                """).format(schema_table=sqlbuilder.Literal(qualified_table))
                self.cursor.execute(unique_query)
                unique_cols = self.cursor.fetchall()
                if len(unique_cols) > 0:
                    for r in unique_cols:
                        pks.append(r[0])
        
        return TableInfo(columns, col_info, pks)

    def get_fields_info(self, table, schema='public', pk_info=False):
        """
        Gets the list of columns of the table and some column information:
        order, column name, type, length, precission, scale and whether it is
        nullable.

        This method queries pg_attribute to be able to query normal tables and
        materialized views.

        See also: similar method get_table_info.
        """
        if not pk_info:
            self.cursor.execute("""
            SELECT a.attnum, a.attname,
            CASE WHEN t.typelem <> 0 AND t.typlen = -1 THEN 'ARRAY'
                ELSE format_type(a.atttypid, null)
            END,
            information_schema._pg_char_max_length(a.atttypid, a.atttypmod),
            information_schema._pg_numeric_precision(a.atttypid, a.atttypmod),
            information_schema._pg_numeric_scale(a.atttypid, a.atttypmod),
            a.attnotnull
            FROM pg_attribute a
            JOIN (pg_class c JOIN pg_namespace nc ON (c.relnamespace = nc.oid)) ON a.attrelid = c.oid
            JOIN (pg_type t JOIN pg_namespace nt ON (t.typnamespace = nt.oid)) ON a.atttypid = t.oid
            WHERE a.attnum > 0
            AND NOT a.attisdropped
            AND nc.nspname = %s
            AND c.relname = %s
            ORDER BY a.attnum;
            """, [schema, table])
            rows = []
            for r in self.cursor.fetchall():
                field_def = {
                    'order':r[0],
                    'name': r[1],
                    'type': r[2],
                    'length': r[3],
                    'precision': r[4],
                    'scale': r[5],
                    'nullable': 'NO' if r[6] else 'YES'
                }
                rows.append(field_def)
        else:
            qualified_table = quote_ident(schema, self.conn) + "." + quote_ident(table, self.conn) 
            sql = sqlbuilder.SQL("""
            SELECT q1.*, q2.attname IS NOT NULL AS is_pk, (q2.owned_seq IS NOT NULL AND q2.attname IS NOT NULL) AS is_serial
            FROM (
            SELECT a.attnum, a.attname,
            CASE WHEN t.typelem <> 0 AND t.typlen = -1 THEN 'ARRAY'
                 ELSE format_type(a.atttypid, null)
            END,
            information_schema._pg_char_max_length(a.atttypid, a.atttypmod),
            information_schema._pg_numeric_precision(a.atttypid, a.atttypmod),
            information_schema._pg_numeric_scale(a.atttypid, a.atttypmod),
            a.attnotnull
            FROM pg_attribute a
            JOIN (pg_class c JOIN pg_namespace nc ON (c.relnamespace = nc.oid)) ON a.attrelid = c.oid
            JOIN (pg_type t JOIN pg_namespace nt ON (t.typnamespace = nt.oid)) ON a.atttypid = t.oid
            WHERE a.attnum > 0
            AND NOT a.attisdropped
            AND nc.nspname = %s
            AND c.relname = %s
            ) q1
            LEFT OUTER JOIN 
            (SELECT a.attname, pg_get_serial_sequence('{schema}.{table}', a.attname) AS owned_seq
                        FROM pg_index i
                        JOIN pg_attribute a ON a.attrelid = i.indrelid
                        AND a.attnum = ANY(i.indkey)
                        WHERE
                        i.indrelid = ({schema_table})::regclass
                        AND i.indisprimary
              ) q2
                        ON q1.attname = q2.attname
                        ORDER BY q1.attnum

            """).format(
                schema_table=sqlbuilder.Literal(qualified_table),
                schema=sqlbuilder.Identifier(schema),
                table=sqlbuilder.Identifier(table)
            )
            self.cursor.execute(sql, [schema, table])
            rows = []
            num_pks = 0
            for r in self.cursor.fetchall():
                field_def = {
                    'order':r[0],
                    'name': r[1],
                    'type': r[2],
                    'length': r[3],
                    'precision': r[4],
                    'scale': r[5],
                    'nullable': 'NO' if r[6] else 'YES',
                    'is_pk': r[7],
                    'is_serial': r[8]
                }
                rows.append(field_def)
                if field_def['is_serial']:
                    num_pks = num_pks + 1
            if num_pks == 0 and self.is_view(schema, table):
                pks = self.get_geoserver_view_pk_columns(schema, table)
                if len(pks) > 0:
                    for field_def in rows:
                        if field_def['name'] in pks:
                            field_def['is_pk'] = True
        return rows

    def get_fields_info_stsql(self, table, schema='public'):
        """
        Gets the list of columns of the table and some column information:
        order, column name, type, length, precission, scale and whether it is
        nullable.

        This method queries information_schema.columns which is standard SQL but
        it is not valid to query materialized views.

        This method is deprecated, use get_fields_info instead.
        """
        self.cursor.execute("""
        SELECT ordinal_position, column_name, data_type, character_maximum_length, numeric_precision, numeric_scale, is_nullable FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s 
        """, [schema, table])
        rows = []
        for r in self.cursor.fetchall():
            field_def = {
                'order':r[0],
                'name': r[1],
                'type': r[2],
                'length': r[3],
                'precision': r[4],
                'scale': r[5],
                'nullable': r[6]}
            rows.append(field_def)
        return rows

    def get_mosaic_temporal_info(self, table, schema='public',default_mode=None, default_value=None):
         
        query = sqlbuilder.SQL("SELECT COALESCE(to_char(MIN(date), 'YYYY-MM-DD HH24:MI:SS'), ''), COALESCE(to_char(MAX(date), 'YYYY-MM-DD HH24:MI:SS'), '') FROM {schema}.{table}").format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table)
        )
        
        self.cursor.execute(query, [])
        min = None
        max = None
        r = self.cursor.fetchone()
        if r:
            min = r[0]
            max = r[1]
        
        values=[]
        query = sqlbuilder.SQL("SELECT COALESCE(to_char(date, 'YYYY-MM-DD HH24:MI:SS'), '') FROM {schema}.{table}").format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table)
        )
        self.cursor.execute(query, [])
        for r in self.cursor.fetchall():
            values.append(r[0])
        
        return [{'min_value':min, 'max_value':max, 'values': values}]
    
    
    def delete_mosaic(self, table, schema='public'):
        query = sqlbuilder.SQL("DROP TABLE IF EXISTS  {schema}.{table} CASCADE").format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table)
        )
        self.cursor.execute(query, [])
        return True
    
    
    def get_temporal_info(self, table, schema='public', field1=None, field2=None, default_mode=None, default_value=None):
        query = sqlbuilder.SQL("SELECT COALESCE(to_char(MIN(x.a), 'YYYY-MM-DD HH24:MI:SS'), '') FROM (SELECT {field} a FROM {schema}.{table}) x").format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table),
            field=sqlbuilder.Identifier(field1)
        )
        self.cursor.execute(query, [])
        min = None
        for r in self.cursor.fetchall():
            min = r[0]
        
        sql = sqlbuilder.SQL("""
                    SELECT COALESCE(to_char(MAX(x.a), 'YYYY-MM-DD HH24:MI:SS'), '') FROM
                    (
                    SELECT {field} a FROM {schema}.{table} WHERE {field} IS NOT NULL
                    ) x
                    """)
        
        if field2 == None or field2 =='' or field2 == field1:
            query = sql.format(
                schema=sqlbuilder.Identifier(schema),
                table=sqlbuilder.Identifier(table),
                field=sqlbuilder.Identifier(field1)
            )
        else:
            query = sql.format(
                schema=sqlbuilder.Identifier(schema),
                table=sqlbuilder.Identifier(table),
                field=sqlbuilder.Identifier(field2)
            )
        self.cursor.execute(query, [])
        max = None
        for r in self.cursor.fetchall():
            max = r[0]
            
        return [{'min_value':min, 'max_value':max}]
    
    
    def get_widget_geometry_info(self, table, schema='public', field=None, value=None, default_geometry_field='wkb_geometry'):
        sql = "SELECT json_build_object('type','Feature', 'geometry', ST_AsGeoJSON({default_geometry_field})::json, 'srs', ST_SRID({default_geometry_field}), 'properties', to_json(row)) FROM (SELECT * FROM {schema}.{table} {where} LIMIT 1) row"
        if not field or not value:
            where = sqlbuilder.SQL('')
            query = sqlbuilder.SQL(sql).format(
                default_geometry_field=sqlbuilder.Literal(default_geometry_field),
                schema=sqlbuilder.Identifier(schema),
                table=sqlbuilder.Identifier(table),
                field=sqlbuilder.Identifier(field),
                where=where
            )
            self.cursor.execute(query, [])
        else:
            where = sqlbuilder.SQL(" WHERE {field} = %s" )
            query = sqlbuilder.SQL(sql).format(
                default_geometry_field=sqlbuilder.Literal(default_geometry_field),
                schema=sqlbuilder.Identifier(schema),
                table=sqlbuilder.Identifier(table),
                field=sqlbuilder.Identifier(field),
                where=where
            )
            self.cursor.execute(query, [value])            
        geom = None
        for r in self.cursor.fetchall():
            geom = r[0]
        
        return geom
    
    def validate_data_type(self, data_type_def):
        """
        Returns a PostgreSQL data type if the provided data_type_def is valid,
        or None otherwise.
        """
        if data_type_def == 'character_varying' or data_type_def == 'character varying':
            return 'character varying'
        elif data_type_def == 'integer':
            return 'integer'
        elif data_type_def == 'double' or data_type_def == 'double precision':
            return 'double precision'
        elif data_type_def == 'boolean':
            return 'boolean'
        elif data_type_def == 'date':
            return 'date'
        elif data_type_def == 'time':
            return 'time'
        elif data_type_def == 'timestamp':
            return 'timestamp'
        elif data_type_def == 'timestamp_with_time_zone' or data_type_def == 'timestamp with time zone':
            return 'timestamp with time zone'
        elif data_type_def == 'bigint':
            return 'bigint'
        elif data_type_def == 'smallint':
            return 'smallint'
        elif data_type_def == 'cd_json':
            return 'character varying'
        elif data_type_def == 'link':
            return 'character varying'
        elif data_type_def == 'enumeration' or \
                data_type_def == 'multiple_enumeration' or \
                data_type_def == 'form':
            return 'character varying'

    def create_table(self, schema, table_name, geom_type, srs, fields):
        if geom_type == 'Point':
            geom_type = 'MultiPoint'
        if geom_type == 'LineString':
            geom_type = 'MultiLineString'
        if geom_type == 'Polygon':
            geom_type = 'MultiPolygon'
        geom_column = 'wkb_geometry'
        create_table_sqls = [
            sqlbuilder.SQL('ogc_fid serial NOT NULL'),
            sqlbuilder.SQL('{geom_column} geometry({geom_type},{srs})').format(
                                geom_type=sqlbuilder.Identifier(geom_type),
                                srs=sqlbuilder.Literal(int(srs)),
                                geom_column=sqlbuilder.Identifier(geom_column))
        ]
        
        for field in fields:
            data_type = self.validate_data_type(field.get('type'))
            if not data_type:
                continue
            if not field.get('nullable', True):
                nullable_sql = sqlbuilder.SQL('NOT NULL')
            else:
                nullable_sql = sqlbuilder.SQL('')
            if data_type == 'character varying' or \
                data_type == 'integer' or \
                data_type == 'double precision' or \
                data_type == 'boolean' or \
                data_type == 'date' or \
                data_type == 'time' or \
                data_type == 'timestamp' or \
                data_type == 'timestamp with time zone' or \
                data_type == 'bigint' or \
                data_type == 'smallinit' or \
                data_type == 'enumeration' or \
                data_type == 'multiple_enumeration' or \
                data_type == 'form':
                field_name_sql = sqlbuilder.Identifier(field.get('name'))
                if field.get('default'):
                    default_sql = sqlbuilder.SQL('DEFAULT ' + field.get('default'))
                else:
                    default_sql = sqlbuilder.SQL('')
            elif field.get('type') == 'boolean':
                field_name_sql = sqlbuilder.Identifier(field.get('name'))
                if field.get('default'):
                    default_sql = sqlbuilder.SQL('DEFAULT ' + field.get('default'))
                else:
                    default_sql = sqlbuilder.SQL('DEFAULT FALSE')
            elif field.get('type') == 'cd_json':
                field_name_sql = sqlbuilder.Identifier('cd_json_' + field.get('name'))
                if field.get('default'):
                    default_sql = sqlbuilder.SQL('DEFAULT ' + field.get('default'))
                else:
                    default_sql = sqlbuilder.SQL('')
            else:
                #logger.warning("Invalid type: " + data_type + " - Field: " + field.get('name', ''))
                continue
            field_sql = '{field_name} {data_type} {nullable} {default}'
            create_table_sqls.append(sqlbuilder.SQL(field_sql).format(
                    field_name=field_name_sql,
                    data_type=sqlbuilder.SQL(data_type),
                    nullable=nullable_sql,
                    default=default_sql
                ))
        
        create_table_sqls.append(
            sqlbuilder.SQL('CONSTRAINT {pkey_constraint} PRIMARY KEY (ogc_fid)').format(
                pkey_constraint=sqlbuilder.Identifier(table_name + '_pkey')
            ))
        
        sql = "CREATE TABLE {schema}.{table_name} ({fields_sql})"
        query = sqlbuilder.SQL(sql).format(
            schema=sqlbuilder.Identifier(schema),
            table_name=sqlbuilder.Identifier(table_name),
            fields_sql=sqlbuilder.SQL(', ').join(create_table_sqls))
        print((query.as_string(self.conn)))
        self.cursor.execute(query)
        spatial_idx_name = table_name + "_" + geom_column + "_geom_idx"
        query = sqlbuilder.SQL("""
            CREATE INDEX {idx_name}
            ON {schema}.{table}
            USING gist
            ({geom_col});
            """).format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table_name),
            geom_col=sqlbuilder.Identifier(geom_column),
            idx_name=sqlbuilder.Identifier(spatial_idx_name)
        )
        self.cursor.execute(query)
        
    def get_triggers(self, schema, table):
        """
        Returns a list of tuples:
        (table_schema, table_name, trigger_schema, trigger_name, event, orientation, activation, condition, definition)
        """
        
        query = """
            SELECT event_object_schema as table_schema,
                   event_object_table as table_name,
                   trigger_schema,
                   trigger_name,
                   string_agg(event_manipulation, ' OR ') as event,
                   action_orientation as orientation,
                   action_timing as activation,
                   action_condition as condition,
                   action_statement as definition
            FROM information_schema.triggers
            WHERE trigger_schema = %s AND event_object_table = %s
            GROUP BY table_schema,table_name,trigger_schema,trigger_name,orientation,activation,condition,definition

            ORDER BY table_schema,
                     table_name;
            """
        # print(query)
        self.cursor.execute(query, [schema, table])
        return self.cursor.fetchall()

    def clone_sequence(self, target_schema, target_table, column, seq_name, source_schema, source_table):
        if source_table != target_table:
            seq_name.replace(source_table, target_table)
        if seq_name.endswith("_gid_seq"):
            base_name = seq_name[:-8]
            suffix = "_gid_seq"
        elif seq_name.endswith("_ogc_fid_seq"):
            base_name = seq_name[:len("_ogc_fid_seq")]
            suffix = "_ogc_fid_seq"
        else:
            base_name = seq_name
            suffix = "_ogc_fid_seq"
        i = 0
        salt = ''
        while self.sequence_exists(target_schema, seq_name):
            seq_name = base_name + '_' + str(i) + salt + suffix
            i = i + 1
            if (i%1000) == 0:
                salt = '_' + "".join([ random.choice(string.ascii_uppercase + string.digits) for i in range(0,3)])
        query = sqlbuilder.SQL("CREATE SEQUENCE {target_schema}.{seq_name} OWNED BY {target_schema}.{target_table}.{column}").format(
            target_schema=sqlbuilder.Identifier(target_schema),
            seq_name=sqlbuilder.Identifier(seq_name),
            target_table=sqlbuilder.Identifier(target_table),
            column=sqlbuilder.Identifier(column))
        # print(query.as_string(self.conn))
        self.cursor.execute(query,  [])
        
        # Sincronizar la secuencia con el valor máximo existente en la tabla
        # COALESCE maneja el caso de tablas vacías o valores NULL
        # El tercer parámetro 'false' hace que el próximo nextval() devuelva exactamente este valor
        full_sequence = quote_ident(target_schema, self.conn) + "." + quote_ident(seq_name, self.conn)
        query = sqlbuilder.SQL("""
            SELECT setval(
                {full_sequence}, 
                COALESCE((SELECT MAX({column}) FROM {target_schema}.{target_table}), 0) + 1,
                false
            )
        """).format(
            full_sequence=sqlbuilder.Literal(full_sequence),
            target_schema=sqlbuilder.Identifier(target_schema),
            target_table=sqlbuilder.Identifier(target_table),
            column=sqlbuilder.Identifier(column))
        try:
            self.cursor.execute(query, [])
            result = self.cursor.fetchone()
            if result:
                logger.info(f"Sequence {target_schema}.{seq_name} synchronized to value: {result[0]}")
        except Exception as e:
            logger.warning(f"Error synchronizing sequence {target_schema}.{seq_name}: {str(e)}")
        
        query = sqlbuilder.SQL("ALTER TABLE {target_schema}.{target_table} ALTER COLUMN  {column} SET DEFAULT nextval({full_sequence})").format(
            target_schema=sqlbuilder.Identifier(target_schema),
            target_table=sqlbuilder.Identifier(target_table),
            column=sqlbuilder.Identifier(column),
            full_sequence=sqlbuilder.Literal(full_sequence))
        self.cursor.execute(query, [])

        query = sqlbuilder.SQL("ALTER TABLE {target_schema}.{target_table} ALTER COLUMN  {column} SET NOT NULL").format(
            target_schema=sqlbuilder.Identifier(target_schema),
            target_table=sqlbuilder.Identifier(target_table),
            column=sqlbuilder.Identifier(column))
        self.cursor.execute(query, [])
        """
        CREATE SEQUENCE wds_testclonado43.countries4326_ogc_fid_seq OWNED BY wds_testclonado43.countries4326.ogc_fid;  
        ALTER TABLE wds_testclonado43.countries4326 ALTER COLUMN  ogc_fid SET DEFAULT nextval('wds_testclonado43.countries4326_ogc_fid_seq');
        ALTER TABLE wds_testclonado43.countries4326 ALTER COLUMN  ogc_fid SET NOT NULL;
        ALTER SEQUENCE wds_testclonado43.countries4326_ogc_fid_seq OWNED BY wds_testclonado43.countries4326.ogc_fid;    -- 8.2 or later
        """
    
    def clone_pks(self, target_schema, target_table, source_schema, source_table):
        pks = self.get_pk_columns(source_table, source_schema)
        if len(pks) > 0:
            pk_fields = [sqlbuilder.Identifier(pk) for pk in pks]
            query = sqlbuilder.SQL("ALTER TABLE {schema}.{table}  ADD PRIMARY KEY ({fields})").format(
                schema=sqlbuilder.Identifier(target_schema),
                table=sqlbuilder.Identifier(target_table),
                fields=sqlbuilder.SQL(',').join(pk_fields)
            )
            self.cursor.execute(query)
        
    
    def clone_spatial_index(self, target_schema, target_table, geom_col):
        idx_name = target_table + "_" + geom_col + "_geom_idx"
        query = sqlbuilder.SQL("""
            CREATE INDEX {idx_name}
            ON {schema}.{table}
            USING gist
            ({geom_col});
            """).format(
            schema=sqlbuilder.Identifier(target_schema),
            table=sqlbuilder.Identifier(target_table),
            geom_col=sqlbuilder.Identifier(geom_col),
            idx_name=sqlbuilder.Identifier(idx_name)
        )
        self.cursor.execute(query)

    def get_function(self, schema, function_name):
        """
        Returns a tuple:
        (schema, func_name, funct_lang, definition, args, return_type)
        """
        query = sqlbuilder.SQL("""
            SELECT n.nspname as function_schema,
               p.proname as function_name,
               l.lanname as function_language,
               CASE when l.lanname = 'internal' then p.prosrc
                ELSE pg_get_functiondef(p.oid)
                END as definition,
               pg_get_function_arguments(p.oid) as function_arguments,
               t.typname as return_type
            FROM pg_proc p
                LEFT JOIN pg_namespace n on p.pronamespace = n.oid
                LEFT JOIN pg_language l on p.prolang = l.oid
                LEFT JOIN pg_type t on t.oid = p.prorettype 
            WHERE n.nspname not in ('pg_catalog', 'information_schema', 'public')
                AND p.proname = {function}
                AND n.nspname = {schema}
            ORDER BY function_schema, function_name;
        """).format(
            schema=sqlbuilder.Literal(schema),
            function=sqlbuilder.Literal(function_name))
        self.cursor.execute(query)

        result = self.cursor.fetchall()
        if len(result)>0:
            return result[0]

    def clone_function(self, target_schema, source_schema, source_function):
        function_tuple = self.get_function(source_schema, source_function)
        if function_tuple is not None:
            target_function = source_function
            (_, _, _, definition, _, _) = function_tuple
            function_tuple = self.get_function(target_schema, target_function)
            
            i = 1
            salt = ''
            while function_tuple is not None:
                target_function = source_function + '_' + str(i) + salt
                i = i + 1
                if (i%1000) == 0:
                    salt = '_' + "".join([ random.choice(string.ascii_uppercase + string.digits) for i in range(0,3)])
                function_tuple = self.get_function(target_schema, target_function)
        
        (_, _, end_str) = self._parse_function_def(definition)
        
        query = sqlbuilder.SQL("""
            CREATE OR REPLACE FUNCTION {schema}.{function}({definition}
        """).format(
            schema=sqlbuilder.Identifier(target_schema),
            function=sqlbuilder.Identifier(target_function),
            definition=sqlbuilder.SQL(end_str))
        # print(query.as_string(self.conn))
        self.cursor.execute(query)
        return target_function

    def install_trigger(self, trigger_name, target_schema, target_table,
                        activation, event, orientation, condition, func_schema, func_name, params):
        if not activation in ['BEFORE', 'AFTER', 'INSTEAD OF']:
            # FIXME: use a specific exception class
            raise Exception('Invalid activation value')
        if not re.match("^(INSERT|UPDATE|DELETE|TRUNCATE)( +(?:OR) +(INSERT|UPDATE|DELETE|TRUNCATE))*$", event):
            raise Exception('Unsupported event value')
        if not orientation in ['ROW', 'STATEMENT']:
            raise Exception('Invalid orientation value')
        if not isinstance(condition, sqlbuilder.SQL):
            condition = sqlbuilder.SQL(condition)
                
        if isinstance(params, list):
            params = sqlbuilder.SQL(', ').join([sqlbuilder.Literal(p) for p in params])
        else:
            params = sqlbuilder.SQL(params)
            
        definition = sqlbuilder.SQL("EXECUTE PROCEDURE {schema}.{function}({params})").format(
            schema=sqlbuilder.Identifier(func_schema),
            function=sqlbuilder.Identifier(func_name),
            params=params)
        query = sqlbuilder.SQL("""
            CREATE TRIGGER {trigger_name} {activation} {event}
            ON {schema}.{table}
            FOR EACH {orientation} {condition} {definition};
            """).format(
                trigger_name=sqlbuilder.Identifier(trigger_name),
            schema=sqlbuilder.Identifier(target_schema),
            table=sqlbuilder.Identifier(target_table),
            activation=sqlbuilder.SQL(activation),
            event=sqlbuilder.SQL(event),
            orientation=sqlbuilder.SQL(orientation),
            condition=condition,
            definition=definition
        )
        #print(query.as_string(self.conn))
        self.cursor.execute(query)
    
    def drop_trigger(self, trigger_name, target_schema, target_table):
        sql_tpl = 'DROP TRIGGER IF EXISTS {trigger_name} ON {schema}.{table}'
        query = sqlbuilder.SQL(sql_tpl).format(
            trigger_name=sqlbuilder.Identifier(trigger_name),
            schema=sqlbuilder.Identifier(target_schema),
            table=sqlbuilder.Identifier(target_table)
            )
        print(query.as_string(self.conn))
        self.cursor.execute(query)
    
    def enable_trigger(self, trigger_name, target_schema, target_table):
        """Habilita un trigger existente en la base de datos."""
        sql_tpl = 'ALTER TABLE {schema}.{table} ENABLE TRIGGER {trigger_name}'
        query = sqlbuilder.SQL(sql_tpl).format(
            trigger_name=sqlbuilder.Identifier(trigger_name),
            schema=sqlbuilder.Identifier(target_schema),
            table=sqlbuilder.Identifier(target_table)
        )
        self.cursor.execute(query)
    
    def disable_trigger(self, trigger_name, target_schema, target_table):
        """Deshabilita un trigger existente en la base de datos (no lo elimina)."""
        sql_tpl = 'ALTER TABLE {schema}.{table} DISABLE TRIGGER {trigger_name}'
        query = sqlbuilder.SQL(sql_tpl).format(
            trigger_name=sqlbuilder.Identifier(trigger_name),
            schema=sqlbuilder.Identifier(target_schema),
            table=sqlbuilder.Identifier(target_table)
        )
        self.cursor.execute(query)
        
    def clone_triggers(self, target_schema, target_table, source_schema, source_table):
        for trigger in self.get_triggers(source_schema, source_table):
            """
            table_schema = trigger[0]
            table_name = trigger[1]
            trigger_schema = trigger[2]
            trigger_name = trigger[3]
            event = trigger[4]
            orientation = trigger[5]
            activation = trigger[6]
            print(trigger_name)
            condition = trigger[7]
            definition = trigger[8]
            """
            (_, _, _, trigger_name, event, orientation, activation, condition, definition) = trigger
            if source_table != target_table and trigger_name.startswith(source_table):
                # try to get a equivalent name
                trigger_name = target_table + trigger_name[len(source_table):]
            if condition:
                condition = sqlbuilder.SQL("WHEN {condition}").format(condition=sqlbuilder.SQL(condition))
            else:
                condition = sqlbuilder.SQL("")
            (func_schema, func_name, end_str) = self._parse_function_call(definition)
            params = end_str[:-1]
            if func_schema == source_schema:
                func_name = self.clone_function(target_schema, source_schema, func_name)
                func_schema = target_schema
                
            definition = sqlbuilder.SQL("EXECUTE PROCEDURE {schema}.{function}({params})").format(
                schema=sqlbuilder.Identifier(target_schema),
                function=sqlbuilder.Identifier(func_name),
                params=sqlbuilder.SQL(params))
            
            self.install_trigger(trigger_name, target_schema, target_table, activation, event, orientation, condition, func_schema, func_name, params)

    def clone_table(self, schema, table_name, target_schema, new_table_name, copy_data=True):
        base_name = new_table_name
        i = 0
        while self.table_exists(new_table_name, target_schema):
            # get a unique name
            salt = ''
            new_table_name = base_name + '_' + str(i) + salt
            i = i + 1
            if (i%1000) == 0:
                salt = '_' + "".join([ random.choice(string.ascii_uppercase + string.digits) for i in range(0,3)])
        
        query_tpl = "CREATE TABLE {target_schema}.{new_table} AS TABLE {schema}.{table}"
        if not copy_data:
            query_tpl += " WITH NO DATA"
        query = sqlbuilder.SQL(query_tpl).format(
            target_schema=sqlbuilder.Identifier(target_schema),
            new_table=sqlbuilder.Identifier(new_table_name),
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table_name))
        # print(query.as_string(self.conn))
        self.cursor.execute(query)
        
        for (column, schema, seq_name) in self.get_sequences(table_name, schema):
            self.clone_sequence(target_schema, new_table_name, column, seq_name, schema, table_name)
        
        self.clone_pks(target_schema, new_table_name, schema, table_name)
        
        geom_cols = self.get_geometry_columns(table_name, schema)
        for geom_col in geom_cols:
            self.clone_spatial_index(target_schema, new_table_name, geom_col)
        
        self.clone_triggers(target_schema, new_table_name, schema, table_name)
        return new_table_name
        
    def delete_table(self, schema, table_name):
        query = sqlbuilder.SQL("DROP TABLE IF EXISTS {schema}.{table}").format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table_name))
        self.cursor.execute(query,  [])
        
    def insert_sql(self, schema, table_name, sql):
        query = "INSERT INTO " + schema + "." + table_name + " " + sql + ";"
        self.cursor.execute(query)

    def select_sql(self, schema, table_name, sql):
        query = "SELECT * FROM " + schema + "." + table_name + " " + sql + ";"
        self.cursor.execute(query)
        rows = self.cursor.fetchall()

        return rows

    def custom_query(self, query):
        self.cursor.execute(query)
        rows = self.cursor.fetchall()

        return rows
    
    def custom_query_fetchone(self, query):
        self.cursor.execute(query)
        row = self.cursor.fetchone()

        return row

    def custom_no_return_query(self, query, params=None):
        if params:
            self.cursor.execute(query, params)
        else:
            self.cursor.execute(query)


    def set_transaction(self):
        query = "BEGIN;"
        self.cursor.execute(query)
    
    def end_transaction_commit(self):
        query = "COMMIT;"
        self.cursor.execute(query)
        
    def end_transaction_rollback(self):
        query = "ROLLBACK;"
        self.cursor.execute(query)
    
    def remove_data(self, schema, table_name, sql=None):
        query = "DELETE FROM " + schema + "." + table_name
        if sql:
            query = query + ' WHERE ' + sql
        query = query + ';'
        
        self.cursor.execute(query)
        
    def get_count(self, schema, table):
        sql = "SELECT COUNT(*) FROM {schema}.{table}"
        query = sqlbuilder.SQL(sql).format(
                schema=sqlbuilder.Identifier(schema),
                table=sqlbuilder.Identifier(table))
        self.cursor.execute(query)
        row = self.cursor.fetchone()
        return row[0]

    def get_estimated_count(self, schema, table):
        query = "SELECT reltuples::BIGINT AS estimate FROM pg_class WHERE relname = %s";
        self.cursor.execute(query, [table])
        rows = self.cursor.fetchall()
        if self.cursor.rowcount == 1:
            return rows[0][0]
        else:
            return self.get_count(schema, table)
    
    def get_bbox_firstgeom(self, schema, table, expand):
        column_name = self.get_geometry_columns(table, schema)[0]
        if expand is None:
            expand = 0
        sql = """SELECT ST_XMin(bbox) xmin, ST_YMin(bbox) ymin, ST_XMax(bbox) xmax, ST_YMax(bbox) ymax
        FROM
        (SELECT BOX2D(ST_EXPAND(ST_TRANSFORM({column_name}, 4326), {expand})) bbox
        FROM {schema}.{table}
        WHERE %s IS NOT NULL LIMIT 1) as s0"""
        query = sqlbuilder.SQL(sql).format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table),
            column_name=sqlbuilder.Identifier(column_name),
            expand=sqlbuilder.Literal(expand)
            )
        self.cursor.execute(query, [column_name])
        row = self.cursor.fetchone()
        return (row[0], row[1], row[2], row[3])
    
    def get_bbox(self, schema, table_name, geom_field):
        """
        Returns a tuple containing the bounding box of the layer using the format (minx, miny, maxx, maxy)
        """
        sql = """
        SELECT ST_XMin(bbox) xmin, ST_YMin(bbox) ymin, ST_XMax(bbox) xmax, ST_YMax(bbox) ymax
        FROM
        (SELECT ST_Extent({geom_field}) bbox FROM {schema}.{table} as s1) as s0
        """
        query = sqlbuilder.SQL(sql).format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table_name),
            geom_field=sqlbuilder.Identifier(geom_field))
        self.cursor.execute(query,  [])
        row = self.cursor.fetchone()
        return (row[0], row[1], row[2], row[3])
    
    def set_field_nullable(self, schema, table, field, nullable):
        """
        Sets a column to NULL / NOT NULL
        """
        if nullable:
            sql = "ALTER TABLE {schema}.{table} ALTER COLUMN {field} DROP NOT NULL ;"
        else:
            sql = "ALTER TABLE {schema}.{table} ALTER COLUMN {field} SET NOT NULL ;"
        query = sqlbuilder.SQL(sql).format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table),
            field=sqlbuilder.Identifier(field))
        self.cursor.execute(query)

    def set_field_default(self, schema, table, field, default_value=None):
        """
        Sets a column default value. Use None to drop the default value of a column.
        Warning: 'default_value' parameter is not protected against SQL injection.
        Always validate user input to feed this parameter.
        """
        if default_value is None:
            sql = "ALTER TABLE {schema}.{table} ALTER COLUMN {field} DROP DEFAULT"
        else:
            sql = "ALTER TABLE {schema}.{table} ALTER COLUMN {field} SET DEFAULT " + default_value
        query = sqlbuilder.SQL(sql).format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table),
            field=sqlbuilder.Identifier(field))
        self.cursor.execute(query)

    def check_has_null_values(self, schema, table, field):
        """
        Returns True if the column has any null values and False otherwise
        """
        sql = "SELECT 1 FROM {schema}.{table} WHERE {field} IS NULL LIMIT 1;"
        query = sqlbuilder.SQL(sql).format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table),
            field=sqlbuilder.Identifier(field))
        self.cursor.execute(query)
        if self.cursor.rowcount > 0:
            return True
        return False
    
    def is_column_nullable(self, schema, table, field):
        self.cursor.execute("""
        select c.is_nullable
        from information_schema.columns c
        join information_schema.tables t on c.table_schema = t.table_schema 
        and c.table_name = t.table_name
        where c.table_schema not in ('pg_catalog', 'information_schema')
          and t.table_type = 'BASE TABLE' and c.table_name=%s and c.table_schema=%s and column_name=%s;
        """, [table, schema, field])
        rows = self.cursor.fetchall()
        if(rows[0][0] == 'YES'):
            return False
        else:
            return True
        
    def nullable_cols(self, schema, table):
        self.cursor.execute("""
        select c.column_name, c.is_nullable
        from information_schema.columns c
        join information_schema.tables t on c.table_schema = t.table_schema 
        and c.table_name = t.table_name
        where c.table_schema not in ('pg_catalog', 'information_schema')
          and t.table_type = 'BASE TABLE' and c.table_name=%s and c.table_schema=%s;
        """, [table, schema])
        rows = self.cursor.fetchall()
        res = {}
        for r in rows:
            if(r[1] == 'YES'):
                res[r[0]] = False
            else:
                res[r[0]] = True
        return res

    def _columns_ddl(self, schema, table_name, query, before=None):
        """
        Ejecuta un cambio de columnas de gvSIG Online. Si la tabla tiene histórico de
        cambios, antes anota como no controlado lo que se haya cambiado por fuera y
        después anota la nueva estructura como controlada, todo en una transacción
        (la de la llamada, si ya hay una abierta). ``before``: función a ejecutar antes
        del cambio con el cursor (p. ej. guardar los valores de una columna).
        """
        from gvsigol_services import layer_history
        own_tx = (self.conn.autocommit and
                  self.conn.get_transaction_status() == psycopg2.extensions.TRANSACTION_STATUS_IDLE)
        if own_tx:
            self.cursor.execute('BEGIN')
        try:
            layer_history.before_columns_change(self.cursor, schema, table_name)
            if before:
                before(self.cursor)
            self.cursor.execute(query, [])
            layer_history.after_columns_change(self.cursor, schema, table_name)
            if own_tx:
                self.cursor.execute('COMMIT')
        except Exception:
            if own_tx:
                self.cursor.execute('ROLLBACK')
            raise

    def delete_column(self, schema, table_name, column_name, username=None, history_label=None,
                      field_conf=None, enumeration=None):
        """
        Borra una columna. Si la tabla tiene histórico de cambios activo, antes guarda
        sus valores en el histórico (en la misma transacción), para poder recuperar la
        columna con sus datos al restaurar o al deshacer el borrado. ``username`` y
        ``history_label`` identifican la operación en el historial; ``field_conf`` y
        ``enumeration`` (configuración del campo en la capa) se guardan con la definición
        de la columna para recuperarla igual.
        """
        from gvsigol_services import layer_history
        query = sqlbuilder.SQL("ALTER TABLE {schema}.{table} DROP COLUMN {column}").format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table_name),
            column=sqlbuilder.Identifier(column_name))
        self._columns_ddl(schema, table_name, query, before=lambda cur: layer_history.before_drop_column(
            cur, schema, table_name, column_name, username=username, label=history_label,
            field_conf=field_conf, enumeration=enumeration))

    def rename_column(self, schema, table_name, column_name, new_column_name):
        query = sqlbuilder.SQL("ALTER TABLE {schema}.{table} RENAME COLUMN {column_name} TO {new_column_name}").format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table_name),
            column_name=sqlbuilder.Identifier(column_name),
            new_column_name=sqlbuilder.Identifier(new_column_name))
        self._columns_ddl(schema, table_name, query)

    def add_column(self, schema, table_name, column_name, sql_type, nullable=True, default=None):
        """
        Warning: 'default' parameter is not protected against SQL injection. Always validate
        user input to feed this parameter.
        """
        data_type = self.validate_data_type(sql_type)
        if not data_type:
            raise Exception('Invalid data type')
        if not nullable:
            nullable_query = sqlbuilder.SQL("NOT NULL")
        else:
            nullable_query = sqlbuilder.SQL("")
        if default:
            default_query = sqlbuilder.SQL("DEFAULT " + default)
        else:
            default_query = sqlbuilder.SQL("")
        query = sqlbuilder.SQL("ALTER TABLE {schema}.{table} ADD COLUMN {column_name} {sql_type} {nullable} {default}").format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table_name),
            column_name=sqlbuilder.Identifier(column_name),
            sql_type=sqlbuilder.SQL(data_type),
            nullable=nullable_query,
            default=default_query)
        self._columns_ddl(schema, table_name, query)

    def alter_column_to_text(self, schema, table_name, column_name):
        """
        Convert an existing column to character varying, casting current values to text.
        Used when applying an enumeration to a numeric (or other non-text) column.
        """
        query = sqlbuilder.SQL(
            "ALTER TABLE {schema}.{table} "
            "ALTER COLUMN {column} TYPE character varying "
            "USING ({column})::text"
        ).format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table_name),
            column=sqlbuilder.Identifier(column_name),
        )
        self._columns_ddl(schema, table_name, query)

    """
    def allowed_conversion(self, new_type, old_type):
        " ""
        TO BE COMPLETED
        Note that some conversions are allowed but can fail depending on the input data (e.g. text to int with not int values)
        " ""
        if new_type == 'integer' and (old_type == 'character varying'
                                      or old_type == 'text'
                                      or old_type == 'double precision'
                                      or old_type == 'numeric'
                                      or old_type == 'boolean'):
            return True
        if new_type == 'double precision' and (old_type == 'character varying'
                                      or old_type == 'text'
                                      or old_type == 'double precision'
                                      or old_type == 'numeric'
                                      or old_type == 'boolean'):
            return True
        return False
        " ""
    """
    
    """
    def alter_column_type(self, schema, table_name, column_name, new_type, old_type, expression=None, cast=None):
        " ""
        TO BE COMPLETED
        " ""
        if not expression:
            expression = column_name
        
        if not cast:
            if new_type == 'integer' and (old_type == 'character varying' or old_type == 'text' or old_type == 'double precision'):
                cast = 'integer'
            if new_type == 'double precision' and (old_type == 'character varying' or old_type == 'text'):
                cast = 'double precision'
            else:
                cast = new_type
        if cast:
            sql = "ALTER TABLE {schema}.{table} ALTER COLUMN {column_name} TYPE {new_type} USING CAST ( {expression} AS {cast})"
        else:
            sql = "ALTER TABLE {schema}.{table} ALTER COLUMN {column_name} TYPE {new_type}"
        query = sqlbuilder.SQL(sql).format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table_name),
            column_name=sqlbuilder.Identifier(column_name),
            expression=sqlbuilder.Identifier(expression),
            new_type=sqlbuilder.Identifier(new_type))
        self.cursor.execute(query,  [])
    """

    def get_unique_values(self, schema, table_name, column_name, where=None, limit=None):
        """
        Valores distintos (como texto, sin nulos) ordenados. Con limit se leen como
        mucho limit filas: los nulos van al final, así que solo pueden ocupar la última.
        """
        values = []

        if not where:
            where = sqlbuilder.SQL("")

        try:
            query = sqlbuilder.SQL("SELECT DISTINCT({column_name}) FROM {schema}.{table} {where} ORDER BY {column_name} ASC").format(
                schema=sqlbuilder.Identifier(schema),
                table=sqlbuilder.Identifier(table_name),
                column_name=sqlbuilder.Identifier(column_name),
                where=where
            )
            params = []
            if limit is not None:
                query = query + sqlbuilder.SQL(" LIMIT %s")
                params.append(int(limit))
            self.cursor.execute(query, params)
            rows = self.cursor.fetchall()
            for row in rows:
                if row[0] is not None:
                    val = row[0]
                    if isinstance(val, str):
                        values.append(val)
                    else:
                        val = str(val)
                        values.append(val)

        except Exception as e:
            print("Query error!", e)
            return []
        return values

    def has_owned_sequence(self, schema, table, field):
        """
        Checks whether a column has an owned sequence, which is mainly used
        as an approximation to check if the primary key column of a table
        is a serial or bigserial column.
        """
        sql = "SELECT pg_get_serial_sequence('{schema}.{table}', {field})"
        query = sqlbuilder.SQL(sql).format(
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table),
            field=sqlbuilder.Literal(field)
            )
        self.cursor.execute(query)
        r = self.cursor.fetchall()
        if r[0][0] is None:
            return False
        return True

    def close(self):
        """
        Closes the connection. The Introspect object can't be used afterwards
        """
        self.conn.close()

