# -*- coding: utf-8 -*-
"""Registro de todo lo que crea una importación, para deshacerlo si falla.

La importación toca la BD de Django, PostGIS, GeoServer y el disco, así que no
cabe en una transacción. En su lugar, cada punto que crea algo lo anota aquí
(record) y, si la importación falla o se cancela, se deshace en orden inverso
(rollback). Solo se anota lo que crea la importación; lo que reutiliza del
destino (almacenes, grupos, bibliotecas, tablas de modelo...) nunca se borra.

Con el modo «continuar si falla una capa», cada capa toma una marca (mark) y,
si falla, se deshace solo lo creado desde esa marca.

El registro activo se guarda en un ContextVar: las funciones de importación
llaman a record() sin recibirlo como parámetro y, fuera de una importación,
record() no hace nada.
"""
import logging
import os

from gvsigol_core.project_package._compat import ContextVar

LOG = logging.getLogger('gvsigol')

_current = ContextVar('project_package_import_ledger', default=None)


class ImportCancelled(Exception):
    """El usuario ha cancelado la importación desde el registro de actividad."""


def record(kind, **data):
    """Anota un objeto creado por la importación en curso (si la hay)."""
    ledger = _current.get()
    if ledger is not None:
        ledger.add(kind, **data)


def current():
    return _current.get()


class ImportLedger:
    def __init__(self, server_id=None):
        self.server_id = server_id
        self.entries = []
        self._token = None

    # ── uso como contexto ────────────────────────────────────────────────
    def __enter__(self):
        self._token = _current.set(self)
        return self

    def __exit__(self, *exc):
        if self._token is not None:
            _current.reset(self._token)
            self._token = None
        return False

    # ── registro ─────────────────────────────────────────────────────────
    def add(self, kind, **data):
        self.entries.append((kind, data))

    def mark(self):
        return len(self.entries)

    def kinds_since(self, mark):
        return {kind for kind, _data in self.entries[mark:]}

    def summary(self, since=0):
        counts = {}
        for kind, _data in self.entries[since:]:
            counts[kind] = counts.get(kind, 0) + 1
        return counts

    # ── deshacer ─────────────────────────────────────────────────────────
    def rollback(self, to=0, keep_kinds=(), only_kinds=None):
        """Deshace en orden inverso lo creado desde la marca *to*.

        keep_kinds: tipos que no se deshacen y siguen en el registro (p. ej.
        workspaces y almacenes al deshacer una sola capa: otras capas los
        tienen en caché y los reutilizan).
        only_kinds: si se indica, solo se deshacen esos tipos (el resto se
        conserva en el registro).
        Nunca lanza: cada paso se intenta por separado y los fallos se
        devuelven (lista de textos) para el informe.
        """
        errors = []
        touched_groups = set()
        tail = self.entries[to:]
        del self.entries[to:]
        pending = []
        for kind, data in tail:
            if kind in keep_kinds or (only_kinds is not None and kind not in only_kinds):
                self.entries.append((kind, data))
            else:
                pending.append((kind, data))
        gs = self._geoserver()
        for kind, data in reversed(pending):
            handler = getattr(self, '_undo_%s' % kind, None)
            if handler is None:
                errors.append('no_undo_handler:%s' % kind)
                continue
            try:
                handler(gs, touched_groups=touched_groups, **data)
            except Exception as ex:
                LOG.warning('Package import rollback: could not undo %s %s: %s', kind, data, ex, exc_info=True)
                errors.append('%s %s: %s' % (kind, data, ex))
        # Los grupos de GeoServer que conservan capas se republican sin las borradas.
        if gs is not None and touched_groups:
            from gvsigol_services.models import Layer, LayerGroup

            # Sin capas no se publica (GeoServer rechaza un grupo vacío).
            groups_with_layers = Layer.objects.filter(layer_group_id__in=touched_groups).values('layer_group_id')
            for lg in LayerGroup.objects.filter(id__in=groups_with_layers):
                try:
                    gs.createOrUpdateGeoserverLayerGroup(lg)
                except Exception as ex:
                    errors.append('layergroup_refresh %s: %s' % (lg.name, ex))
        if gs is not None and pending:
            try:
                gs.reload_nodes()
            except Exception:
                LOG.warning('Package import rollback: reload_nodes failed', exc_info=True)
        return errors

    def _geoserver(self):
        if not self.server_id:
            return None
        try:
            from gvsigol_services import geographic_servers

            return geographic_servers.get_instance().get_server_by_id(self.server_id)
        except Exception:
            LOG.warning('Package import rollback: GeoServer not available', exc_info=True)
            return None

    # Cada _undo_<tipo> recibe los datos anotados con record('<tipo>', ...).

    def _undo_object(self, gs, model, pk, touched_groups=None):
        """Objeto de un modelo creado por un enganche de plugin (hooks.py)."""
        from django.apps import apps

        apps.get_model(model).objects.filter(pk=pk).delete()

    def _undo_file(self, gs, path, touched_groups=None):
        if path and os.path.isfile(path):
            os.remove(path)

    def _undo_dir(self, gs, path, touched_groups=None):
        # Solo si quedó vacía: puede contener ficheros de otros.
        if path and os.path.isdir(path) and not os.listdir(path):
            os.rmdir(path)

    def _undo_role(self, gs, name, touched_groups=None):
        from gvsigol_auth.models import Role

        Role.objects.filter(name=name, users__isnull=True).delete()

    def _undo_library(self, gs, id, touched_groups=None):
        delete_library_records(id)

    def _undo_calculated_field(self, gs, id, touched_groups=None):
        from gvsigol_services.models import Trigger

        trigger = Trigger.objects.filter(id=id).select_related('procedure', 'layer').first()
        if trigger is None:
            return
        try:
            trigger.drop()
        finally:
            trigger.delete()

    def _undo_connection_trigger(self, gs, id, touched_groups=None):
        from gvsigol_services.models import LayerConnectionTrigger

        link = LayerConnectionTrigger.objects.filter(id=id).select_related('trigger', 'layer').first()
        if link is None:
            return
        try:
            link.uninstall()
        finally:
            link.delete()

    def _undo_enumeration(self, gs, id, touched_groups=None):
        from gvsigol_services.models import Enumeration

        Enumeration.objects.filter(id=id).delete()

    def _undo_project(self, gs, id, touched_groups=None):
        from gvsigol_core.models import Project, SharedView
        from gvsigol_services.models import Category, Marker

        Marker.objects.filter(idProj=id).delete()
        Category.objects.filter(project_id=id).delete()
        SharedView.objects.filter(project_id=id).delete()
        project = Project.objects.filter(id=id).first()
        if project is None:
            return
        for field in (project.logo, project.image):
            try:
                if field and os.path.isfile(field.path):
                    os.remove(field.path)
            except Exception:
                pass
        project.delete()

    def _undo_layergroup(self, gs, id, touched_groups=None):
        from gvsigol_services.models import Layer, LayerGroup

        lg = LayerGroup.objects.filter(id=id).first()
        if lg is None:
            return
        if touched_groups is not None:
            touched_groups.discard(id)
        if Layer.objects.filter(layer_group_id=id).exists():
            # Contiene capas que no ha creado esta importación: se conserva.
            raise RuntimeError('layer group %s still has layers; kept' % lg.name)
        if gs is not None:
            try:
                gs.deleteGeoserverLayerGroup(lg)
            except Exception:
                LOG.warning('rollback: GeoServer layer group %s not deleted', lg.name, exc_info=True)
        lg.delete()

    def _undo_layer(self, gs, id, touched_groups=None):
        from gvsigol_core import utils as core_utils
        from gvsigol_services import signals
        from gvsigol_services.models import Layer

        lyr = Layer.objects.filter(id=id).select_related('datastore__workspace', 'layer_group').first()
        if lyr is None:
            return
        if gs is not None:
            # GeoServer no borra una capa que esté en un grupo: como en el borrado
            # normal (layer_delete), se quita antes el grupo y al final se vuelve a
            # publicar con las capas que le queden (touched_groups).
            if lyr.layer_group_id and lyr.layer_group.name != '__default__':
                try:
                    gs.deleteGeoserverLayerGroup(lyr.layer_group)
                except Exception:
                    LOG.warning('rollback: GeoServer layer group %s not removed', lyr.layer_group.name, exc_info=True)
            if lyr.datastore_id and not lyr.external:
                gs.deleteResource(lyr.datastore.workspace, lyr.datastore, lyr)
            gs.deleteLayerStyles(lyr)
        try:
            signals.layer_deleted.send(sender=None, layer=lyr)
        except Exception:
            LOG.warning('rollback: layer_deleted signal failed for %s', lyr.name, exc_info=True)
        try:
            if lyr.thumbnail and 'no_thumbnail' not in lyr.thumbnail.name and os.path.isfile(lyr.thumbnail.path):
                os.remove(lyr.thumbnail.path)
        except Exception:
            pass
        group_id = lyr.layer_group_id
        Layer.objects.filter(id=id).delete()
        if gs is not None:
            try:
                gs.deleteLayerRules(lyr)
            except Exception:
                LOG.warning('rollback: layer rules of %s not deleted', lyr.name, exc_info=True)
        try:
            core_utils.toc_remove_layer(lyr)
        except Exception:
            pass
        if touched_groups is not None and group_id:
            touched_groups.add(group_id)

    def _undo_gs_resource(self, gs, workspace, store, name, touched_groups=None):
        """Feature type o cobertura publicada en GeoServer sin fila Layer (fallo a medias)."""
        if gs is None:
            return
        catalog = gs.getGsconfig()
        resource = catalog.get_resource(name, store, workspace)
        if resource is not None:
            catalog.delete(resource, None, True)

    def _undo_table(self, gs, datastore_id, schema, table, touched_groups=None):
        self._drop_relation(datastore_id, schema, table, 'TABLE')

    def _undo_view(self, gs, datastore_id, schema, view, touched_groups=None):
        self._drop_relation(datastore_id, schema, view, 'VIEW')

    def _drop_relation(self, datastore_id, schema, name, kind):
        from psycopg2 import sql as pgsql
        from gvsigol_services.models import Datastore

        ds = Datastore.objects.filter(id=datastore_id).first()
        if ds is None:
            raise RuntimeError('datastore %s not found to drop %s.%s' % (datastore_id, schema, name))
        intro = None
        try:
            intro, _params = ds.get_db_connection()
            # Sin CASCADE: si algo del destino depende de ella, no se borra.
            intro.cursor.execute(
                pgsql.SQL('DROP {} IF EXISTS {}.{}').format(
                    pgsql.SQL(kind), pgsql.Identifier(schema), pgsql.Identifier(name)
                )
            )
            intro.cursor.connection.commit()
            if kind == 'VIEW':
                # La importación de vistas añade su fila en <esquema>.gt_pk_metadata.
                try:
                    intro.cursor.execute(
                        pgsql.SQL('DELETE FROM {}.gt_pk_metadata WHERE table_schema = %s AND table_name = %s')
                        .format(pgsql.Identifier(schema)),
                        [schema, name],
                    )
                    intro.cursor.connection.commit()
                except Exception:
                    intro.cursor.connection.rollback()
        finally:
            if intro:
                try:
                    intro.close()
                except Exception:
                    pass

    def _undo_datastore(self, gs, id, touched_groups=None):
        from gvsigol_services import utils as services_utils
        from gvsigol_services.models import Datastore, Layer

        ds = Datastore.objects.filter(id=id).select_related('workspace').first()
        if ds is None:
            return
        if Layer.objects.filter(datastore_id=id).exists():
            raise RuntimeError('datastore %s still has layers; kept' % ds.name)
        if gs is not None:
            # Sin borrar el esquema: puede tener tablas que no son de la importación.
            gs.deleteDatastore(ds.workspace, ds, delete_schema=False)
        services_utils.delete_datastore_elements(ds, gs=gs)

    def _undo_workspace(self, gs, id, touched_groups=None):
        from gvsigol_services import utils as services_utils
        from gvsigol_services.models import Datastore, Workspace

        ws = Workspace.objects.filter(id=id).select_related('server').first()
        if ws is None:
            return
        if Datastore.objects.filter(workspace=ws).exists():
            raise RuntimeError('workspace %s still has datastores; kept' % ws.name)
        services_utils._workspace_delete(ws, delete_data=False)


def delete_library_records(library_id):
    """Borra una biblioteca creada por la importación, con sus símbolos.

    Igual que library_delete (simbología): estilos en GeoServer (servidor por
    defecto, donde los crea upload_library), simbolizadores, reglas y estilos.
    No toca la carpeta: sus ficheros se anotan aparte (file/dir) y solo se
    borran los que añadió la importación.
    """
    from gvsigol_symbology.models import Library, LibraryRule, Rule, Style, Symbolizer

    lib = Library.objects.filter(id=library_id).first()
    if lib is None:
        return
    rule_ids = list(LibraryRule.objects.filter(library=lib).values_list('rule_id', flat=True))
    style_ids = list(Rule.objects.filter(id__in=rule_ids).values_list('style_id', flat=True))
    style_names = list(Style.objects.filter(id__in=style_ids).values_list('name', flat=True))
    gs = None
    if style_names:
        try:
            from gvsigol_services import geographic_servers

            gs = geographic_servers.get_instance().get_default_server()
        except Exception:
            LOG.warning('Package import rollback: default GeoServer not available', exc_info=True)
    for name in style_names:
        if gs is None:
            break
        try:
            gs.deleteStyle(name)
        except Exception as ex:
            LOG.warning('Package import rollback: could not delete library style %s: %s', name, ex)
    LibraryRule.objects.filter(library=lib).delete()
    Symbolizer.objects.filter(rule_id__in=rule_ids).delete()
    Rule.objects.filter(id__in=rule_ids).delete()
    # Solo estilos propios de la biblioteca (no asociados a ninguna capa).
    Style.objects.filter(id__in=style_ids, stylelayer__isnull=True).delete()
    lib.delete()
    if gs is not None:
        try:
            gs.reload_nodes()
        except Exception:
            LOG.warning('Package import rollback: reload_nodes failed', exc_info=True)
