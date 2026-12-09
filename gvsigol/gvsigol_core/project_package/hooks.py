# -*- coding: utf-8 -*-
"""Enganches de plugins para exportar e importar proyectos.

Cada plugin (o app de proyecto) que guarde datos ligados a un proyecto o a sus
capas puede declararlos en un módulo ``<paquete>.project_package_hooks`` con:

    KEY = 'viewer3d'          # identificador estable en el paquete
    VERSION = 1               # versión del formato de sus datos
    LABEL = 'Visor 3D'        # nombre para avisos (opcional)
    LAYER_TYPES = ('3DTILES',)  # tipos de capa propios (opcional)

    def export_layer(layer, ctx): ...      -> dict | None
    def export_project(project, ctx): ...  -> dict | None
    def check_layer(data, layer_entry, ctx): ...  -> None | motivo para no crearla
    def import_layer(data, layer, ctx): ...
    def import_project(data, project, ctx): ...

Todas las funciones son opcionales. El core:
- guarda lo exportado en ``layer_entry['plugins'][KEY]`` y
  ``snapshot['plugins'][KEY]``, y declara en el manifiesto
  (``capabilities_required['plugins']``) qué plugins aportan datos;
- al importar, llama a import_layer solo para capas creadas por la importación
  (nunca a las reutilizadas) y a import_project al final;
- no crea capas de un tipo propio de un plugin que falte en el destino o cuyo
  check_layer dé un motivo (quedarían rotas): las omite con un aviso;
- si un enganche falla, deshace solo lo que creó ese enganche (registro de la
  importación) y sigue con un aviso: los datos de un plugin nunca hacen fallar
  la importación del proyecto.

Los objetos que cree un enganche deben anotarse con ``ctx.created(obj)`` para
que se borren si la importación entera se deshace.
"""
import importlib
import importlib.util
import logging

from django.utils.translation import gettext as _

LOG = logging.getLogger('gvsigol')

HOOK_MODULE = 'project_package_hooks'
_PREFIXES = ('gvsigol_plugin_', 'gvsigol_app_')
_cache = None


class PluginHook:
    def __init__(self, module):
        self.module = module
        self.key = str(getattr(module, 'KEY'))
        self.version = int(getattr(module, 'VERSION', 1) or 1)
        self.label = str(getattr(module, 'LABEL', '') or self.key)
        self.layer_types = tuple(getattr(module, 'LAYER_TYPES', ()) or ())

    def fn(self, name):
        f = getattr(self.module, name, None)
        return f if callable(f) else None


def get_hooks(refresh=False):
    """Enganches de las apps instaladas: {KEY: PluginHook}."""
    global _cache
    if _cache is not None and not refresh:
        return _cache
    from django.apps import apps

    found = {}
    for cfg in apps.get_app_configs():
        if not cfg.name.startswith(_PREFIXES):
            continue
        mod_name = '%s.%s' % (cfg.name, HOOK_MODULE)
        try:
            if importlib.util.find_spec(mod_name) is None:
                continue
            module = importlib.import_module(mod_name)
            hook = PluginHook(module)
        except Exception:
            LOG.warning('Project package: hooks of %s could not be loaded', cfg.name, exc_info=True)
            continue
        if hook.key in found:
            LOG.warning('Project package: duplicated hook key %s (%s)', hook.key, cfg.name)
            continue
        found[hook.key] = hook
    _cache = found
    return found


# ── Exportación ─────────────────────────────────────────────────────────────

class ExportContext:
    def __init__(self, project, layer_export_ids, export_permissions=True):
        self.project = project
        self.layer_export_ids = layer_export_ids
        self.export_permissions = export_permissions
        self.used = {}

    def export_id(self, layer_id):
        """export_id de una capa del proyecto (None si no viaja en el paquete)."""
        return self.layer_export_ids.get(layer_id)

    def mark_used(self, hook):
        self.used[hook.key] = hook

    def capabilities(self):
        return {
            key: {'version': h.version, 'label': h.label, 'layer_types': list(h.layer_types)}
            for key, h in sorted(self.used.items())
        }


def _call_export(hook, name, obj, ctx):
    fn = hook.fn(name)
    if fn is None:
        return None
    try:
        data = fn(obj, ctx)
    except Exception:
        LOG.warning('Project package: %s.%s failed for %s', hook.key, name, obj, exc_info=True)
        return None
    if data:
        ctx.mark_used(hook)
        return data
    return None


def export_layer(layer, ctx):
    out = {}
    for key, hook in get_hooks().items():
        data = _call_export(hook, 'export_layer', layer, ctx)
        if data:
            out[key] = data
    return out


def export_project(project, ctx):
    out = {}
    for key, hook in get_hooks().items():
        data = _call_export(hook, 'export_project', project, ctx)
        if data:
            out[key] = data
    return out


# ── Importación ─────────────────────────────────────────────────────────────

def package_plugins(manifest):
    """Plugins que declara el paquete: {KEY: {'version', 'label', 'layer_types'}}."""
    caps = (manifest or {}).get('capabilities_required') or {}
    plugins = caps.get('plugins') if isinstance(caps, dict) else None
    return plugins if isinstance(plugins, dict) else {}


def missing_plugins(manifest):
    """Plugins del paquete que no están instalados aquí: [(KEY, label)]."""
    hooks = get_hooks()
    return [
        (key, (info or {}).get('label') or key)
        for key, info in sorted(package_plugins(manifest).items())
        if key not in hooks
    ]


class ImportContext:
    def __init__(self, project, user, username, report, layer_ids=None, source_layer_ids=None,
                 created_layer_ids=None, role_map=None, import_permissions=True, manifest=None):
        self.project = project
        self.user = user
        self.username = username
        self.report = report
        #: export_id -> id de la capa en el destino. Se guarda el mismo diccionario (no una
        #: copia): la importación lo va rellenando mientras crea capas.
        self.layer_ids = layer_ids if layer_ids is not None else {}
        #: id de la capa en el origen -> id en el destino
        self.source_layer_ids = source_layer_ids if source_layer_ids is not None else {}
        self.created_layer_ids = set(created_layer_ids or ())
        self.role_map = role_map or {}
        self.import_permissions = import_permissions
        self._plugins = package_plugins(manifest)
        self._hook = None

    @property
    def is_superuser(self):
        return bool(self.user and self.user.is_superuser)

    def source_version(self, key=None):
        info = self._plugins.get(key or (self._hook.key if self._hook else '')) or {}
        try:
            return int(info.get('version') or 1)
        except (TypeError, ValueError):
            return 1

    def layer_id(self, export_id=None, source_layer_id=None):
        """Id en el destino de una capa del paquete (por export_id o id de origen)."""
        if export_id:
            return self.layer_ids.get(export_id)
        if source_layer_id is not None:
            try:
                return self.source_layer_ids.get(int(source_layer_id))
            except (TypeError, ValueError):
                return None
        return None

    def map_role(self, name):
        """Rol del destino para un rol del paquete (None: descartado o sin permisos)."""
        from gvsigol_core.project_package.identity import ROLE_DISCARD

        if not self.import_permissions or not name:
            return None
        dst = self.role_map.get(str(name), str(name))
        if dst == ROLE_DISCARD or not dst:
            return None
        return dst

    def created(self, obj):
        """Anota un objeto creado para borrarlo si la importación se deshace."""
        from gvsigol_core.project_package.ledger import record

        record('object', model=obj._meta.label, pk=obj.pk)
        return obj

    def warn(self, message, **extra):
        label = self._hook.label if self._hook else ''
        entry = {'plugin': self._hook.key if self._hook else '', 'message': message}
        entry.update(extra)
        self.report.append({'plugin_warning': entry})
        if label:
            LOG.info('Project package import (%s): %s', label, message)


def layer_blocker(layer_entry, ctx):
    """Motivo para no crear una capa de un tipo propio de un plugin (None: se crea)."""
    lt = layer_entry.get('layer_type')
    if not lt:
        return None
    hooks = get_hooks()
    for hook in hooks.values():
        if lt not in hook.layer_types:
            continue
        check = hook.fn('check_layer')
        if check is None:
            return None
        data = (layer_entry.get('plugins') or {}).get(hook.key)
        ctx._hook = hook
        try:
            return check(data, layer_entry, ctx)
        except Exception as ex:
            LOG.warning('Project package: %s.check_layer failed', hook.key, exc_info=True)
            return str(ex) or ex.__class__.__name__
        finally:
            ctx._hook = None
    for key, info in ctx._plugins.items():
        if key not in hooks and lt in ((info or {}).get('layer_types') or []):
            return _('The plugin "%(plugin)s" is not installed on this server.') % {
                'plugin': (info or {}).get('label') or key,
            }
    return None


def _run_import(hook, name, data, target, ctx):
    from gvsigol_core.project_package.ledger import current

    fn = hook.fn(name)
    if fn is None:
        return
    ledger = current()
    mark = ledger.mark() if ledger else None
    ctx._hook = hook
    try:
        fn(data, target, ctx)
    except Exception as ex:
        LOG.warning('Project package: %s.%s failed', hook.key, name, exc_info=True)
        undo_errors = ledger.rollback(to=mark) if ledger else []
        ctx.report.append({'plugin_warning': {
            'plugin': hook.key,
            'message': _('The data of "%(plugin)s" could not be imported for %(target)s: %(error)s') % {
                'plugin': hook.label, 'target': target, 'error': ex,
            },
            'rollback_errors': undo_errors,
        }})
    finally:
        ctx._hook = None


def import_all(snapshot, project, ctx):
    """Aplica los datos de plugins del paquete: capas creadas y proyecto."""
    from gvsigol_services.models import Layer

    hooks = get_hooks()
    skipped = {}
    for group in snapshot.get('layer_groups') or []:
        for entry in group.get('layers') or []:
            pdata = entry.get('plugins') or {}
            if not isinstance(pdata, dict) or not pdata:
                continue
            lid = ctx.layer_ids.get(entry.get('export_id'))
            if not lid or lid not in ctx.created_layer_ids:
                continue
            lyr = None
            for key, data in pdata.items():
                hook = hooks.get(key)
                if hook is None:
                    skipped[key] = skipped.get(key, 0) + 1
                    continue
                if lyr is None:
                    lyr = Layer.objects.filter(id=lid).first()
                    if lyr is None:
                        break
                _run_import(hook, 'import_layer', data, lyr, ctx)
    project_data = snapshot.get('plugins') or {}
    if isinstance(project_data, dict):
        for key, data in project_data.items():
            hook = hooks.get(key)
            if hook is None:
                skipped[key] = skipped.get(key, 0) + 1
                continue
            _run_import(hook, 'import_project', data, project, ctx)
    plugins = ctx._plugins
    for key in sorted(skipped):
        ctx.report.append({'plugin_warning': {
            'plugin': key,
            'message': _('The package has data of the plugin "%(plugin)s", which is not installed '
                         'on this server: it was not imported.') % {
                'plugin': (plugins.get(key) or {}).get('label') or key,
            },
        }})
