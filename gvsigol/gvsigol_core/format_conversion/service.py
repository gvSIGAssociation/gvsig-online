# -*- coding: utf-8 -*-
"""
Conversión de formatos vectoriales con gdaltools (ogrinfo / ogr2ogr).

Flujo:
  1. store_upload(): guarda el fichero subido en una carpeta de trabajo propia
     (upload_id aleatorio), extrae los ZIP de forma segura y localiza el dataset.
  2. inspect_dataset(): capas, tipo de geometría, número de elementos, campos y SRS.
  3. convert(): genera el fichero de salida (o un ZIP) en el formato pedido.
  4. preview(): GeoJSON en EPSG:4326 con los primeros elementos de una capa.

Las carpetas de trabajo caducan a los FORMATCONVERTER_TTL_MINUTES y se borran
en cada petición (cleanup_expired), sin tareas programadas.
"""
import contextlib
import contextvars
import json
import logging
import os
import re
import shutil
import tempfile
import time
import unicodedata
import uuid
import zipfile

from django.conf import settings as dj_settings

from . import formats as fmt
from . import defaults as conversion_defaults

logger = logging.getLogger(__name__)

UPLOAD_ID_RE = re.compile(r'^[0-9a-f]{32}$')
SRS_RE = re.compile(r'^EPSG:\d{3,6}$')
SOURCE_DIR = 'src'
META_FILE = 'source.txt'

# Opciones de GDAL para no seguir referencias externas al leer (GML / KML / vsicurl).
SAFE_CONFIG_OPTIONS = {
    'GML_SKIP_RESOLVE_ELEMS': 'ALL',
    'GML_DOWNLOAD_WFS_SCHEMA': 'NO',
    'LIBKML_RESOLVE_STYLE': 'NO',
    'LIBKML_EXTERNAL_STYLE': 'NO',
    'CPL_VSIL_CURL_ALLOWED_EXTENSIONS': '.none',
    # Sin red: un proxy que no existe hace fallar cualquier petición HTTP(S) de
    # GDAL (esquemas, estilos o enlaces dentro de un fichero), contra SSRF
    'GDAL_HTTP_PROXY': '127.0.0.1:9',
    'GDAL_HTTPS_PROXY': '127.0.0.1:9',
    'GDAL_HTTP_TIMEOUT': '1',
    'GDAL_HTTP_MAX_RETRY': '0',
}


class ConversionError(Exception):
    """Error que se puede mostrar al usuario (código + detalle)."""

    def __init__(self, code, detail=None, status=400):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail or code
        self.status = status


def setting(name):
    return getattr(dj_settings, name, getattr(conversion_defaults, name))


def gdaltools():
    """gdaltools con la misma configuración que el resto de gvsigol."""
    import gdaltools as _gdaltools
    base = getattr(dj_settings, 'GDALTOOLS_BASEPATH', '') or ''
    if base:
        _gdaltools.Wrapper.BASEPATH = base
    prefix = getattr(dj_settings, 'GDALTOOLS_CMD_PREFIX', '') or ''
    if prefix:
        _gdaltools.Wrapper.CMD_PREFIX = prefix
    return _gdaltools


TIMEOUT_CMD = shutil.which('timeout')
# Códigos de salida de `timeout`: 124 al agotar el tiempo, 137 si tuvo que matarlo
TIMEOUT_RETURN_CODES = (124, 137)


# Opciones de configuración de GDAL añadidas mientras dura una operación (p. ej.
# la codificación de un Shapefile elegida por el usuario).
_EXTRA_CONFIG = contextvars.ContextVar('formatconverter_extra_config', default=None)


def _harden(tool):
    """
    Envuelve la ejecución de una herramienta de gdaltools: corta la red de GDAL
    (también en ogrinfo, que en gdaltools no admite opciones de configuración) y
    le pone un tiempo máximo.
    """
    original = tool._do_execute
    seconds = setting('FORMATCONVERTER_GDAL_TIMEOUT_S')

    def _do_execute(args):
        args = list(args)
        config = []
        options = dict(_EXTRA_CONFIG.get() or {})
        options.update(SAFE_CONFIG_OPTIONS)
        for key, value in options.items():
            config += ['--config', key, value]
        command = [args[0]] + config + args[1:]
        if TIMEOUT_CMD and seconds:
            command = [TIMEOUT_CMD, '-k', '10', str(seconds)] + command
        return original(command)

    tool._do_execute = _do_execute
    return tool


def _run(tool, label):
    """Ejecuta un comando de gdaltools y traduce el error a ConversionError."""
    gt = gdaltools()
    _harden(tool)
    try:
        return tool.execute()
    except gt.GdalToolsError as ex:
        if getattr(tool, 'returncode', None) in TIMEOUT_RETURN_CODES:
            logger.warning('formatconverter %s timed out', label)
            raise ConversionError('gdal_timeout', status=422)
        stderr = (getattr(tool, 'stderr', None) or str(ex) or '').strip()
        logger.warning('formatconverter %s failed: %s', label, stderr[:2000])
        raise ConversionError('gdal_error', stderr[:500] or label)


# ---------------------------------------------------------------------------
# Carpetas de trabajo
# ---------------------------------------------------------------------------

def work_root():
    root = setting('FORMATCONVERTER_WORK_DIR') or os.path.join(
        tempfile.gettempdir(), 'gvsigol_formatconverter')
    os.makedirs(root, exist_ok=True)
    return root


def cleanup_expired():
    ttl = setting('FORMATCONVERTER_TTL_MINUTES') * 60
    # Los resultados del cálculo temporal (convertibles sin sesión) caducan antes
    result_ttl = setting('FORMATCONVERTER_RESULT_TTL_MINUTES') * 60
    root = work_root()
    now = time.time()
    for name in os.listdir(root):
        path = os.path.join(root, name)
        try:
            if not os.path.isdir(path):
                continue
            limit = result_ttl if os.path.exists(os.path.join(path, ORIGIN_FILE)) else ttl
            if now - os.path.getmtime(path) > limit:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass


def _work_dir_bytes():
    total = 0
    for root, _dirs, files in os.walk(work_root()):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


CLIENT_FILE = 'client.txt'


def _dir_bytes(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def client_usage_bytes(client):
    """Espacio que ocupa en el servidor lo generado por un cliente sin sesión."""
    root = work_root()
    total = 0
    for name in os.listdir(root):
        path = os.path.join(root, name)
        try:
            with open(os.path.join(path, CLIENT_FILE), encoding='utf-8') as fh:
                if fh.read().strip() != client:
                    continue
        except (OSError, NotADirectoryError):
            continue
        total += _dir_bytes(path)
    return total


def ensure_client_quota(client, incoming_bytes=0):
    """
    Cuota de espacio por cliente sin sesión (client = throttling.client_key(),
    None si no se le aplica). Al superarla no puede generar más hasta que lo
    anterior caduque y se borre.
    """
    if not client:
        return
    cleanup_expired()
    quota = setting('FORMATCONVERTER_CLIENT_QUOTA_MB') * 1024 * 1024
    if client_usage_bytes(client) + incoming_bytes > quota:
        raise ConversionError('quota_exceeded', status=429)


def upload_client(upload_id):
    """Cliente sin sesión que generó un resultado, o None."""
    try:
        with open(os.path.join(upload_dir(upload_id), CLIENT_FILE), encoding='utf-8') as fh:
            return fh.read().strip() or None
    except FileNotFoundError:
        return None


def ensure_disk_room(incoming_bytes=0):
    """
    Rechaza trabajo nuevo si la carpeta de trabajo supera su tope, para que
    nadie (tampoco con muchas peticiones anónimas) pueda llenar el disco.
    """
    cleanup_expired()
    limit = setting('FORMATCONVERTER_MAX_WORK_DIR_MB') * 1024 * 1024
    if limit and _work_dir_bytes() + incoming_bytes > limit:
        logger.warning('formatconverter work dir full (%s MB)', limit // (1024 * 1024))
        raise ConversionError('server_busy', status=503)


def upload_dir(upload_id):
    if not upload_id or not UPLOAD_ID_RE.match(str(upload_id)):
        raise ConversionError('invalid_upload_id', status=404)
    path = os.path.join(work_root(), upload_id)
    if not os.path.isdir(path):
        raise ConversionError('upload_expired', status=404)
    os.utime(path, None)  # renueva la caducidad mientras se usa
    return path


def discard_upload(upload_id):
    try:
        shutil.rmtree(upload_dir(upload_id), ignore_errors=True)
    except ConversionError:
        pass


def safe_name(value, default='layer'):
    # Las letras acentuadas pierden el acento (Polígonos -> Poligonos) en vez de
    # convertirse en '_': el nombre sigue siendo ASCII, seguro en ZIP y Shapefile.
    value = unicodedata.normalize('NFKD', str(value or ''))
    value = ''.join(c for c in value if not unicodedata.combining(c))
    name = re.sub(r'[^A-Za-z0-9_\-]+', '_', value, flags=re.ASCII).strip('_')
    return (name or default)[:60]


def source_path(upload_id):
    base = upload_dir(upload_id)
    with open(os.path.join(base, META_FILE), encoding='utf-8') as fh:
        rel, original = (fh.read().split('\n') + [''])[:2]
    path = os.path.join(base, rel)
    return path, original or 'data'


# ---------------------------------------------------------------------------
# Subida
# ---------------------------------------------------------------------------

def _safe_extract_zip(zip_path, target_dir):
    max_bytes = setting('FORMATCONVERTER_MAX_UNZIPPED_MB') * 1024 * 1024
    real_target = os.path.realpath(target_dir)
    with zipfile.ZipFile(zip_path) as archive:
        total = 0
        for member in archive.infolist():
            target = os.path.realpath(os.path.join(target_dir, member.filename))
            if target != real_target and not target.startswith(real_target + os.sep):
                raise ConversionError('zip_unsafe_path')
            total += member.file_size
            if total > max_bytes:
                raise ConversionError('zip_too_large')
        archive.extractall(target_dir)


def _dataset_in_dir(directory):
    """
    Dataset dentro de un ZIP extraído: la carpeta de los Shapefiles (cada uno es
    una capa) o el único fichero de otro formato admitido.
    """
    shp_dirs, others = set(), []
    for root, _, files in os.walk(directory):
        for name in files:
            if name.startswith('.') or '__MACOSX' in root:
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext == '.shp':
                shp_dirs.add(root)
            elif ext in fmt.ZIP_INNER_EXTENSIONS:
                others.append(os.path.join(root, name))
    if len(shp_dirs) == 1:
        return shp_dirs.pop()
    if len(shp_dirs) > 1:
        raise ConversionError('zip_shapefiles_in_several_folders')
    if len(others) == 1:
        return others[0]
    raise ConversionError('zip_no_dataset' if not others else 'zip_several_datasets')


def _ensure_shapefile_encoding(dataset):
    """
    Un .dbf sin .cpg ni código de idioma (LDID) no declara su codificación y GDAL
    deja los bytes tal cual: si no son UTF-8 válido se asume ISO-8859-1 (lo
    habitual en Shapefiles antiguos) creando el .cpg en la copia de trabajo.
    """
    folder = dataset if os.path.isdir(dataset) else os.path.dirname(dataset)
    try:
        names = os.listdir(folder)
    except OSError:
        return
    lower = {name.lower() for name in names}
    for name in names:
        stem, ext = os.path.splitext(name)
        if ext.lower() != '.dbf' or (stem + '.cpg').lower() in lower:
            continue
        path = os.path.join(folder, name)
        try:
            with open(path, 'rb') as fh:
                header = fh.read(32)
                if len(header) < 32 or header[29] != 0:
                    continue  # el LDID ya indica la codificación
                sample = fh.read(4 * 1024 * 1024)
            sample.decode('utf-8')
        except UnicodeDecodeError:
            with open(os.path.join(folder, stem + '.cpg'), 'w') as fh:
                fh.write('ISO-8859-1')
        except OSError:
            continue


def store_upload(uploaded_file):
    max_bytes = setting('FORMATCONVERTER_MAX_UPLOAD_MB') * 1024 * 1024
    if uploaded_file.size > max_bytes:
        raise ConversionError('file_too_large', status=413)
    ensure_disk_room(uploaded_file.size)
    original = os.path.basename(uploaded_file.name or 'data')
    stem, ext = os.path.splitext(original)
    ext = ext.lower()
    if ext not in fmt.INPUT_EXTENSIONS:
        raise ConversionError('unsupported_input')

    upload_id = uuid.uuid4().hex
    base = os.path.join(work_root(), upload_id)
    src = os.path.join(base, SOURCE_DIR)
    os.makedirs(src)
    try:
        stored = os.path.join(src, safe_name(stem, 'data') + ext)
        with open(stored, 'wb') as fh:
            for chunk in uploaded_file.chunks():
                fh.write(chunk)
        if ext == '.zip':
            extracted = os.path.join(src, 'unzipped')
            os.makedirs(extracted)
            _safe_extract_zip(stored, extracted)
            ensure_disk_room()
            dataset = _dataset_in_dir(extracted)
        else:
            dataset = stored
        if dataset.lower().endswith('.shp') or os.path.isdir(dataset):
            _ensure_shapefile_encoding(dataset)
        with open(os.path.join(base, META_FILE), 'w', encoding='utf-8') as fh:
            fh.write(os.path.relpath(dataset, base) + '\n' + safe_name(stem, 'data'))
    except ConversionError:
        shutil.rmtree(base, ignore_errors=True)
        raise
    except zipfile.BadZipFile:
        shutil.rmtree(base, ignore_errors=True)
        raise ConversionError('zip_invalid')
    return upload_id


ORIGIN_FILE = 'origin.txt'
# Resultados que el servidor genera (no subidos por el usuario) y que se pueden
# convertir sin sesión. Es el único caso de conversión anónima.
ORIGIN_CALCULATED_TEMPORARY = 'calculated_temporary'


def store_generated(content, name, origin, client=None):
    """
    Guarda un GeoJSON generado por el propio servidor (p. ej. el resultado del
    cálculo temporal) como una subida más, marcada con su origen y, si lo pidió
    un cliente sin sesión, con su identificador para la cuota de espacio.
    """
    if len(content) > setting('FORMATCONVERTER_RESULT_MAX_MB') * 1024 * 1024:
        raise ConversionError('result_too_large', status=413)
    ensure_client_quota(client, len(content))
    ensure_disk_room(len(content))
    upload_id = uuid.uuid4().hex
    base = os.path.join(work_root(), upload_id)
    src = os.path.join(base, SOURCE_DIR)
    os.makedirs(src)
    stem = safe_name(name, 'resultado')
    stored = os.path.join(src, stem + '.geojson')
    with open(stored, 'wb') as fh:
        fh.write(content)
    with open(os.path.join(base, META_FILE), 'w', encoding='utf-8') as fh:
        fh.write(os.path.relpath(stored, base) + '\n' + stem)
    with open(os.path.join(base, ORIGIN_FILE), 'w', encoding='utf-8') as fh:
        fh.write(origin)
    if client:
        with open(os.path.join(base, CLIENT_FILE), 'w', encoding='utf-8') as fh:
            fh.write(client)
    return upload_id


def upload_origin(upload_id):
    """Origen de una subida generada por el servidor, o None si la subió un usuario."""
    try:
        with open(os.path.join(upload_dir(upload_id), ORIGIN_FILE), encoding='utf-8') as fh:
            return fh.read().strip() or None
    except FileNotFoundError:
        return None


# ---------------------------------------------------------------------------
# Trabajos de conversión (asíncronos, con Celery)
# ---------------------------------------------------------------------------
# Cada trabajo es un JSON dentro de la carpeta de su subida. El id del trabajo
# empieza por el id de la subida (64 hex): caduca y se borra con ella.

JOBS_DIR = 'jobs'
JOB_ID_RE = re.compile(r'^[0-9a-f]{64}$')
JOB_QUEUED, JOB_RUNNING, JOB_DONE, JOB_ERROR = 'queued', 'running', 'done', 'error'


def _job_path(job_id):
    if not job_id or not JOB_ID_RE.match(str(job_id)):
        raise ConversionError('invalid_job_id', status=404)
    return os.path.join(upload_dir(job_id[:32]), JOBS_DIR, job_id[32:] + '.json')


def read_job(job_id):
    path = _job_path(job_id)
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except FileNotFoundError:
        raise ConversionError('job_not_found', status=404)


def _write_job(job_id, data):
    path = _job_path(job_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh)
    os.replace(tmp, path)


def update_job(job_id, **changes):
    data = read_job(job_id)
    data.update(changes)
    data['updated'] = time.time()
    _write_job(job_id, data)
    return data


def create_job(upload_id, params, public=False, owner_id=None):
    """
    Registra un trabajo de conversión de una subida. public: se puede consultar
    y descargar sin sesión (solo resultados del cálculo temporal); si no, solo
    su propietario.
    """
    upload_dir(upload_id)
    job_id = upload_id + uuid.uuid4().hex
    now = time.time()
    _write_job(job_id, {
        'status': JOB_QUEUED,
        'upload_id': upload_id,
        'params': params,
        'public': bool(public),
        'owner_id': owner_id,
        'created': now,
        'updated': now,
    })
    return job_id


def enqueue_job(job_id):
    from .tasks import run_conversion_job
    try:
        run_conversion_job.apply_async(
            args=[job_id], queue=setting('FORMATCONVERTER_CELERY_QUEUE'))
    except Exception:
        logger.exception('formatconverter: no se pudo encolar el trabajo %s', job_id)
        update_job(job_id, status=JOB_ERROR, error='queue_unavailable', detail='')
        raise ConversionError('queue_unavailable', status=503)


def run_job(job_id):
    """Ejecuta un trabajo (lo llama la tarea de Celery)."""
    job = update_job(job_id, status=JOB_RUNNING)
    try:
        path, filename, mime, _out_dir = convert(job['upload_id'], **job['params'])
        update_job(job_id, status=JOB_DONE,
                   result=os.path.relpath(path, upload_dir(job['upload_id'])),
                   filename=filename, mime=mime)
    except ConversionError as ex:
        update_job(job_id, status=JOB_ERROR, error=ex.code, detail=ex.detail or '')
    except Exception as ex:  # el trabajo no puede quedarse en "running"
        logger.exception('formatconverter: fallo en el trabajo %s', job_id)
        timed_out = ex.__class__.__name__ in ('SoftTimeLimitExceeded', 'TimeLimitExceeded')
        update_job(job_id, status=JOB_ERROR,
                   error='gdal_timeout' if timed_out else 'internal_error', detail='')
        if timed_out:
            raise


def job_result(job_id):
    """(ruta, nombre, mime) del fichero de un trabajo terminado."""
    job = read_job(job_id)
    if job.get('status') != JOB_DONE:
        raise ConversionError('job_not_finished', status=409)
    base = upload_dir(job['upload_id'])
    path = os.path.realpath(os.path.join(base, job['result']))
    if not path.startswith(os.path.realpath(base) + os.sep) or not os.path.isfile(path):
        raise ConversionError('job_not_found', status=404)
    return path, job['filename'], job['mime']


# ---------------------------------------------------------------------------
# Inspección (ogrinfo)
# ---------------------------------------------------------------------------

FIELD_RE = re.compile(r'^([^\s=\[][^=\[]*?): (\w+(?:\(\w+\))?) \(')


def _decode(output):
    if isinstance(output, bytes):
        for enc in ('utf-8', 'latin-1'):
            try:
                return output.decode(enc)
            except UnicodeDecodeError:
                continue
    return output or ''


OGC_TO_EPSG = {'CRS84': 'EPSG:4326', 'CRS83': 'EPSG:4269', 'CRS27': 'EPSG:4267'}


def _top_level_epsg(wkt):
    """ID EPSG del propio CRS (nivel superior de la WKT), ignorando los anidados."""
    depth = 0
    i = 0
    while i < len(wkt):
        char = wkt[i]
        if char == '[':
            depth += 1
        elif char == ']':
            depth -= 1
        elif depth == 1 and wkt.startswith(('ID[', 'AUTHORITY['), i) and (i == 0 or wkt[i - 1] in ', \n'):
            match = re.match(r'(?:ID|AUTHORITY)\["EPSG",\s*"?(\d+)"?', wkt[i:])
            if match:
                return 'EPSG:%s' % match.group(1)
        i += 1
    return None


def _identify_srs(wkt):
    """
    EPSG de una WKT: el ID de nivel superior o, si GDAL no lo conserva (p. ej.
    .prj de ESRI o ejes lon/lat), la mejor coincidencia de pyproj.
    """
    epsg = _top_level_epsg(wkt)
    if epsg:
        return epsg
    try:
        from pyproj import CRS
        crs = CRS.from_wkt(wkt)
        code = crs.to_epsg(min_confidence=70)
        if code:
            return 'EPSG:%s' % code
        for match in crs.list_authority(min_confidence=70):
            if match.auth_name == 'OGC' and match.code in OGC_TO_EPSG:
                return OGC_TO_EPSG[match.code]
    except Exception as ex:  # pyproj ausente o WKT no interpretable
        logger.debug('formatconverter: SRS no identificado: %s', ex)
    return None


def _parse_layer_block(block):
    lines = block.split('\n')
    layer = {
        'name': lines[0].strip(),
        'geometry_type': None,
        'feature_count': None,
        'extent': None,
        'srs': None,
        'srs_name': None,
        'has_srs': False,
        'geometry_column': None,
        'fields': [],
    }
    in_srs = False
    srs_lines = []
    for raw in lines[1:]:
        line = raw.rstrip()
        if line.startswith('Geometry: '):
            geom = line[len('Geometry: '):].strip()
            layer['geometry_type'] = None if geom == 'None' else geom
        elif line.startswith('Feature Count: '):
            try:
                layer['feature_count'] = int(line.split(':', 1)[1])
            except ValueError:
                pass
        elif line.startswith('Extent: '):
            nums = re.findall(r'-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?', line)
            if len(nums) >= 4:
                layer['extent'] = [float(n) for n in nums[:4]]
        elif line.startswith('Layer SRS WKT:'):
            in_srs = True
            continue
        elif in_srs:
            if line == '(unknown)':
                in_srs = False
                continue
            if line and not line.startswith(' ') and '[' not in line:
                in_srs = False
            else:
                srs_lines.append(line.strip())
                continue
        if line.startswith('Geometry Column = '):
            layer['geometry_column'] = line.split('=', 1)[1].strip()
            continue
        match = FIELD_RE.match(line)
        if match and not line.startswith(('Data axis', 'Geometry', 'FID Column', 'Feature Count', 'Extent')):
            layer['fields'].append({'name': match.group(1), 'type': match.group(2)})
    if srs_lines:
        wkt = ''.join(srs_lines)
        layer['has_srs'] = True
        name = re.match(r'^\w+\["([^"]*)"', wkt)
        layer['srs_name'] = name.group(1) if name else None
        layer['srs'] = _identify_srs(wkt)
    return layer


def _sql_ident(name):
    return '"%s"' % str(name).replace('"', '""')


def _ogrinfo(path, label, **flags):
    gdaltools()
    from gdaltools import ogrinfocmd
    tool = ogrinfocmd.OgrInfo()
    tool.set_input(path)
    tool.set_flags(**flags)
    return _decode(_run(tool, label))


def _geometry_kinds(path, layer_name):
    """Tipos de geometría reales de una capa con geometría mixta ('Unknown (any)')."""
    sql = 'SELECT DISTINCT OGR_GEOMETRY FROM %s' % _sql_ident(layer_name)
    text = _ogrinfo(path, 'ogrinfo geometry kinds', sql=sql)
    kinds = re.findall(r'OGR_GEOMETRY \(String\) = (\w+)', text)
    return sorted(set(k.upper() for k in kinds))


WKT_NAMES = ('wkt', 'geom', 'geometry', 'the_geom', 'geometria', 'geometría', 'shape')
X_NAMES = ('x', 'lon', 'lng', 'long', 'longitude', 'longitud', 'coord_x', 'coordx', 'utm_x', 'easting', 'este')
Y_NAMES = ('y', 'lat', 'latitude', 'latitud', 'coord_y', 'coordy', 'utm_y', 'northing', 'norte')


def _geometry_candidates(fields):
    """Columnas que parecen contener la geometría de una tabla sin geometría."""
    by_lower = {f['name'].strip().lower(): f['name'] for f in fields}

    def first(names):
        return next((by_lower[n] for n in names if n in by_lower), None)

    return {'wkt': first(WKT_NAMES), 'x': first(X_NAMES), 'y': first(Y_NAMES)}


def _xml_attr(value):
    return (str(value).replace('&', '&amp;').replace('"', '&quot;')
            .replace('<', '&lt;').replace('>', '&gt;'))


def _geometry_spec(layer, raw):
    """Valida la definición de geometría por columnas que manda el cliente."""
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ConversionError('invalid_geometry_columns')
    names = {f['name'] for f in layer['fields']}
    mode = raw.get('type')
    if mode == 'xy' and raw.get('x') in names and raw.get('y') in names and raw.get('x') != raw.get('y'):
        return {'type': 'xy', 'x': raw['x'], 'y': raw['y']}
    if mode == 'wkt' and raw.get('field') in names:
        return {'type': 'wkt', 'field': raw['field']}
    raise ConversionError('invalid_geometry_columns')


def _geometry_vrt(path, layer_name, geometry, srs, work_dir):
    """
    VRT de OGR que añade la geometría a partir de columnas (X/Y o WKT) de una
    tabla (CSV, Excel, ODS...). Sin <Field>, conserva todos los campos.
    """
    os.makedirs(work_dir, exist_ok=True)
    if geometry['type'] == 'xy':
        geom_field = '<GeometryField encoding="PointFromColumns" x="%s" y="%s"/>' % (
            _xml_attr(geometry['x']), _xml_attr(geometry['y']))
        geom_type = 'wkbPoint'
    else:
        geom_field = '<GeometryField encoding="WKT" field="%s"/>' % _xml_attr(geometry['field'])
        geom_type = 'wkbUnknown'
    vrt = (
        '<OGRVRTDataSource>\n'
        '  <OGRVRTLayer name="%(name)s">\n'
        '    <SrcDataSource relativeToVRT="0">%(src)s</SrcDataSource>\n'
        '    <SrcLayer>%(name)s</SrcLayer>\n'
        '    <GeometryType>%(geom_type)s</GeometryType>\n'
        '    <LayerSRS>%(srs)s</LayerSRS>\n'
        '    %(geom_field)s\n'
        '  </OGRVRTLayer>\n'
        '</OGRVRTDataSource>\n'
    ) % {
        'name': _xml_attr(layer_name),
        'src': _xml_attr(os.path.abspath(path)),
        'geom_type': geom_type,
        'srs': _xml_attr(srs),
        'geom_field': geom_field,
    }
    vrt_path = os.path.join(work_dir, '%s_%s.vrt' % (safe_name(layer_name), uuid.uuid4().hex[:8]))
    with open(vrt_path, 'w', encoding='utf-8') as fh:
        fh.write(vrt)
    return vrt_path


# ---------------------------------------------------------------------------
# .prj de un DXF
# ---------------------------------------------------------------------------
# DXF no guarda el sistema de referencia y GDAL no lee un .prj al lado (a
# diferencia del Shapefile). Para que la ida y vuelta no pierda el dato, al
# exportar a DXF se entrega un .prj y, al subir un DXF con su .prj, se usa.

def _sidecar_prj(path):
    """.prj del mismo nombre que el fichero (o el único .prj de la carpeta)."""
    if not os.path.isfile(path):
        return None
    directory = os.path.dirname(path)
    stem = os.path.splitext(os.path.basename(path))[0].lower()
    prjs = [name for name in os.listdir(directory) if name.lower().endswith('.prj')]
    same = [name for name in prjs if os.path.splitext(name)[0].lower() == stem]
    chosen = same[0] if same else (prjs[0] if len(prjs) == 1 else None)
    return os.path.join(directory, chosen) if chosen else None


def _sidecar_srs(path):
    """(EPSG, nombre) del .prj que acompaña al fichero, o (None, None)."""
    prj = _sidecar_prj(path)
    if not prj:
        return None, None
    try:
        if os.path.getsize(prj) > 64 * 1024:
            return None, None
        with open(prj, encoding='utf-8', errors='replace') as fh:
            wkt = fh.read().strip()
    except OSError:
        return None, None
    epsg = _identify_srs(wkt) if wkt else None
    if not epsg:
        return None, None
    name = re.match(r'^\w+\["([^"]*)"', wkt)
    return epsg, (name.group(1) if name else None)


def _write_prj(prj_path, srs):
    """Escribe un .prj (WKT de ESRI, el que entienden CAD y SIG) para un EPSG."""
    try:
        from pyproj import CRS
        crs = CRS.from_user_input(srs)
        try:
            wkt = crs.to_wkt('WKT1_ESRI')
        except Exception:
            wkt = crs.to_wkt('WKT1_GDAL')
    except Exception as ex:
        logger.warning('formatconverter: no se ha podido escribir el .prj de %s: %s', srs, ex)
        return False
    with open(prj_path, 'w', encoding='utf-8') as fh:
        fh.write(wkt)
    return True


def _source_srs(layer, s_srs):
    """SRS de origen que hay que indicar a GDAL para una capa."""
    if layer.get('sidecar_srs'):
        return layer['sidecar_srs']
    return None if layer['has_srs'] else s_srs


# ---------------------------------------------------------------------------
# Codificación de los datos alfanuméricos
# ---------------------------------------------------------------------------
# Solo Shapefile (.dbf) y CSV pueden no declarar cómo está codificado el texto.
# 'auto': lo que detecta GDAL (en Shapefile, el .cpg/LDID o, si no hay, la
# comprobación de _ensure_shapefile_encoding).
ENCODINGS = {
    'auto': None,
    'utf-8': 'UTF-8',
    'iso-8859-1': 'ISO-8859-1',
    'windows-1252': 'CP1252',
}
ENCODING_DRIVERS = ('ESRI Shapefile', 'CSV')


def _encoding_kind(path):
    """'shp', 'csv' o None según el dataset subido."""
    if os.path.isdir(path):
        return 'shp'
    ext = os.path.splitext(path)[1].lower()
    if ext in ('.shp', '.dbf'):
        return 'shp'
    if ext == '.csv':
        return 'csv'
    return None


def validate_encoding(value):
    key = str(value or 'auto').strip().lower()
    if key not in ENCODINGS:
        raise ConversionError('invalid_encoding')
    return key


@contextlib.contextmanager
def encoded_source(path, encoding, work_dir):
    """
    Ruta del dataset leído con la codificación indicada. Shapefile: opción
    SHAPE_ENCODING de GDAL. CSV: GDAL lo lee siempre como UTF-8, así que se usa
    una copia recodificada a UTF-8 en work_dir (que se borra al salir).
    """
    charset = ENCODINGS[validate_encoding(encoding)]
    kind = _encoding_kind(path)
    if not charset or not kind:
        yield path
        return
    token = None
    copy_dir = None
    try:
        if kind == 'shp':
            token = _EXTRA_CONFIG.set({'SHAPE_ENCODING': charset})
            yield path
            return
        copy_dir = os.path.join(work_dir, 'enc_' + uuid.uuid4().hex)
        os.makedirs(copy_dir)
        folder = os.path.dirname(path)
        stem = os.path.splitext(os.path.basename(path))[0].lower()
        for name in os.listdir(folder):  # .csvt, .prj... del mismo nombre
            if os.path.splitext(name)[0].lower() == stem and name != os.path.basename(path):
                shutil.copy2(os.path.join(folder, name), os.path.join(copy_dir, name))
        target = os.path.join(copy_dir, os.path.basename(path))
        with open(path, 'r', encoding=charset, errors='replace', newline='') as src, \
                open(target, 'w', encoding='utf-8', newline='') as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)
        yield target
    finally:
        if token is not None:
            _EXTRA_CONFIG.reset(token)
        if copy_dir:
            shutil.rmtree(copy_dir, ignore_errors=True)


def inspect_dataset(path):
    text = _ogrinfo(path, 'ogrinfo', readonly=True, alltables=True, summary=True)
    driver = None
    match = re.search(r"using driver `([^']+)'", text)
    if match:
        driver = match.group(1)
    blocks = text.split('\nLayer name: ')[1:]
    layers = [_parse_layer_block(block) for block in blocks]
    for layer in layers:
        if not layer['geometry_type'] and layer['fields']:
            layer['geometry_candidates'] = _geometry_candidates(layer['fields'])
        geom = (layer['geometry_type'] or '').lower()
        if geom.startswith('unknown') or geom.startswith('geometry'):
            try:
                layer['geometry_kinds'] = _geometry_kinds(path, layer['name'])
            except ConversionError:
                layer['geometry_kinds'] = None
            if layer['geometry_kinds'] == [] and layer['feature_count']:
                # Todas las geometrías son nulas (p. ej. GeoJSON exportado sin
                # geometría): es una tabla, sin columna WKT al pasarla a CSV
                layer['geometry_type'] = None
                layer['geometry_candidates'] = _geometry_candidates(layer['fields'])
            elif layer['geometry_kinds'] is None:
                layer['geometry_kinds'] = []
    if not layers:
        raise ConversionError('no_layers')
    if driver == 'DXF' and any(l['geometry_type'] and not l['has_srs'] for l in layers):
        epsg, srs_name = _sidecar_srs(path)
        if epsg:
            for layer in layers:
                if not layer['has_srs']:
                    layer.update(has_srs=True, srs=epsg, srs_name=srs_name or epsg,
                                 sidecar_srs=epsg)
    return {'driver': driver, 'layers': layers,
            'encoding_selectable': driver in ENCODING_DRIVERS}


# ---------------------------------------------------------------------------
# Conversión (ogr2ogr)
# ---------------------------------------------------------------------------

def _ogr2ogr(src, out_path, driver, in_table=None, out_table=None, sql=None,
             s_srs=None, t_srs=None, lco=None, update=False, geom_type=None):
    gt = gdaltools()
    tool = gt.ogr2ogr()
    tool.set_input(src, table_name=None if sql else in_table, srs=s_srs)
    tool.set_output(out_path, file_type=driver, table_name=out_table, srs=t_srs)
    if update:
        tool.set_output_mode(layer_mode=tool.MODE_LAYER_CREATE,
                             data_source_mode=tool.MODE_DS_UPDATE)
    if sql:
        tool.set_sql(sql)
    if lco:
        tool.layer_creation_options = dict(lco)
    if geom_type:
        tool.geom_type = geom_type
    tool.config_options = dict(SAFE_CONFIG_OPTIONS)
    _run(tool, 'ogr2ogr %s' % driver)


def _layer_sql(layer_name, kinds=None):
    sql = 'SELECT * FROM %s' % _sql_ident(layer_name)
    if kinds:
        sql += ' WHERE OGR_GEOMETRY IN (%s)' % ', '.join("'%s'" % k for k in kinds)
    return sql


def _validate_srs(value, code):
    if not value:
        return None
    value = str(value).strip().upper()
    if value.isdigit():
        value = 'EPSG:' + value
    if not SRS_RE.match(value):
        raise ConversionError(code)
    return value


# Límites del formato Excel 97-2003 (BIFF8).
XLS_MAX_ROWS = 65536
XLS_MAX_COLS = 256
XLS_MAX_CELL_CHARS = 32767


def _xlsx_to_xls(xlsx_path, xls_path):
    """Pasa a Excel 97-2003 el libro XLSX generado con gdaltools, hoja a hoja."""
    import datetime
    import openpyxl
    import xlwt

    source = openpyxl.load_workbook(xlsx_path, read_only=True)
    book = xlwt.Workbook(encoding='utf-8')
    date_style = xlwt.easyxf(num_format_str='YYYY-MM-DD')
    datetime_style = xlwt.easyxf(num_format_str='YYYY-MM-DD HH:MM:SS')
    try:
        for ws in source.worksheets:
            if (ws.max_row or 0) > XLS_MAX_ROWS:
                raise ConversionError('xls_too_many_rows')
            if (ws.max_column or 0) > XLS_MAX_COLS:
                raise ConversionError('xls_too_many_columns')
            sheet = book.add_sheet(ws.title[:31])
            for r, row in enumerate(ws.iter_rows(values_only=True)):
                for c, value in enumerate(row):
                    if value is None:
                        continue
                    if isinstance(value, datetime.datetime):
                        sheet.write(r, c, value, datetime_style)
                    elif isinstance(value, datetime.date):
                        sheet.write(r, c, value, date_style)
                    elif isinstance(value, (int, float, bool)):
                        sheet.write(r, c, value)
                    else:
                        sheet.write(r, c, str(value)[:XLS_MAX_CELL_CHARS])
    finally:
        source.close()
    book.save(xls_path)


def _zip_dir(directory, zip_path):
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as archive:
        for root, _, files in os.walk(directory):
            for name in sorted(files):
                full = os.path.join(root, name)
                archive.write(full, os.path.relpath(full, directory))


def convert(upload_id, output_format, layer_names=None, t_srs=None, s_srs=None,
            options=None):
    """
    Convierte las capas pedidas. Devuelve (ruta_fichero, nombre_descarga, mime).
    El fichero está en una carpeta de salida propia que el llamador debe borrar.
    """
    options = options or {}
    path, base_name = source_path(upload_id)
    with encoded_source(path, options.get('encoding'), upload_dir(upload_id)) as source:
        if output_format == 'shp' and (_EXTRA_CONFIG.get() or {}).get('SHAPE_ENCODING'):
            # SHAPE_ENCODING de GDAL afecta también a la escritura: el Shapefile de
            # salida quedaría en esa codificación con un .cpg UTF-8. Se lee primero a
            # un GeoPackage temporal y se convierte desde él, sin la opción.
            tmp_dir = os.path.join(upload_dir(upload_id), 'enc_' + uuid.uuid4().hex)
            os.makedirs(tmp_dir)
            token = None
            try:
                gpkg = os.path.join(tmp_dir, 'data.gpkg')
                names = [layer['name'] for layer in inspect_dataset(source)['layers']]
                for index, name in enumerate(names):
                    _ogr2ogr(source, gpkg, 'GPKG', in_table=name, out_table=name,
                             update=index > 0)
                token = _EXTRA_CONFIG.set(None)
                return _convert(upload_id, gpkg, base_name, output_format, layer_names,
                                t_srs, s_srs, options)
            finally:
                if token is not None:
                    _EXTRA_CONFIG.reset(token)
                shutil.rmtree(tmp_dir, ignore_errors=True)
        return _convert(upload_id, source, base_name, output_format, layer_names,
                        t_srs, s_srs, options)


def _convert(upload_id, path, base_name, output_format, layer_names, t_srs, s_srs, options):
    spec = fmt.OUTPUT_FORMATS.get(output_format)
    if not spec:
        raise ConversionError('unsupported_output')
    info = inspect_dataset(path)
    available = [layer['name'] for layer in info['layers']]
    selected = [name for name in (layer_names or available) if name in available]
    if not selected:
        raise ConversionError('no_layers_selected')
    layers = {layer['name']: layer for layer in info['layers'] if layer['name'] in selected}

    t_srs = _validate_srs(spec.get('fixed_srs') or t_srs, 'invalid_target_srs')
    s_srs = _validate_srs(s_srs, 'invalid_source_srs')

    ensure_disk_room()
    out_dir = os.path.join(upload_dir(upload_id), 'out_' + uuid.uuid4().hex)
    files_dir = os.path.join(out_dir, 'files')
    os.makedirs(files_dir)
    driver, ext = spec['driver'], spec['ext']

    # Origen de cada capa: el fichero subido o, si la geometría sale de columnas
    # de una tabla, un VRT que la construye con el SRS de origen indicado.
    sources = {}
    geometry_options = options.get('geometry') or {}
    for name in selected:
        layer = layers[name]
        geometry = None
        if not layer['geometry_type']:
            geometry = _geometry_spec(layer, geometry_options.get(name))
        if geometry:
            if not s_srs:
                shutil.rmtree(out_dir, ignore_errors=True)
                raise ConversionError('source_srs_required')
            vrt = _geometry_vrt(path, name, geometry, s_srs, os.path.join(out_dir, 'vrt'))
            layer = dict(layer, has_srs=True,
                         geometry_type='Point' if geometry['type'] == 'xy' else 'Unknown (any)')
            if geometry['type'] == 'wkt':
                layer['geometry_kinds'] = _geometry_kinds(vrt, name)
            layers[name] = layer
            sources[name] = (vrt, None)
        else:
            # el SRS indicado solo se aplica a las capas que no traen el suyo
            sources[name] = (path, _source_srs(layer, s_srs))
    uses_vrt = any(src != path for src, _ in sources.values())

    if t_srs and any(layers[name]['geometry_type'] and not layers[name]['has_srs'] and not s_srs
                     for name in selected):
        shutil.rmtree(out_dir, ignore_errors=True)
        raise ConversionError('source_srs_required')

    lco = dict(spec.get('lco') or {})
    if output_format == 'csv':
        sep = fmt.CSV_SEPARATORS.get(options.get('separator') or 'comma')
        if not sep:
            raise ConversionError('invalid_option')
        lco['SEPARATOR'] = sep

    def layer_lco(layer):
        result = dict(lco)
        if layer['geometry_type'] and spec.get('geometry_lco'):
            result.update(spec['geometry_lco'])
        return result

    produced = []  # rutas dentro de files_dir

    if spec.get('wkt'):
        # XLSX / ODS descartan la geometría: CSV intermedio con WKT (+ .csvt para
        # conservar cabecera y tipos) y después al libro, una hoja por capa.
        tmp_dir = os.path.join(out_dir, 'csv')
        os.makedirs(tmp_dir)
        legacy = spec.get('legacy_xls')
        target = os.path.join(tmp_dir if legacy else files_dir,
                              '%s.%s' % (base_name, 'xlsx' if legacy else ext))
        for index, name in enumerate(selected):
            layer = layers[name]
            sheet = safe_name(name)[:31]
            csv_path = os.path.join(tmp_dir, sheet + '.csv')
            csv_lco = {'CREATE_CSVT': 'YES'}
            if layer['geometry_type'] and not legacy:
                csv_lco['GEOMETRY'] = 'AS_WKT'
            src, src_srs = sources[name]
            _ogr2ogr(src, csv_path, 'CSV', in_table=name, s_srs=src_srs, t_srs=t_srs, lco=csv_lco)
            _ogr2ogr(csv_path, target, driver, in_table=sheet, out_table=sheet,
                     update=index > 0)
        if legacy:
            xls_path = os.path.join(files_dir, '%s.%s' % (base_name, ext))
            try:
                _xlsx_to_xls(target, xls_path)
            except ConversionError:
                shutil.rmtree(out_dir, ignore_errors=True)
                raise
            target = xls_path
        produced.append(target)
    elif spec['multi_layer']:
        target = os.path.join(files_dir, '%s.%s' % (base_name, ext))
        if len(selected) == len(available) and not uses_vrt:
            # todas las capas en una sola ejecución (KML / GML no admiten -update)
            sidecar = next((l['sidecar_srs'] for l in layers.values() if l.get('sidecar_srs')), None)
            _ogr2ogr(path, target, driver, s_srs=sidecar or s_srs, t_srs=t_srs, lco=lco)
            produced.append(target)
        elif output_format == 'gpkg':
            for index, name in enumerate(selected):
                src, src_srs = sources[name]
                _ogr2ogr(src, target, driver, in_table=name, out_table=name,
                         s_srs=src_srs, t_srs=t_srs, lco=lco, update=index > 0)
            produced.append(target)
        else:
            for name in selected:
                out = os.path.join(files_dir, '%s.%s' % (safe_name(name), ext))
                src, src_srs = sources[name]
                _ogr2ogr(src, out, driver, in_table=name, out_table=name,
                         s_srs=src_srs, t_srs=t_srs, lco=lco)
                produced.append(out)
    else:
        for name in selected:
            layer = layers[name]
            parts = [(safe_name(name), None)]
            if spec.get('single_geom') and layer.get('geometry_kinds'):
                kinds = set(layer['geometry_kinds'])
                families = [(suffix, [k for k in members if k in kinds])
                            for suffix, members in fmt.GEOMETRY_FAMILIES]
                families = [(s, k) for s, k in families if k]
                if len(families) > 1:
                    parts = [('%s_%s' % (safe_name(name), suffix), list(members))
                             for suffix, members in fmt.GEOMETRY_FAMILIES
                             if set(members) & kinds]
            for out_name, kinds in parts:
                out = os.path.join(files_dir, '%s.%s' % (out_name, ext))
                sql = _layer_sql(name, kinds) if kinds else None
                src, src_srs = sources[name]
                _ogr2ogr(src, out, driver, in_table=name, out_table=out_name, sql=sql,
                         s_srs=src_srs, t_srs=t_srs, lco=layer_lco(layer),
                         geom_type='PROMOTE_TO_MULTI' if kinds else None)
                produced.append(out)

    if not os.listdir(files_dir):
        raise ConversionError('empty_result')

    extra_files = False
    if output_format == 'dxf':
        # DXF no guarda el SRS: se entrega un .prj al lado, dentro de un ZIP
        for out in produced:
            name = os.path.splitext(os.path.basename(out))[0]
            layer = next((layers[n] for n in selected if safe_name(n) == name),
                         layers[selected[0]] if len(selected) == 1 else None)
            out_srs = t_srs
            if not out_srs and layer is not None:
                out_srs = layer.get('srs') if layer['has_srs'] else s_srs
            if out_srs and _write_prj(os.path.splitext(out)[0] + '.prj', out_srs):
                extra_files = True

    if spec.get('always_zip') or len(produced) > 1 or extra_files:
        zip_path = os.path.join(out_dir, '%s_%s.zip' % (base_name, output_format))
        _zip_dir(files_dir, zip_path)
        return zip_path, os.path.basename(zip_path), 'application/zip', out_dir
    single = produced[0]
    return single, os.path.basename(single), spec['mime'], out_dir


def preview(upload_id, layer_name, s_srs=None, geometry=None, encoding=None):
    """GeoJSON (EPSG:4326) con los primeros elementos de una capa, para el mapa."""
    path, _ = source_path(upload_id)
    with encoded_source(path, encoding, upload_dir(upload_id)) as source:
        return _preview(upload_id, source, layer_name, s_srs, geometry)


def inspect_upload(upload_id, encoding=None):
    """Capas y campos de una subida, leídos con la codificación indicada."""
    path, _ = source_path(upload_id)
    with encoded_source(path, encoding, upload_dir(upload_id)) as source:
        return inspect_dataset(source)


DATA_PREVIEW_ROWS = 50


def data_rows(upload_id, layer_name, encoding=None, limit=DATA_PREVIEW_ROWS):
    """Primeras filas (solo atributos) de una capa, para revisar los datos."""
    path, _ = source_path(upload_id)
    with encoded_source(path, encoding, upload_dir(upload_id)) as source:
        info = inspect_dataset(source)
        layer = next((l for l in info['layers'] if l['name'] == layer_name), None)
        if layer is None:
            raise ConversionError('layer_not_found', status=404)
        out_dir = os.path.join(upload_dir(upload_id), 'data_' + uuid.uuid4().hex)
        os.makedirs(out_dir)
        try:
            out = os.path.join(out_dir, 'data.geojson')
            _ogr2ogr(source, out, 'GeoJSON', out_table='data',
                     sql='%s LIMIT %d' % (_layer_sql(layer_name), int(limit)),
                     geom_type='NONE')
            with open(out, 'rb') as fh:
                raw = fh.read()
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        text = raw.decode('latin-1')
    features = json.loads(text).get('features') or []
    return {
        'layer': layer_name,
        'fields': [field['name'] for field in layer['fields']],
        'rows': [feature.get('properties') or {} for feature in features],
        'total': layer['feature_count'],
        'limit': int(limit),
    }


def _preview(upload_id, path, layer_name, s_srs, geometry):
    info = inspect_dataset(path)
    layer = next((l for l in info['layers'] if l['name'] == layer_name), None)
    if layer is None:
        raise ConversionError('layer_not_found', status=404)
    s_srs = _validate_srs(s_srs, 'invalid_source_srs')
    geometry = _geometry_spec(layer, geometry) if not layer['geometry_type'] else None
    if not layer['geometry_type'] and not geometry:
        return None
    if (geometry or not layer['has_srs']) and not s_srs:
        raise ConversionError('source_srs_required')
    out_dir = os.path.join(upload_dir(upload_id), 'preview_' + uuid.uuid4().hex)
    os.makedirs(out_dir)
    try:
        src, src_srs = path, _source_srs(layer, s_srs)
        if geometry:
            src, src_srs = _geometry_vrt(path, layer_name, geometry, s_srs, out_dir), None
        out = os.path.join(out_dir, 'preview.geojson')
        limit = int(setting('FORMATCONVERTER_PREVIEW_LIMIT'))
        _ogr2ogr(src, out, 'GeoJSON', out_table='preview',
                 sql='%s LIMIT %d' % (_layer_sql(layer_name), limit),
                 s_srs=src_srs, t_srs='EPSG:4326')
        with open(out, 'rb') as fh:
            raw = fh.read()
        try:
            return raw.decode('utf-8')
        except UnicodeDecodeError:
            return raw.decode('latin-1')
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)
