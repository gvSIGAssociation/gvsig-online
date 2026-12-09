# -*- coding: utf-8 -*-
import hashlib
import os

def is_sidecar_name(name, primary_name):
    """True si *name* es un fichero auxiliar del ráster *primary_name*.

    Mismo nombre base (x.tfw, x.prj, x.ovr, x.aux) o el nombre completo del
    principal seguido de otra extensión (x.tif.aux.xml, x.tif.ovr, x.tif.msk):
    los segundos son los que escribe GDAL y antes no se exportaban.
    """
    name_l = name.lower()
    primary_l = primary_name.lower()
    stem_l = os.path.splitext(primary_l)[0]
    return name_l != primary_l and (
        os.path.splitext(name_l)[0] == stem_l or name_l.startswith(primary_l + '.')
    )


def renamed_sidecar(name, primary_name, new_primary_name):
    """Nombre de un auxiliar cuando el ráster principal se renombra."""
    stem = os.path.splitext(primary_name)[0]
    new_stem = os.path.splitext(new_primary_name)[0]
    if name.lower() == primary_name.lower():
        return new_primary_name
    if name.lower().startswith(primary_name.lower() + '.'):
        return new_primary_name + name[len(primary_name):]
    if os.path.splitext(name)[0].lower() == stem.lower():
        return new_stem + os.path.splitext(name)[1]
    return name


def collect_sidecar_paths(primary_path):
    """
    Given a primary raster file path, return a list of absolute paths for the primary
    plus its sidecar files in the same directory (see is_sidecar_name).
    """
    if not primary_path or not os.path.isfile(primary_path):
        return []
    primary_abs = os.path.abspath(primary_path)
    directory = os.path.dirname(primary_abs)
    primary_name = os.path.basename(primary_abs)
    results = [primary_abs]
    try:
        names = os.listdir(directory)
    except OSError:
        return results
    for name in names:
        path = os.path.abspath(os.path.join(directory, name))
        if path == primary_abs:
            continue
        if is_sidecar_name(name, primary_name) and os.path.isfile(path):
            results.append(path)
    return sorted(set(results))


def sha256_file(path, chunk=1024 * 1024):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def build_sidecar_manifest(paths):
    # Sin la ruta absoluta del servidor de origen.
    return [
        {
            'name': os.path.basename(p),
            'size': os.path.getsize(p),
            'sha256': sha256_file(p),
        }
        for p in paths
    ]


def extract_primary_raster_path_from_connection_params(params):
    """
    Best-effort: GeoTIFF / ImageMosaic stores often use 'url' or 'location' style keys in JSON.
    Returns absolute path if file exists, else None.
    """
    if not isinstance(params, dict):
        return None
    for key in ('url', 'URL', 'location', 'path', 'filepath'):
        val = params.get(key)
        if not val:
            continue
        if isinstance(val, str) and val.startswith('file:'):
            val = val[5:]
        if isinstance(val, str) and os.path.isfile(val):
            return val
    # Sometimes nested
    nested = params.get('coverageName') or params.get('directory')
    if isinstance(nested, str) and os.path.isdir(nested):
        for name in os.listdir(nested):
            low = name.lower()
            if low.endswith('.tif') or low.endswith('.tiff'):
                p = os.path.join(nested, name)
                if os.path.isfile(p):
                    return p
    return None


def copy_sidecar_tree(paths, dest_dir):
    os.makedirs(dest_dir, exist_ok=True)
    copied = []
    for p in paths:
        dest = os.path.join(dest_dir, os.path.basename(p))
        with open(p, 'rb') as src, open(dest, 'wb') as dst:
            dst.write(src.read())
        copied.append(dest)
    return copied
