# -*- coding: utf-8 -*-
"""Identidad de los objetos del paquete en el servidor de destino.

Un paquete viene de otro entorno: los ids (conexiones, capas, enumeraciones) y
los nombres (roles, bibliotecas, grupos) del origen no significan lo mismo en
el destino. Aquí se decide con qué objeto del destino se corresponde cada cosa
sin usar ids del origen y sin sobrescribir nada existente:

- Roles: mapa explícito elegido en el asistente (mismo nombre, otro rol, crear
  o descartar); los permisos del paquete se reescriben con ese mapa.
- Bibliotecas de símbolos: por contenido (sha256). Si en el destino ya hay una
  biblioteca con el mismo nombre y algún icono distinto, se importa con otro
  nombre y se reescriben las referencias de los estilos.
- Enumeraciones: por nombre y elementos idénticos.
"""
import hashlib
import os
from urllib.parse import quote

ROLE_DISCARD = ''


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


# ── Roles ────────────────────────────────────────────────────────────────────

def _iter_role_rows(snapshot):
    """(lista, fila) de cada sitio del paquete que lleva un rol en la clave 'role'."""
    rows = snapshot.get('project_roles')
    if isinstance(rows, list):
        yield rows
    for group in snapshot.get('layer_groups') or []:
        lg = group.get('layer_group') or {}
        if isinstance(lg.get('group_roles'), list):
            yield lg['group_roles']
        for entry in group.get('layers') or []:
            perms = entry.get('permissions') or {}
            for key in ('read_roles', 'write_roles', 'manage_roles'):
                if isinstance(perms.get(key), list):
                    yield perms[key]
            if isinstance(entry.get('datastore_roles'), list):
                yield entry['datastore_roles']


def collect_snapshot_roles(snapshot):
    """Nombres de rol que usa el paquete, ordenados."""
    names = set()
    for rows in _iter_role_rows(snapshot):
        for row in rows:
            if isinstance(row, dict) and row.get('role'):
                names.add(str(row['role']))
    return sorted(names)


def apply_role_map(snapshot, import_permissions, role_map):
    """Reescribe los permisos del paquete según la decisión del asistente.

    import_permissions False: se quitan todos los permisos del paquete.
    role_map: {rol_origen: rol_destino}; ROLE_DISCARD ('') descarta el rol; un
    rol que no está en el mapa conserva su nombre.
    Tras reescribir se eliminan duplicados (dos roles del origen asignados al
    mismo del destino). Devuelve {'mapped': n, 'discarded': n}.
    """
    stats = {'mapped': 0, 'discarded': 0}
    role_map = role_map or {}
    for rows in _iter_role_rows(snapshot):
        if not import_permissions:
            stats['discarded'] += len(rows)
            del rows[:]
            continue
        out = []
        seen = set()
        for row in rows:
            if not isinstance(row, dict) or not row.get('role'):
                continue
            src = str(row['role'])
            dst = role_map.get(src, src)
            if dst == ROLE_DISCARD or dst is None:
                stats['discarded'] += 1
                continue
            if dst != src:
                stats['mapped'] += 1
            new_row = dict(row)
            new_row['role'] = dst
            key = tuple(sorted((k, str(v)) for k, v in new_row.items()))
            if key in seen:
                continue
            seen.add(key)
            out.append(new_row)
        rows[:] = out
    return stats


# ── Bibliotecas de símbolos ──────────────────────────────────────────────────

def library_conflicts(dest_dir, package_files):
    """Ficheros del paquete que ya existen en *dest_dir* con otro contenido.

    package_files: {nombre_fichero: ruta_en_el_paquete}.
    """
    conflicts = []
    if not os.path.isdir(dest_dir):
        return conflicts
    for fname, src in package_files.items():
        dest = os.path.join(dest_dir, fname)
        if os.path.isfile(dest) and os.path.isfile(src) and not same_icon(dest, src):
            conflicts.append(fname)
    return conflicts


def same_icon(dest, src):
    """True si el icono del destino es el del paquete.

    Los SVG se limpian al importar una biblioteca (sanitize_svg), así que el
    del destino puede ser la versión limpia del que trae el paquete.
    """
    dest_hash = file_sha256(dest)
    if dest_hash == file_sha256(src):
        return True
    if not src.lower().endswith('.svg'):
        return False
    try:
        from gvsigol_symbology.external_graphics import sanitize_svg

        with open(src, 'rb') as f:
            clean = sanitize_svg(f.read())
    except Exception:
        return False
    if isinstance(clean, str):
        clean = clean.encode('utf-8')
    return hashlib.sha256(clean).hexdigest() == dest_hash


def choose_library_name(lib_name, parent_dir, package_files, name_in_use):
    """Nombre con el que importar la biblioteca sin sobrescribir iconos ajenos.

    Se reutiliza el nombre si no existe o si los iconos comunes son idénticos;
    si no, se prueba <nombre>_2, <nombre>_3... name_in_use(nombre) indica si hay
    una Library con ese nombre en BD (para no mezclar con una ajena vacía en disco).
    Devuelve (nombre, conflictos_del_nombre_original).
    """
    first_conflicts = library_conflicts(os.path.join(parent_dir, lib_name), package_files)
    if not first_conflicts:
        return lib_name, []
    n = 2
    while True:
        candidate = '%s_%d' % (lib_name, n)
        cand_dir = os.path.join(parent_dir, candidate)
        if os.path.isdir(cand_dir):
            # Carpeta de una importación anterior: vale si los iconos comunes coinciden.
            usable = not library_conflicts(cand_dir, package_files)
        else:
            usable = not name_in_use(candidate)
        if usable:
            return candidate, first_conflicts
        n += 1


def rewrite_library_refs(snapshot, old_name, new_name):
    """Cambia 'symbol_libraries/<old>/' por 'symbol_libraries/<new>/' en los SLD del paquete.

    Contempla el nombre tal cual y codificado para URL (espacios como %20).
    Devuelve el número de estilos modificados.
    """
    if old_name == new_name:
        return 0
    pairs = {
        'symbol_libraries/%s/' % old_name: 'symbol_libraries/%s/' % new_name,
        'symbol_libraries/%s/' % quote(old_name): 'symbol_libraries/%s/' % quote(new_name),
    }
    changed = 0
    for group in snapshot.get('layer_groups') or []:
        for entry in group.get('layers') or []:
            for st in entry.get('styles') or []:
                sld = st.get('sld')
                if not sld:
                    continue
                new = sld
                for a, b in pairs.items():
                    new = new.replace(a, b)
                if new != sld:
                    st['sld'] = new
                    changed += 1
    return changed


# ── Enumeraciones ────────────────────────────────────────────────────────────

def enumeration_items_signature(items):
    """Firma comparable de los elementos de una enumeración (nombre, orden, seleccionado)."""
    return sorted(
        (str(i.get('name')), int(i.get('order') or 0), bool(i.get('selected')))
        for i in (items or [])
    )
