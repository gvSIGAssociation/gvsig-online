# -*- coding: utf-8 -*-
"""Controles de seguridad de los paquetes de proyecto.

Un paquete ZIP viene de otro servidor (o de cualquiera que lo haya editado), así
que todo lo que trae se trata como entrada no confiable:

- Rutas: ninguna ruta del paquete (entradas del ZIP, inventario, project.json)
  puede salir del directorio de extracción ni de su carpeta de destino.
- Tamaño: límites de número de ficheros y de tamaño descomprimido.
- SQL de vistas: una sola sentencia de consulta, sin DML/DDL ni funciones que
  lean ficheros, ejecuten texto SQL o abran conexiones.
- Credenciales en URLs y HTML activo en la información detallada.

Los límites se pueden ajustar en settings:
  GVSIGOL_PROJECT_PACKAGE_MAX_UPLOAD_MB        (por defecto 20480 = 20 GB; 0 = sin límite)
  GVSIGOL_PROJECT_PACKAGE_MAX_UNCOMPRESSED_MB  (por defecto 51200 = 50 GB; 0 = sin límite)
  GVSIGOL_PROJECT_PACKAGE_MAX_ENTRIES          (por defecto 50000)
"""
import json
import logging
import os
import posixpath
import re
import shutil
import zipfile

from django.conf import settings

LOG = logging.getLogger('gvsigol')

_MB = 1024 * 1024


class PackageSecurityError(ValueError):
    """El paquete contiene algo que no se puede aceptar (ruta, tamaño, SQL...)."""


# ── Límites ──────────────────────────────────────────────────────────────────

def _setting_int(name, default):
    try:
        return int(getattr(settings, name, default))
    except (TypeError, ValueError):
        return default


def max_upload_bytes():
    """Tamaño máximo del ZIP subido, en bytes (0 = sin límite)."""
    return _setting_int('GVSIGOL_PROJECT_PACKAGE_MAX_UPLOAD_MB', 20480) * _MB


def max_uncompressed_bytes():
    return _setting_int('GVSIGOL_PROJECT_PACKAGE_MAX_UNCOMPRESSED_MB', 51200) * _MB


def max_entries():
    return _setting_int('GVSIGOL_PROJECT_PACKAGE_MAX_ENTRIES', 50000)


# ── Almacenamiento privado ───────────────────────────────────────────────────

def private_storage_dir(*parts):
    """Carpeta para ZIPs subidos y exportados.

    Va bajo MEDIA_ROOT/restricted, que Apache no sirve (Location /media/restricted
    con Deny from all), de modo que los paquetes solo se descargan a través de la
    vista con login y comprobación de propietario.
    """
    path = os.path.join(settings.MEDIA_ROOT, 'restricted', 'project_packages', *parts)
    os.makedirs(path, exist_ok=True)
    return path


# ── Rutas ────────────────────────────────────────────────────────────────────

def safe_name_component(name):
    """Valida un único componente de ruta (nombre de biblioteca, fichero, id).

    Devuelve el nombre sin espacios alrededor o lanza PackageSecurityError.
    """
    if not isinstance(name, str):
        raise PackageSecurityError('invalid_name:%r' % (name,))
    clean = name.strip()
    if (
        not clean
        or clean in ('.', '..')
        or '/' in clean
        or '\\' in clean
        or '\x00' in clean
        or re.match(r'^[A-Za-z]:', clean)
    ):
        raise PackageSecurityError('invalid_name:%s' % name)
    return clean


def safe_relative_path(rel):
    """Valida una ruta relativa del paquete ("a/b/c.ext").

    Rechaza rutas absolutas, unidades de Windows, barras invertidas, '..', '.'
    y componentes vacíos. Devuelve la ruta normalizada con '/'.
    """
    if not isinstance(rel, str) or not rel.strip():
        raise PackageSecurityError('invalid_path:%r' % (rel,))
    if '\\' in rel or '\x00' in rel or rel.startswith('/') or re.match(r'^[A-Za-z]:', rel):
        raise PackageSecurityError('invalid_path:%s' % rel)
    parts = rel.split('/')
    for part in parts:
        if part in ('', '.', '..'):
            raise PackageSecurityError('invalid_path:%s' % rel)
    return posixpath.join(*parts)


def package_path(root, *parts):
    """Ruta absoluta dentro de *root* para una ruta del paquete.

    Cada parte puede contener '/' (ruta relativa) y se valida con
    safe_relative_path. Además se comprueba con realpath que el resultado queda
    dentro de *root* (por si hubiera enlaces simbólicos).
    """
    rel_parts = [safe_relative_path(p) for p in parts]
    joined = os.path.join(root, *[p.replace('/', os.sep) for p in rel_parts])
    root_real = os.path.realpath(root)
    target_real = os.path.realpath(joined)
    if target_real != root_real and not target_real.startswith(root_real + os.sep):
        raise PackageSecurityError('path_outside_package:%s' % '/'.join(rel_parts))
    return joined


# ── ZIP ──────────────────────────────────────────────────────────────────────

def check_zip_archive(zip_path, dest_dir=None):
    """Comprueba nombres, número de entradas y tamaño antes de extraer.

    zipfile ya limita la lectura de cada entrada a su tamaño declarado, así que
    sumar los tamaños declarados es una cota real del espacio que ocupará.
    Lanza PackageSecurityError con un código legible.
    """
    with zipfile.ZipFile(zip_path, 'r') as zf:
        infos = zf.infolist()
        limit_entries = max_entries()
        if limit_entries and len(infos) > limit_entries:
            raise PackageSecurityError('too_many_entries:%d>%d' % (len(infos), limit_entries))
        total = 0
        seen = set()
        for info in infos:
            name = info.filename
            if info.is_dir():
                safe_relative_path(name.rstrip('/'))
                continue
            norm = safe_relative_path(name)
            key = norm.lower()
            if key in seen:
                raise PackageSecurityError('duplicate_entry:%s' % name)
            seen.add(key)
            # Bit de tipo "enlace simbólico" de Unix en external_attr.
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise PackageSecurityError('symlink_entry:%s' % name)
            total += info.file_size
        limit_size = max_uncompressed_bytes()
        if limit_size and total > limit_size:
            raise PackageSecurityError(
                'uncompressed_too_large:%d MB>%d MB' % (total // _MB, limit_size // _MB)
            )
    if dest_dir:
        probe = dest_dir
        while probe and not os.path.exists(probe):
            parent = os.path.dirname(probe)
            if parent == probe:
                break
            probe = parent
        try:
            free = shutil.disk_usage(probe).free
        except OSError:
            free = None
        # Margen del 10 % para no dejar el disco a cero.
        if free is not None and total * 1.1 > free:
            raise PackageSecurityError(
                'not_enough_disk_space:%d MB needed, %d MB free' % (total * 1.1 // _MB, free // _MB)
            )
    return total


def safe_extract_zip(zip_path, dest_dir):
    """Extrae el ZIP tras check_zip_archive, entrada a entrada y con rutas validadas."""
    os.makedirs(dest_dir, exist_ok=True)
    check_zip_archive(zip_path, dest_dir=dest_dir)
    with zipfile.ZipFile(zip_path, 'r') as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            target = package_path(dest_dir, info.filename)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info, 'r') as src, open(target, 'wb') as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)


# ── project.json ─────────────────────────────────────────────────────────────

def validate_snapshot_paths(snapshot):
    """Valida todas las rutas y nombres de project.json que acaban en el disco.

    Devuelve una lista de errores (vacía si todo es correcto). Se llama en la
    comprobación previa y otra vez antes de importar, para no crear nada si el
    paquete trae rutas manipuladas.
    """
    errors = []

    def _check(fn, value, label):
        try:
            fn(value)
        except PackageSecurityError as ex:
            errors.append('%s:%s' % (label, ex))

    pdata = snapshot.get('project') or {}
    for key in ('logo_file', 'image_file'):
        if pdata.get(key):
            _check(safe_name_component, pdata[key], 'project.%s' % key)

    for lib in snapshot.get('symbol_libraries') or []:
        lib_name = lib.get('name')
        if lib_name:
            _check(safe_name_component, lib_name, 'symbol_library')
        for fname in lib.get('files') or []:
            _check(safe_name_component, fname, 'symbol_library_file')

    for group in snapshot.get('layer_groups') or []:
        for entry in group.get('layers') or []:
            eid = entry.get('export_id')
            if eid:
                _check(safe_name_component, str(eid), 'export_id')
            if entry.get('vector_gpkg'):
                _check(safe_relative_path, entry['vector_gpkg'], 'vector_gpkg')
            for res in entry.get('layer_resources') or []:
                if res.get('zip_path'):
                    _check(safe_relative_path, res['zip_path'], 'layer_resource')
            bundle = entry.get('raster_bundle') or {}
            for fi in bundle.get('files') or []:
                _check(safe_relative_path, fi.get('path_in_zip') or '', 'raster_file')
            for st in entry.get('styles') or []:
                if st.get('custom_legend_file'):
                    _check(safe_name_component, st['custom_legend_file'], 'custom_legend_file')
    return errors


# ── SQL de vistas ────────────────────────────────────────────────────────────

_FORBIDDEN_KEYWORDS = frozenset({
    # Solo verbos que modifican datos o esquema. Se evitan palabras que sqlparse
    # marca como Keyword y que pueden ser nombres de columna sin calificar
    # (comment, owner, load, lock, set...), para no rechazar vistas legítimas.
    'INSERT', 'UPDATE', 'DELETE', 'MERGE', 'TRUNCATE', 'DROP', 'ALTER', 'CREATE',
    'GRANT', 'REVOKE', 'COPY', 'CALL', 'EXECUTE', 'INTO',
})

# Funciones que leen ficheros del servidor, ejecutan texto SQL arbitrario,
# abren conexiones o actúan sobre otros procesos.
_FORBIDDEN_FUNCTIONS = frozenset({
    'dblink', 'dblink_exec', 'dblink_connect', 'dblink_send_query', 'dblink_open',
    'lo_import', 'lo_export', 'lo_from_bytea', 'lo_put', 'lo_unlink',
    'pg_read_file', 'pg_read_binary_file', 'pg_ls_dir', 'pg_stat_file',
    'pg_ls_logdir', 'pg_ls_waldir', 'pg_ls_tmpdir', 'pg_ls_archive_statusdir',
    'pg_terminate_backend', 'pg_cancel_backend', 'pg_reload_conf',
    'pg_rotate_logfile', 'pg_promote', 'pg_sleep', 'pg_sleep_for', 'pg_sleep_until',
    'set_config', 'query_to_xml', 'query_to_xml_and_xmlschema', 'query_to_xmlschema',
    'cursor_to_xml', 'cursor_to_xmlschema', 'ts_stat', 'ts_rewrite',
    'pg_advisory_lock', 'pg_advisory_xact_lock', 'pg_file_write', 'pg_file_rename',
    'pg_file_unlink', 'pg_logdir_ls', 'pg_create_restore_point',
    'pg_switch_wal', 'pg_start_backup', 'pg_stop_backup', 'pg_backup_start',
    'pg_backup_stop', 'pg_import_system_collations', 'setval',
})

_ALLOWED_FIRST_KEYWORDS = frozenset({'SELECT', 'WITH', 'VALUES'})


def validate_view_sql(sql):
    """Comprueba que *sql* es una única consulta apta para CREATE VIEW ... AS.

    Devuelve el SQL sin espacios ni ';' finales. Lanza PackageSecurityError si
    hay varias sentencias, no empieza por SELECT/WITH/VALUES, contiene palabras
    de DML/DDL fuera de cadenas o comentarios, o llama a funciones peligrosas.
    """
    import sqlparse
    from sqlparse import tokens as T

    if not isinstance(sql, str) or not sql.strip():
        raise PackageSecurityError('view_sql_empty')
    statements = [s for s in sqlparse.split(sql) if s.strip().rstrip(';').strip()]
    if len(statements) != 1:
        raise PackageSecurityError('view_sql_multiple_statements')
    stmt_text = statements[0].strip()
    while stmt_text.endswith(';'):
        stmt_text = stmt_text[:-1].rstrip()
    if ';' in _strip_literals_and_comments(stmt_text):
        raise PackageSecurityError('view_sql_multiple_statements')

    parsed = sqlparse.parse(stmt_text)[0]
    first_keyword = None
    for tok in parsed.flatten():
        if tok.is_whitespace or tok.ttype in T.Comment:
            continue
        if tok.ttype is T.Punctuation and tok.value == '(':
            continue
        first_keyword = tok.normalized.upper() if tok.ttype in T.Keyword else tok.value.upper()
        break
    if first_keyword not in _ALLOWED_FIRST_KEYWORDS:
        raise PackageSecurityError('view_sql_not_a_query:%s' % (first_keyword or ''))

    tokens = [t for t in parsed.flatten() if not t.is_whitespace and t.ttype not in T.Comment]
    for i, tok in enumerate(tokens):
        if tok.ttype in T.Keyword:
            word = tok.normalized.upper()
            # "INTO" solo aparece en SELECT ... INTO (crea tablas). Los
            # identificadores entre comillas dobles no son Keyword para sqlparse.
            for piece in word.split():
                if piece in _FORBIDDEN_KEYWORDS:
                    raise PackageSecurityError('view_sql_forbidden_keyword:%s' % piece)
        name = None
        if tok.ttype in T.Name or tok.ttype in T.Keyword or tok.ttype in T.Literal.String.Symbol:
            name = tok.value.strip('"').lower()
        if name and name in _FORBIDDEN_FUNCTIONS:
            nxt = tokens[i + 1] if i + 1 < len(tokens) else None
            if nxt is not None and nxt.value == '(':
                raise PackageSecurityError('view_sql_forbidden_function:%s' % name)
    return stmt_text


def _strip_literals_and_comments(sql):
    """Texto del SQL sin cadenas, identificadores entre comillas ni comentarios."""
    import sqlparse
    from sqlparse import tokens as T

    out = []
    for tok in sqlparse.parse(sql)[0].flatten():
        if tok.ttype in T.Literal.String or tok.ttype in T.Comment:
            out.append(' ')
        else:
            out.append(tok.value)
    return ''.join(out)


# ── Credenciales en URLs ─────────────────────────────────────────────────────

_URL_USERINFO = re.compile(r'(?P<scheme>[a-zA-Z][a-zA-Z0-9+.\-]*://)(?P<user>[^/@\s:\'"]+):(?P<pwd>[^/@\s\'"]+)@')
_URL_SECRET_PARAM = re.compile(
    r'(?P<pre>[?&](?:access_token|token|api_key|apikey|password|passwd|secret|client_secret)=)'
    r'(?P<val>[^&#\s\'"]+)',
    re.IGNORECASE,
)


def scrub_url_credentials(text):
    """Sustituye contraseñas y tokens de URLs por '****'.

    Devuelve (texto, cambiado).
    """
    if not isinstance(text, str) or '://' not in text and '=' not in text:
        return text, False
    new = _URL_USERINFO.sub(lambda m: '%s%s:****@' % (m.group('scheme'), m.group('user')), text)
    new = _URL_SECRET_PARAM.sub(lambda m: m.group('pre') + '****', new)
    return new, new != text


_MASKED_USERINFO = re.compile(r'(?P<scheme>[a-zA-Z][a-zA-Z0-9+.\-]*://)[^/@\s\'"]+:\*{4}@')
_MASKED_PARAM = re.compile(
    r'([?&])(?:access_token|token|api_key|apikey|password|passwd|secret|client_secret)=\*{4}(&|(?=#)|$)',
    re.IGNORECASE,
)
_CREDENTIAL_KEYS = ('password', 'passwd', 'pwd', 'secret', 'token', 'apikey', 'api_key')
_USER_KEYS = ('user', 'username', 'login')


def strip_masked_credentials(params):
    """Quita de unos parámetros de almacén las credenciales enmascaradas ('****').

    El paquete nunca lleva contraseñas: al exportar se sustituyen por '****'.
    Recrear el almacén con '****' como contraseña lo deja roto sin avisar; es
    mejor crearlo sin credenciales y pedir que se vuelvan a introducir.
    Devuelve (params_json_texto, quitadas).
    """
    if not params:
        return params, False
    try:
        data = json.loads(params) if isinstance(params, str) else dict(params)
    except Exception:
        return params, False
    if not isinstance(data, dict):
        return params, False
    removed = False
    masked_keys = [k for k, v in data.items() if str(k).lower() in _CREDENTIAL_KEYS and v == '****']
    for k in masked_keys:
        data[k] = ''
        removed = True
    if masked_keys:
        for k in list(data):
            if str(k).lower() in _USER_KEYS:
                data[k] = ''
    for k, v in list(data.items()):
        if isinstance(v, str) and '****' in v:
            new = _MASKED_USERINFO.sub(lambda m: m.group('scheme'), v)
            new = _MASKED_PARAM.sub(lambda m: m.group(1) if m.group(2) == '&' else '', new)
            if new != v:
                data[k] = new
                removed = True
    return json.dumps(data), removed


# ── HTML de la información detallada ─────────────────────────────────────────

_DANGEROUS_HTML_HINT = re.compile(r'<\s*script|\son[a-z]+\s*=|javascript\s*:|vbscript\s*:|data\s*:\s*text/html',
                                  re.IGNORECASE)
_DANGEROUS_URL = re.compile(r'^\s*(javascript|vbscript|data\s*:\s*text/html)', re.IGNORECASE)


def sanitize_detailed_info_html(html):
    """Quita scripts, manejadores on* y URLs javascript: del HTML de un paquete.

    Si el HTML no contiene nada de eso se devuelve tal cual (sin re-serializar),
    para no alterar el contenido legítimo. Devuelve (html, cambiado).
    """
    if not isinstance(html, str) or not html or not _DANGEROUS_HTML_HINT.search(html):
        return html, False
    try:
        from lxml import html as lxml_html
    except ImportError:
        # Sin lxml no se puede limpiar con garantías: mejor sin HTML que con scripts.
        return '', True

    try:
        fragments = lxml_html.fragments_fromstring(html)
    except Exception:
        # Si no se puede analizar, mejor no importar el HTML que importarlo con scripts.
        return '', True
    out = []
    for frag in fragments:
        if isinstance(frag, str):
            out.append(frag)
            continue
        for el in list(frag.iter()):
            if not isinstance(el.tag, str):
                continue
            if el.tag.lower() in ('script',):
                parent = el.getparent()
                if parent is not None:
                    el.drop_tree()
                else:
                    el.clear()
                    el.tag = 'span'
                continue
            for attr in list(el.attrib):
                low = attr.lower()
                if low.startswith('on'):
                    del el.attrib[attr]
                elif low in ('href', 'src', 'action', 'formaction', 'xlink:href') \
                        and _DANGEROUS_URL.match(el.attrib[attr] or ''):
                    del el.attrib[attr]
        if isinstance(frag.tag, str) and frag.tag.lower() == 'script':
            continue
        out.append(lxml_html.tostring(frag, encoding='unicode'))
    return ''.join(out), True


def scrub_layer_secrets(layer_dict):
    """Limpia credenciales en URLs de external_params y connection_params serializados.

    Modifica *layer_dict* y devuelve la lista de campos cambiados.
    """
    changed = []
    for key in ('external_params', 'datastore_connection_params', 'featureapi_endpoint'):
        val = layer_dict.get(key)
        if isinstance(val, str):
            new, ch = scrub_url_credentials(val)
            if ch:
                layer_dict[key] = new
                changed.append(key)
        elif isinstance(val, dict):
            raw = json.dumps(val)
            new, ch = scrub_url_credentials(raw)
            if ch:
                layer_dict[key] = json.loads(new)
                changed.append(key)
    return changed
