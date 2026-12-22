"""Versiones de los procesos ETL.

Cada guardado del canvas de un proceso deja una versión (ETLworkspaceVersion) con su autor y su fecha. Se
conservan las ETL_WORKSPACE_VERSIONS_KEEP más recientes de cada proceso. Restaurar una versión crea otra
nueva con su contenido: nunca se borra nada al restaurar.

Los procesos guardados antes de que existieran las versiones no tienen ninguna: la primera vez que se
guardan (o que se abre su lista de versiones) se anota lo que había como versión «inicial», para que ese
primer cambio también se pueda deshacer.

Las concatenaciones no tienen canvas (son una lista de procesos) y no llevan versiones.
"""
import json
import logging

from django.db import transaction
from django.utils import timezone

from .settings import ETL_WORKSPACE_VERSIONS_KEEP

logger = logging.getLogger('gvsigol')

CONNECTION_TYPE = 'draw2d.Connection'
# Claves de los parámetros que no son configuración del usuario: el editor las recalcula solo
IGNORED_PARAMS = ('schema', 'schema-old', 'schemaold', 'id', 'id_ws')
MAX_VALUE_TEXT = 200


def _models():
    from .models import ETLworkspaceVersion
    return ETLworkspaceVersion


def _parse(text):
    """Lista de elementos del canvas; un JSON roto o vacío es un canvas vacío."""
    try:
        data = json.loads(text) if isinstance(text, str) else (text or [])
    except (TypeError, ValueError):
        return []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def _same_content(a, b):
    return _parse(a) == _parse(b)


def latest(ws):
    ETLworkspaceVersion = _models()
    return ETLworkspaceVersion.objects.filter(etl_ws=ws).order_by('-number').first()


def _create(ws, workspace, author, origin, restored_from=None, name=None, description=None, when=None):
    ETLworkspaceVersion = _models()
    last = ETLworkspaceVersion.objects.select_for_update().filter(etl_ws=ws).order_by('-number').first()
    version = ETLworkspaceVersion.objects.create(
        etl_ws=ws,
        number=(last.number + 1) if last else 1,
        name=(name if name is not None else ws.name or '')[:250],
        description=(description if description is not None else ws.description),
        workspace=workspace or '[]',
        author=(author or '')[:150],
        origin=origin,
        restored_from=restored_from,
        created_at=when or timezone.now(),
    )
    prune(ws)
    return version


@transaction.atomic
def ensure_baseline(ws):
    """Si el proceso aún no tiene versiones, anota lo que tiene guardado como versión inicial."""
    if ws is None or ws.pk is None or ws.concat:
        return None
    ETLworkspaceVersion = _models()
    if ETLworkspaceVersion.objects.filter(etl_ws=ws).exists():
        return None
    from .models import ETLworkspaces
    stored = ETLworkspaces.objects.filter(pk=ws.pk).values('workspace', 'name', 'description', 'username').first()
    if not stored:
        return None
    return _create(ws, stored['workspace'], stored['username'], ETLworkspaceVersion.ORIGIN_INITIAL,
                   name=stored['name'], description=stored['description'])


@transaction.atomic
def record(ws, author, origin=None, restored_from=None):
    """Anota el contenido actual del proceso como versión nueva, salvo que sea igual que la última."""
    if ws is None or ws.pk is None or ws.concat:
        return None
    ETLworkspaceVersion = _models()
    origin = origin or ETLworkspaceVersion.ORIGIN_SAVE
    last = latest(ws)
    if (last is not None and origin != ETLworkspaceVersion.ORIGIN_RESTORE
            and (_same_content(last.workspace, ws.workspace) or diff(last.workspace, ws.workspace)['identical'])
            and last.name == ws.name and (last.description or '') == (ws.description or '')):
        return None
    return _create(ws, ws.workspace, author, origin, restored_from=restored_from)


def safe_record(ws, author, origin=None):
    """Como record(), pero un fallo de las versiones nunca impide guardar el proceso."""
    try:
        return record(ws, author, origin=origin)
    except Exception:
        logger.exception('ETL versions: could not record a version of workspace %s', getattr(ws, 'pk', None))
        return None


def safe_baseline(ws):
    try:
        return ensure_baseline(ws)
    except Exception:
        logger.exception('ETL versions: could not record the initial version of workspace %s', getattr(ws, 'pk', None))
        return None


def prune(ws, keep=None):
    ETLworkspaceVersion = _models()
    keep = keep or ETL_WORKSPACE_VERSIONS_KEEP
    old = list(ETLworkspaceVersion.objects.filter(etl_ws=ws).order_by('-number').values_list('pk', flat=True)[keep:])
    if old:
        ETLworkspaceVersion.objects.filter(pk__in=old).delete()


@transaction.atomic
def restore(ws, version, author):
    """Pone en el proceso el canvas de `version` y lo anota como versión nueva. Devuelve esa versión."""
    from .models import ETLworkspaces
    ETLworkspaceVersion = _models()
    ws = ETLworkspaces.objects.select_for_update().get(pk=ws.pk)
    ensure_baseline(ws)
    ws.workspace = version.workspace
    ws.save(update_fields=['workspace'])
    return _create(ws, ws.workspace, author, ETLworkspaceVersion.ORIGIN_RESTORE, restored_from=version.number)


# ---------------------------------------------------------------------------
# Qué ha cambiado entre dos versiones
# ---------------------------------------------------------------------------

def _params(node):
    try:
        params = node['entities'][0]['parameters'][0]
    except (KeyError, IndexError, TypeError):
        return {}
    if not isinstance(params, dict):
        return {}
    return {k: v for k, v in params.items() if k not in IGNORED_PARAMS}


def _value_text(value):
    if value is None or value == '' or value == []:
        return ''
    if isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= MAX_VALUE_TEXT else text[:MAX_VALUE_TEXT - 1] + '…'


def _node_info(node, labels):
    node_type = node.get('type') or ''
    return {
        'id': node_key(node),
        'alias': node.get('alias') or '',
        'name': node.get('name') or '',
        'type': node_type,
        'type_label': labels.get(node_type, node_type) if labels else node_type,
    }


def node_key(node):
    """Identidad estable de un nodo entre versiones.

    El editor da ids nuevos a todos los nodos cada vez que abre un proceso; lo que se conserva es su id
    corto (alias «n3»), que se guarda en el JSON. Los nodos de procesos anteriores al alias usan el id.
    """
    return node.get('alias') or node.get('id')


def _split(items):
    nodes, edges = {}, []
    for item in items:
        if item.get('type') == CONNECTION_TYPE:
            edges.append(item)
        elif node_key(item):
            nodes[node_key(item)] = item
    return nodes, edges


def _owners(nodes):
    """id de nodo y nombre de puerto -> clave estable del nodo (las conexiones guardan uno u otro)."""
    by_id, by_port = {}, {}
    for key, node in nodes.items():
        if node.get('id'):
            by_id[node['id']] = key
        for port in node.get('ports') or []:
            if isinstance(port, dict) and port.get('name'):
                by_port[port['name']] = key
    return by_id, by_port


def _edge_keys(edges, nodes):
    by_id, by_port = _owners(nodes)
    keys = set()
    for edge in edges:
        source = edge.get('source') or {}
        target = edge.get('target') or {}
        src = by_id.get(source.get('node')) or by_port.get(source.get('port'))
        tgt = by_id.get(target.get('node')) or by_port.get(target.get('port'))
        if src and tgt:
            keys.add((src, tgt))
    return keys


def diff(old_text, new_text, labels=None):
    """Diferencias de `old_text` a `new_text` (JSON de canvas).

    Devuelve nodos añadidos, quitados y con parámetros distintos, conexiones añadidas y quitadas, nodos
    renombrados y cuántos nodos solo se han movido de sitio.
    """
    old_nodes, old_edges = _split(_parse(old_text))
    new_nodes, new_edges = _split(_parse(new_text))

    added = [_node_info(new_nodes[i], labels) for i in new_nodes if i not in old_nodes]
    removed = [_node_info(old_nodes[i], labels) for i in old_nodes if i not in new_nodes]
    changed, renamed, moved = [], [], 0
    for node_id, new in new_nodes.items():
        old = old_nodes.get(node_id)
        if old is None:
            continue
        old_p, new_p = _params(old), _params(new)
        params = []
        for key in sorted(set(old_p) | set(new_p)):
            if old_p.get(key) != new_p.get(key) and not (
                    old_p.get(key) in (None, '', []) and new_p.get(key) in (None, '', [])):
                params.append({'key': key, 'old': _value_text(old_p.get(key)), 'new': _value_text(new_p.get(key))})
        if params:
            info = _node_info(new, labels)
            info['params'] = params
            changed.append(info)
        if (old.get('name') or '') != (new.get('name') or ''):
            info = _node_info(new, labels)
            info['old_name'] = old.get('name') or ''
            renamed.append(info)
        if (old.get('x'), old.get('y')) != (new.get('x'), new.get('y')) and not params:
            moved += 1

    all_nodes = dict(old_nodes)
    all_nodes.update(new_nodes)
    old_keys = _edge_keys(old_edges, old_nodes)
    new_keys = _edge_keys(new_edges, new_nodes)

    def edge_info(key):
        return {'from': _node_info(all_nodes[key[0]], labels) if key[0] in all_nodes else {'id': key[0]},
                'to': _node_info(all_nodes[key[1]], labels) if key[1] in all_nodes else {'id': key[1]}}

    connections_added = [edge_info(k) for k in sorted(new_keys - old_keys)]
    connections_removed = [edge_info(k) for k in sorted(old_keys - new_keys)]

    return {
        'added': added,
        'removed': removed,
        'changed': changed,
        'renamed': renamed,
        'moved': moved,
        'connections_added': connections_added,
        'connections_removed': connections_removed,
        'identical': not (added or removed or changed or renamed or moved or connections_added or connections_removed),
    }


def summary(change):
    """Recuento corto de un diff para la lista de versiones."""
    return {
        'added': len(change['added']),
        'removed': len(change['removed']),
        'changed': len(change['changed']) + len(change['renamed']),
        'connections': len(change['connections_added']) + len(change['connections_removed']),
        'moved': change['moved'],
    }


def node_count(text):
    nodes, _ = _split(_parse(text))
    return len(nodes)


def as_dict(version):
    return {
        'number': version.number,
        'name': version.name,
        'author': version.author,
        'created_at': version.created_at.isoformat() if version.created_at else None,
        'origin': version.origin,
        'restored_from': version.restored_from,
        'nodes': node_count(version.workspace),
    }
