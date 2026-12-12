# -*- coding: utf-8 -*-
"""Extensiones, función e índices que necesita «Simple geocoder» en el almacén de datos."""
import json

from psycopg2 import sql
from psycopg2.extensions import quote_ident

from gvsigol_services.models import Datastore
from .geocoder_postgres import datastore_connection, datastore_params


class _Target():
    def __init__(self, provider):
        params = json.loads(provider.params)
        datastore = Datastore.objects.get(id=params['datastore_id'])
        self.connection_params = datastore_params(datastore)
        self.schema = self.connection_params['schema']
        self.table, self.text, self.geom = params['resource'], params['text_field'], params['geom_field']
        # Nombres de siempre, para reconocer los índices ya creados
        self.text_index = 'index_%s_on_%s_trigram' % (self.table, self.text)
        self.geom_index = 'index_%s_on_%s_spatial' % (self.table, self.geom)

    def regclass(self, cursor, name):
        cursor.execute('SELECT to_regclass(%s)::oid', (quote_ident(self.schema, cursor) + '.' + quote_ident(name, cursor),))
        return cursor.fetchone()[0]

    def is_table(self, cursor):
        """Las vistas no admiten índices: se buscan igual, pero sin ellos."""
        cursor.execute('SELECT relkind::text FROM pg_class WHERE oid = %s', (self.regclass(cursor, self.table),))
        row = cursor.fetchone()
        return bool(row) and row[0] in ('r', 'm', 'p')


def _has_functions(cursor):
    cursor.execute("SELECT to_regprocedure('immutable_unaccent(text)') IS NOT NULL"
                   " AND EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm')")
    return cursor.fetchone()[0]


def search_status(provider):
    """(se puede buscar, tiene los índices). Lanza psycopg2.Error si no hay conexión con el almacén."""
    target = _Target(provider)
    connection = datastore_connection(target.connection_params)
    try:
        with connection.cursor() as cursor:
            searchable = _has_functions(cursor)
            indexed = searchable and (not target.is_table(cursor) or bool(
                target.regclass(cursor, target.text_index) and target.regclass(cursor, target.geom_index)))
            return searchable, indexed
    finally:
        connection.close()


def create_search_index(provider):
    """Crea lo que falte. Lanza psycopg2.Error si el usuario del almacén no puede hacerlo."""
    target = _Target(provider)
    connection = datastore_connection(target.connection_params)
    try:
        with connection.cursor() as cursor:
            cursor.execute('CREATE EXTENSION IF NOT EXISTS pg_trgm')
            cursor.execute("SELECT to_regprocedure('immutable_unaccent(text)')")
            if cursor.fetchone()[0] is None:
                _create_unaccent_function(cursor)
            if target.is_table(cursor):
                names = {'table': sql.Identifier(target.schema, target.table), 'text': sql.Identifier(target.text),
                         'geom': sql.Identifier(target.geom), 'text_index': sql.Identifier(target.text_index),
                         'geom_index': sql.Identifier(target.geom_index)}
                cursor.execute(sql.SQL('CREATE INDEX IF NOT EXISTS {text_index} ON {table}'
                                       ' USING gin (immutable_unaccent({text}) gin_trgm_ops)').format(**names))
                cursor.execute(sql.SQL('CREATE INDEX IF NOT EXISTS {geom_index} ON {table}'
                                       ' USING gist (ST_Transform({geom}, 4326))').format(**names))
    finally:
        connection.close()


def _create_unaccent_function(cursor):
    cursor.execute('CREATE EXTENSION IF NOT EXISTS unaccent')
    cursor.execute("SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace"
                   " WHERE e.extname = 'unaccent'")
    schema = cursor.fetchone()[0]
    # Con el esquema delante: al crear índices, PostgreSQL 17 no usa el search_path de la sesión
    dictionary = quote_ident(schema, cursor) + '.unaccent'
    cursor.execute(sql.SQL(
        'CREATE FUNCTION immutable_unaccent(text) RETURNS text AS {body} LANGUAGE sql IMMUTABLE').format(
            body=sql.Literal('SELECT %s(\'%s\'::regdictionary, $1)' % (dictionary, dictionary.replace("'", "''")))))
