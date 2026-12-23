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
Papelera de la base de datos de los almacenes de gvSIG Online.

Una tabla o vista que ya no sirve (la de una capa borrada, o un recurso que se importó
y nunca se publicó) no se borra: se mueve al esquema ``gvsigol_trash`` de su base de
datos con un nombre único y se anota en TrashedResource. Su nombre queda libre en el
esquema original (se puede volver a crear una capa con él) y, si hacía falta, se puede
restaurar. Eliminarla de verdad es un paso aparte (purge).

Salvaguardas:
- Solo en almacenes PostGIS de la base de datos de gvSIG Online (GVSIGOL_USERS_CARTODB),
  nunca en bases de datos externas ni en el esquema public o los internos (PROTECTED_SCHEMAS),
  La papelera (mandar recursos sin publicar, restaurar, eliminar) es solo del superusuario;
  al borrar una capa, quien puede gestionarla puede mandar también su tabla (la vista lo
  comprueba antes de borrar la capa y llama con permission_checked=True).
- Nunca un recurso que use alguna capa ni una vista SQL de gvSIG Online.
- Nunca si otra tabla o vista depende de él (vistas, claves foráneas): se avisa de cuáles.
- Si tiene tabla de histórico de cambios (gvsigol_history), se mueve y se restaura con él.
- Nunca las tablas internas que gvSIG Online crea en el esquema (INTERNAL_TABLES).
- Los índices y secuencias de la tabla viajan con ella y su nombre es único por esquema: se
  renombran antes de moverla (dos esquemas pueden tener tablas iguales) y al restaurarla
  recuperan su nombre (TrashedResource.renamed_objects).
Todo el cambio en la base de datos va en una transacción.

Lo que lleva más de DB_TRASH_RETENTION_DAYS días (30 por defecto) en la papelera se elimina
cada noche (gvsigol_services.tasks.purge_db_trash).
"""
import datetime
import json
import logging

from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _
from psycopg2 import sql as sqlbuilder

logger = logging.getLogger('gvsigol')

TRASH_SCHEMA = 'gvsigol_trash'
LOCK_TIMEOUT = '5s'
# Días que se guarda un recurso en la papelera antes de eliminarlo (tarea purge_db_trash)
DEFAULT_RETENTION_DAYS = 30
# Esquemas en los que nunca se mueve nada: public puede tener las tablas de la propia
# aplicación; los demás son internos (histórico, papelera, topología, catálogo)
PROTECTED_SCHEMAS = ('public', TRASH_SCHEMA, 'gvsigol_history', 'topology', 'imagemosaic',
                     'pg_catalog', 'information_schema')

# Tablas que gvSIG Online crea en el esquema del almacén para su propio uso: gt_pk_metadata
# guarda la clave primaria de las vistas SQL para GeoServer (backend_postgis)
INTERNAL_TABLES = ('gt_pk_metadata',)

# relkind de PostgreSQL -> tipo en TrashedResource
_RELKINDS = {'r': 'table', 'p': 'table', 'v': 'view', 'm': 'matview'}
_ALTER = {'table': 'ALTER TABLE', 'view': 'ALTER VIEW', 'matview': 'ALTER MATERIALIZED VIEW'}
_DROP = {'table': 'DROP TABLE', 'view': 'DROP VIEW', 'matview': 'DROP MATERIALIZED VIEW'}


class TrashError(Exception):
    """Error con un mensaje para el usuario (ya traducido)."""


# ---------------------------------------------------------------------------
# Permisos y comprobaciones
# ---------------------------------------------------------------------------

def is_gvsigol_datastore(datastore):
    """
    Almacén PostGIS de la base de datos de gvSIG Online (no una base de datos externa) en
    un esquema propio (no public ni uno interno): el único en el que se pueden mover recursos.
    """
    if datastore is None or datastore.type != 'v_PostGIS':
        return False
    if (datastore.get_schema_name() or 'public').lower() in PROTECTED_SCHEMAS:
        return False
    from gvsigol_core.project_package.connection_utils import is_foreign_postgis_datastore
    try:
        return not is_foreign_postgis_datastore(datastore)
    except Exception:
        logger.exception('db_trash: cannot check the database of datastore %s', datastore.pk)
        return False


def can_manage_trash(user):
    """La papelera (y los recursos sin publicar) solo la gestiona el superusuario."""
    return bool(user and user.is_authenticated and user.is_superuser)


POSTGIS_TYPES = ('v_PostGIS', 'PostGIS', 'PostgreSQL')


def _is_foreign(datastore):
    from gvsigol_core.project_package.connection_utils import is_foreign_postgis_datastore
    return is_foreign_postgis_datastore(datastore)


def same_schema_datastores(datastore):
    """
    Ids de los almacenes que apuntan al mismo esquema de la misma base de datos que
    ``datastore`` (él incluido). Varios almacenes pueden compartir esquema, y una tabla
    publicada desde cualquiera de ellos no está libre en ninguno.

    Parte de utils.datastores_sharing_schema (mismo servidor, puerto, base de datos y
    esquema) y, ante la duda, añade los que tienen el mismo esquema y están también en la
    base de datos de gvSIG Online aunque la conexión esté escrita distinto (localhost, el
    nombre del servicio...): considerar de más solo hace que se proteja más.
    """
    from gvsigol_services import utils as services_utils
    from gvsigol_services.models import Datastore
    ids = [datastore.pk]
    try:
        ids += [d.pk for d in services_utils.datastores_sharing_schema(datastore)]
    except Exception:
        logger.exception('db_trash: cannot list the datastores sharing the schema of %s', datastore.pk)
    schema = (datastore.get_schema_name() or 'public').lower()
    try:
        here_in_gvsigol = not _is_foreign(datastore)
    except Exception:
        here_in_gvsigol = True
    if here_in_gvsigol:
        for other in Datastore.objects.filter(type__in=POSTGIS_TYPES).exclude(pk__in=ids).select_related('connection'):
            try:
                if (other.get_schema_name() or 'public').lower() == schema and not _is_foreign(other):
                    ids.append(other.pk)
            except Exception:
                # Si no se puede leer su conexión, se protege igualmente
                logger.exception('db_trash: cannot read the connection of datastore %s', other.pk)
                ids.append(other.pk)
    return ids


def on_datastore_deleted(datastore):
    """
    Antes de borrar un almacén (señal pre_delete): su papelera pasa a otro almacén del mismo
    esquema. Si no queda ninguno se elimina definitivamente, porque nadie podría restaurarla
    y sus tablas quedarían para siempre en el esquema de la papelera.
    """
    from gvsigol_services.models import Datastore, TrashedResource
    records = list(TrashedResource.objects.filter(datastore=datastore))
    if not records:
        return
    siblings = [pk for pk in same_schema_datastores(datastore) if pk != datastore.pk]
    if siblings:
        # Mejor uno de otro espacio de trabajo: al borrar un espacio de trabajo caen todos sus almacenes
        target = (Datastore.objects.filter(pk__in=siblings).exclude(workspace_id=datastore.workspace_id)
                  .values_list('pk', flat=True).first() or siblings[0])
        TrashedResource.objects.filter(pk__in=[r.pk for r in records]).update(datastore_id=target)
        logger.info('db_trash: trash of deleted datastore %s handed over to datastore %s', datastore.pk, target)
        return
    for record in records:
        try:
            purge(record, None, system=True)
        except Exception:
            logger.exception('db_trash: cannot purge %s of deleted datastore %s', record.trash_name, datastore.pk)


def layers_using(datastore, name):
    """Capas (de gvSIG Online) que usan la tabla o vista ``name`` del esquema del almacén,
    publicadas desde él o desde cualquier otro almacén del mismo esquema."""
    from gvsigol_services.models import Layer
    no_source = Q(source_name__isnull=True) | Q(source_name='')
    return Layer.objects.filter(datastore__in=same_schema_datastores(datastore)).filter(
        Q(source_name=name) | (no_source & Q(name=name)))


def _is_sqlview(datastore, name):
    from gvsigol_services.models import SqlView
    return SqlView.objects.filter(datastore__in=same_schema_datastores(datastore), name=name).exists()


def _relkind(cursor, schema, name):
    cursor.execute(
        'SELECT c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace '
        'WHERE n.nspname = %s AND c.relname = %s', [schema, name])
    row = cursor.fetchone()
    return _RELKINDS.get(row[0]) if row else None


def _exists(cursor, schema, name):
    cursor.execute(
        'SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace '
        'WHERE n.nspname = %s AND c.relname = %s', [schema, name])
    return cursor.fetchone() is not None


def _dependents(cursor, schema, name):
    """Vistas y tablas (con clave foránea) de otros objetos que dependen de schema.name."""
    cursor.execute("""
        WITH target AS (
            SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND c.relname = %s
        )
        SELECT DISTINCT dn.nspname, dc.relname
          FROM pg_depend d
          JOIN pg_rewrite r ON r.oid = d.objid
          JOIN pg_class dc ON dc.oid = r.ev_class
          JOIN pg_namespace dn ON dn.oid = dc.relnamespace
         WHERE d.classid = 'pg_rewrite'::regclass
           AND d.refobjid = (SELECT oid FROM target)
           AND dc.oid <> d.refobjid
        UNION
        SELECT DISTINCT kn.nspname, kc.relname
          FROM pg_constraint k
          JOIN pg_class kc ON kc.oid = k.conrelid
          JOIN pg_namespace kn ON kn.oid = kc.relnamespace
         WHERE k.contype = 'f'
           AND k.confrelid = (SELECT oid FROM target)
           AND k.conrelid <> k.confrelid
        ORDER BY 1, 2""", [schema, name])
    return ['%s.%s' % (s, n) for s, n in cursor.fetchall()]


def _history_table(schema, name):
    from gvsigol_services import layer_history as lh
    return lh.HISTORY_SCHEMA, lh.history_table_name(schema, name)


def _short_identifier(base, suffix=''):
    from gvsigol_services import layer_history as lh
    return lh._short_identifier(base, suffix)


def check_resource(cursor, datastore, name):
    """
    Comprueba que schema.name se puede mandar a la papelera. Devuelve su tipo
    ('table', 'view' o 'matview') o lanza TrashError con el motivo.
    """
    schema = datastore.get_schema_name()
    if not name:
        raise TrashError(_('No resource was given.'))
    if not is_gvsigol_datastore(datastore):
        raise TrashError(_('Only resources of gvSIG Online datastores (not in the public schema) can be removed.'))
    if name.lower() in INTERNAL_TABLES:
        raise TrashError(_('"{name}" is an internal table of gvSIG Online and cannot be removed.').format(name=name))
    if layers_using(datastore, name).exists():
        raise TrashError(_('"{name}" is used by a layer.').format(name=name))
    if _is_sqlview(datastore, name):
        raise TrashError(_('"{name}" is a SQL view: remove it from the SQL views page.').format(name=name))
    kind = _relkind(cursor, schema, name)
    if kind is None:
        raise TrashError(_('"{name}" does not exist in the database.').format(name=name))
    deps = _dependents(cursor, schema, name)
    if deps:
        raise TrashError(_('"{name}" cannot be removed because other database objects depend on it: {deps}.').format(
            name=name, deps=', '.join(deps)))
    return kind


# ---------------------------------------------------------------------------
# Operaciones
# ---------------------------------------------------------------------------

def _move(cursor, kind, schema, name, new_schema, new_name):
    """Mueve schema.name a new_schema.new_name (primero se renombra y luego cambia de esquema)."""
    alter = sqlbuilder.SQL(_ALTER[kind])
    if new_name != name:
        cursor.execute(sqlbuilder.SQL('{alter} {s}.{n} RENAME TO {nn}').format(
            alter=alter, s=sqlbuilder.Identifier(schema), n=sqlbuilder.Identifier(name),
            nn=sqlbuilder.Identifier(new_name)))
    if new_schema != schema:
        cursor.execute(sqlbuilder.SQL('{alter} {s}.{n} SET SCHEMA {ns}').format(
            alter=alter, s=sqlbuilder.Identifier(schema), n=sqlbuilder.Identifier(new_name),
            ns=sqlbuilder.Identifier(new_schema)))


def _attached(cursor, schema, name):
    """
    Índices (también los de las restricciones: clave primaria, unique) y secuencias propias
    de schema.name, que ALTER TABLE ... SET SCHEMA mueve con ella: [(relkind, esquema, nombre)].
    """
    cursor.execute("""
        WITH target AS (
            SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND c.relname = %s
        )
        SELECT ic.relkind, inn.nspname, ic.relname
          FROM pg_index x
          JOIN pg_class ic ON ic.oid = x.indexrelid
          JOIN pg_namespace inn ON inn.oid = ic.relnamespace
         WHERE x.indrelid = (SELECT oid FROM target)
        UNION
        SELECT s.relkind, sn.nspname, s.relname
          FROM pg_depend d
          JOIN pg_class s ON s.oid = d.objid
          JOIN pg_namespace sn ON sn.oid = s.relnamespace
         WHERE d.classid = 'pg_class'::regclass AND d.refclassid = 'pg_class'::regclass
           AND d.refobjid = (SELECT oid FROM target) AND s.relkind = 'S' AND d.deptype IN ('a', 'i')
        ORDER BY 3""", [schema, name])
    return cursor.fetchall()


def _rename_relation(cursor, relkind, schema, name, new_name):
    alter = 'ALTER SEQUENCE' if relkind == 'S' else 'ALTER INDEX'
    cursor.execute(sqlbuilder.SQL('{alter} {s}.{n} RENAME TO {nn}').format(
        alter=sqlbuilder.SQL(alter), s=sqlbuilder.Identifier(schema), n=sqlbuilder.Identifier(name),
        nn=sqlbuilder.Identifier(new_name)))


def _rename_attached(cursor, schema, name, trash_name, taken):
    """
    Antes de mover schema.name a la papelera da a sus índices y secuencias nombres derivados
    de trash_name: con su nombre original chocarían con los de una tabla igual de otro
    esquema que ya esté en la papelera. Devuelve [[nombre original, nombre nuevo], ...].
    taken: nombres ya usados en esta operación.
    """
    renamed = []
    n = 0
    for relkind, obj_schema, obj_name in _attached(cursor, schema, name):
        while True:
            n += 1
            candidate = _short_identifier(trash_name, '__%d' % n)
            if (candidate not in taken and not _exists(cursor, TRASH_SCHEMA, candidate)
                    and not _exists(cursor, obj_schema, candidate)):
                break
        _rename_relation(cursor, relkind, obj_schema, obj_name, candidate)
        taken.add(candidate)
        renamed.append([obj_name, candidate])
    return renamed


def _restore_attached_names(cursor, schema, name, renamed):
    """Al restaurar schema.name, sus índices y secuencias recuperan el nombre original (si
    está libre; si no, se quedan con el de la papelera, que funciona igual)."""
    original = {new: old for old, new in renamed}
    for relkind, obj_schema, obj_name in _attached(cursor, schema, name):
        old = original.get(obj_name)
        if old and not _exists(cursor, obj_schema, old):
            _rename_relation(cursor, relkind, obj_schema, obj_name, old)


def _free_trash_name(cursor, schema, base, suffix, also_free_in):
    """Nombre en la papelera que no exista ni allí ni en el esquema de origen."""
    from gvsigol_services.models import TrashedResource
    n = 0
    while True:
        candidate = _short_identifier(base, suffix if n == 0 else '%s_%d' % (suffix, n))
        if (not _exists(cursor, TRASH_SCHEMA, candidate) and not _exists(cursor, also_free_in, candidate)
                and not TrashedResource.objects.filter(
                    Q(trash_name=candidate) | Q(history_trash_name=candidate)).exists()):
            return candidate
        n += 1


def _begin(cursor):
    cursor.execute('BEGIN')
    cursor.execute(sqlbuilder.SQL('SET LOCAL lock_timeout = {}').format(sqlbuilder.Literal(LOCK_TIMEOUT)))


def trash_resource(datastore, name, user, layer_title=None, permission_checked=False):
    """
    Mueve la tabla o vista ``name`` del almacén a la papelera. Devuelve el TrashedResource
    creado o lanza TrashError (no se ha cambiado nada). permission_checked: quien llama ya
    ha comprobado que el usuario puede hacerlo (borrado de capa); si no, solo el superusuario.
    """
    from gvsigol_services.models import TrashedResource
    if not permission_checked and not can_manage_trash(user):
        raise TrashError(_('You are not allowed to remove resources from this datastore.'))
    schema = datastore.get_schema_name()
    stamp = timezone.now().strftime('%Y%m%d%H%M%S')
    i, _params = datastore.get_db_connection()
    with i as conn:
        cursor = conn.cursor
        _begin(cursor)
        try:
            kind = check_resource(cursor, datastore, name)
            cursor.execute(sqlbuilder.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(
                sqlbuilder.Identifier(TRASH_SCHEMA)))
            trash_name = _free_trash_name(cursor, schema, '%s__%s' % (schema, name), '__' + stamp, schema)
            taken = {trash_name}
            renamed = _rename_attached(cursor, schema, name, trash_name, taken)
            _move(cursor, kind, schema, name, TRASH_SCHEMA, trash_name)

            history_trash_name = None
            h_schema, h_name = _history_table(schema, name)
            if _exists(cursor, h_schema, h_name):
                history_trash_name = _free_trash_name(cursor, h_schema, 'h__%s__%s' % (schema, name),
                                                      '__' + stamp, h_schema)
                taken.add(history_trash_name)
                renamed += _rename_attached(cursor, h_schema, h_name, history_trash_name, taken)
                _move(cursor, 'table', h_schema, h_name, TRASH_SCHEMA, history_trash_name)

            record = TrashedResource.objects.create(
                datastore=datastore, schema=schema, name=name, kind=kind, trash_name=trash_name,
                history_trash_name=history_trash_name, layer_title=layer_title,
                trashed_by=getattr(user, 'username', '') or '',
                renamed_objects=json.dumps(renamed) if renamed else None)
        except TrashError:
            cursor.execute('ROLLBACK')
            raise
        except Exception as e:
            cursor.execute('ROLLBACK')
            logger.exception('db_trash: error moving %s.%s to the trash', schema, name)
            raise TrashError(_('"{name}" could not be moved to the trash: {error}').format(name=name, error=e))
        try:
            cursor.execute('COMMIT')
        except Exception as e:
            record.delete()
            logger.exception('db_trash: error committing the move of %s.%s', schema, name)
            raise TrashError(_('"{name}" could not be moved to the trash: {error}').format(name=name, error=e))
    logger.info('db_trash: %s.%s moved to %s.%s by %s', schema, name, TRASH_SCHEMA, trash_name, record.trashed_by)
    return record


def restore(record, user):
    """Devuelve el recurso de la papelera a su esquema y nombre originales."""
    datastore = record.datastore
    if not can_manage_trash(user):
        raise TrashError(_('You are not allowed to manage the trash of this datastore.'))
    i, _params = datastore.get_db_connection()
    with i as conn:
        cursor = conn.cursor
        _begin(cursor)
        try:
            if not _exists(cursor, TRASH_SCHEMA, record.trash_name):
                raise TrashError(_('"{name}" is no longer in the trash.').format(name=record.name))
            if _exists(cursor, record.schema, record.name):
                raise TrashError(_('"{name}" cannot be restored: there is already a table or view with that name.').format(
                    name=record.name))
            renamed = json.loads(record.renamed_objects) if record.renamed_objects else []
            _move(cursor, record.kind, TRASH_SCHEMA, record.trash_name, record.schema, record.name)
            if renamed:
                _restore_attached_names(cursor, record.schema, record.name, renamed)
            if record.history_trash_name and _exists(cursor, TRASH_SCHEMA, record.history_trash_name):
                h_schema, h_name = _history_table(record.schema, record.name)
                if _exists(cursor, h_schema, h_name):
                    raise TrashError(_('"{name}" cannot be restored: its change history table already exists.').format(
                        name=record.name))
                _move(cursor, 'table', TRASH_SCHEMA, record.history_trash_name, h_schema, h_name)
                if renamed:
                    _restore_attached_names(cursor, h_schema, h_name, renamed)
            cursor.execute('COMMIT')
        except TrashError:
            cursor.execute('ROLLBACK')
            raise
        except Exception as e:
            cursor.execute('ROLLBACK')
            logger.exception('db_trash: error restoring %s', record.trash_name)
            raise TrashError(_('"{name}" could not be restored: {error}').format(name=record.name, error=e))
    logger.info('db_trash: %s.%s restored from %s by %s', record.schema, record.name, record.trash_name,
                getattr(user, 'username', ''))
    record.delete()


def retention_days():
    try:
        return max(1, int(getattr(settings, 'DB_TRASH_RETENTION_DAYS', DEFAULT_RETENTION_DAYS)))
    except (TypeError, ValueError):
        return DEFAULT_RETENTION_DAYS


def expires_at(record):
    """Cuándo se eliminará automáticamente el recurso de la papelera."""
    return record.trashed_at + datetime.timedelta(days=retention_days())


def purge(record, user, system=False):
    """
    Elimina definitivamente el recurso de la papelera (y su tabla de histórico).
    system=True: la limpieza automática de la papelera (sin usuario).
    """
    datastore = record.datastore
    if not system and not can_manage_trash(user):
        raise TrashError(_('You are not allowed to manage the trash of this datastore.'))
    i, _params = datastore.get_db_connection()
    with i as conn:
        cursor = conn.cursor
        _begin(cursor)
        try:
            for kind, name in ((record.kind, record.trash_name), ('table', record.history_trash_name)):
                if name:
                    cursor.execute(sqlbuilder.SQL('{drop} IF EXISTS {s}.{n}').format(
                        drop=sqlbuilder.SQL(_DROP[kind]), s=sqlbuilder.Identifier(TRASH_SCHEMA),
                        n=sqlbuilder.Identifier(name)))
            cursor.execute('COMMIT')
        except Exception as e:
            cursor.execute('ROLLBACK')
            logger.exception('db_trash: error purging %s', record.trash_name)
            raise TrashError(_('"{name}" could not be deleted: {error}').format(name=record.name, error=e))
    logger.info('db_trash: %s (%s.%s) purged by %s', record.trash_name, record.schema, record.name,
                'system' if system else getattr(user, 'username', ''))
    record.delete()


def purge_expired():
    """Elimina lo que lleva más de retention_days() en la papelera. Devuelve (eliminados, errores)."""
    from gvsigol_services.models import TrashedResource
    cutoff = timezone.now() - datetime.timedelta(days=retention_days())
    purged = failed = 0
    for record in TrashedResource.objects.filter(trashed_at__lt=cutoff).select_related('datastore'):
        try:
            purge(record, None, system=True)
            purged += 1
        except Exception:
            failed += 1
            logger.exception('db_trash: cannot purge expired %s', record.trash_name)
    return purged, failed


# ---------------------------------------------------------------------------
# Listados
# ---------------------------------------------------------------------------

def resource_stats(datastore, schema, names):
    """
    {nombre: {'kind', 'rows', 'size'}} de las tablas o vistas indicadas del esquema: tipo,
    filas aproximadas (estadísticas de PostgreSQL, sin recorrer la tabla) y tamaño en disco.
    Si la base de datos no responde devuelve {} (la página se muestra igual, sin esos datos).
    """
    names = list(names)
    if not names:
        return {}
    try:
        i, _params = datastore.get_db_connection()
        with i as conn:
            conn.cursor.execute(
                'SELECT c.relname, c.relkind, c.reltuples::bigint, pg_total_relation_size(c.oid) '
                'FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace '
                'WHERE n.nspname = %s AND c.relname = ANY(%s)', [schema, names])
            rows = conn.cursor.fetchall()
    except Exception:
        logger.exception('db_trash: cannot read the stats of schema %s', schema)
        return {}
    stats = {}
    for name, relkind, tuples, size in rows:
        kind = _RELKINDS.get(relkind, 'table')
        stats[name] = {'kind': kind, 'rows': tuples if (kind != 'view' and tuples >= 0) else None,
                       'size': size if kind != 'view' else None}
    return stats


def unpublished_resources(datastore):
    """
    Recursos del almacén sin publicar: los mismos que se ofrecen al publicar una capa
    (lista «available» de GeoServer), sin los que usa alguna capa de gvSIG Online ni las
    vistas SQL. Devuelve None si GeoServer no los puede listar.
    """
    from gvsigol_services import geographic_servers
    from gvsigol_services.models import Layer, SqlView
    gs = geographic_servers.get_instance().get_server_by_id(datastore.workspace.server.id)
    resources = gs.getResources(datastore.workspace, datastore, 'available')
    if resources is None:
        return None
    siblings = same_schema_datastores(datastore)
    used = set()
    for name, source in Layer.objects.filter(datastore__in=siblings).values_list('name', 'source_name'):
        used.add(source or name)
    used.update(SqlView.objects.filter(datastore__in=siblings).values_list('name', flat=True))
    return sorted(r for r in resources if r not in used and r.lower() not in INTERNAL_TABLES)


def is_unpublished(datastore, name):
    resources = unpublished_resources(datastore)
    if resources is None:
        raise TrashError(_('The resources of the datastore could not be read from GeoServer.'))
    return name in resources
