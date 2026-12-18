# -*- coding: utf-8 -*-
"""Datos alfanuméricos de Catastro para el nodo «Datos catastrales» (trans_CadastralData).

Consulta el servicio público Consulta_DNPRC de la Sede Electrónica del Catastro (sin credenciales) y extrae
los campos que elige el usuario. Sin dependencias de Django: lo usan el nodo (etl_tasks) y la vista de prueba.

Formatos de respuesta (comprobados):
- 1 inmueble (control/cudnp = 1): bico/bi (+ finca, lcons y, en rústico, lspr con los cultivos).
- Varios inmuebles (referencia de 14 caracteres en división horizontal o parcela rústica con vivienda):
  lrcdnp/rcdnp*, solo con rc, dt y debi. Los números se suman y los textos se unen con «; ».
- Error: HTTP 200 con control/cuerr y lerr/err/des.
"""

import re
import time
import xml.etree.ElementTree as ElementTree

import requests

DEFAULT_URL_API = 'https://ovc.catastro.meh.es/OVCServWeb/OVCWcfCallejero'
DNPRC_PATH = '/COVCCallejero.svc/rest/Consulta_DNPRC'
TIMEOUT = (5, 30)
ATTEMPTS = 2
RETRY_DELAY = 1

# Referencia de parcela (14) con o sin la del inmueble (+ 4 de cargo y 2 de control)
# (5 dígitos de provincia+municipio o de manzana; descarta palabras sueltas como nombres de calle)
FULL_REF_RE = re.compile(r'^[0-9]{5}[0-9A-Z]{9}(?:[0-9]{4}[A-Z]{2})?$')
REF_SEPARATORS = re.compile(r'[;|,/\n]')
# Número con punto de miles y coma decimal opcional: «1.611», «12.345,5»
THOUSANDS_RE = re.compile(r'^-?[0-9]{1,3}(?:\.[0-9]{3})+(?:,[0-9]+)?$')
PATH_RE = re.compile(r'^[a-z0-9_]+(?:/[a-z0-9_]+)*$')
COLUMN_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,62}$')

NUMBER = 'number'
TEXT = 'text'

URBAN = 'urban'
RUSTIC = 'rustic'
BOTH = 'both'

# Grupos del catálogo (msgid en inglés; la vista los traduce)
GROUP_PROPERTY = 'Property'
GROUP_PARCEL = 'Parcel'
GROUP_BUILDINGS = 'Buildings'
GROUP_CROPS = 'Crops (rustic)'
GROUP_QUERY = 'Query'


class CatastroError(Exception):
    """Catastro no ha podido responder (red, HTTP o XML ilegible)."""


# --------------------------------------------------------------------------------------------------
# Lectura del XML
# --------------------------------------------------------------------------------------------------

def parse(content):
    """XML de Catastro → árbol sin espacios de nombres."""
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as exc:
        raise CatastroError('Respuesta de Catastro ilegible: %s' % exc)
    for el in root.iter():
        if isinstance(el.tag, str) and '}' in el.tag:
            el.tag = el.tag.rsplit('}', 1)[1]
    return root


def _text(el, path):
    found = el.find(path) if el is not None else None
    if found is None or found.text is None:
        return None
    value = found.text.strip()
    return value or None


def _texts(el, path):
    if el is None:
        return []
    return [f.text.strip() for f in el.findall(path) if f.text and f.text.strip()]


def to_number(value):
    """«19,400000» / «115» / «1.611» → float; lo que no sea número → None.

    En la lista de varios inmuebles (lrcdnp) Catastro escribe las superficies con punto de miles
    («1.611» = 1611 m²; con un inmueble da «1611»). Los decimales van con coma, así que un valor con
    grupos de tres cifras separados por punto se lee como punto de miles.
    """
    if value is None:
        return None
    text = str(value).strip()
    if THOUSANDS_RE.match(text):
        text = text.replace('.', '')
    try:
        return float(text.replace(',', '.'))
    except ValueError:
        return None


def _fmt_number(value):
    number = to_number(value)
    if number is None:
        return value
    return ('%d' % number) if number == int(number) else ('%s' % number)


def error_of(root):
    """Mensaje de error funcional de Catastro (lerr) o None."""
    if root is None or root.find('lerr') is None:
        return None
    return _text(root, 'lerr/err/des') or 'Error en la respuesta de Catastro'


def units_of(root):
    """Elementos con los datos de cada inmueble: bico/bi (uno) o lrcdnp/rcdnp (varios)."""
    if root is None:
        return []
    bi = root.find('bico/bi')
    if bi is not None:
        return [bi]
    return root.findall('lrcdnp/rcdnp')


def _unit_ref(unit):
    rc = unit.find('idbi/rc')
    if rc is None:
        rc = unit.find('rc')
    if rc is None:
        return None
    parts = [_text(rc, tag) or '' for tag in ('pc1', 'pc2', 'car', 'cc1', 'cc2')]
    return ''.join(parts) or None


def _unit_class(unit):
    """UR / RU: lo da Catastro con 1 inmueble; en la lista se deduce de la referencia."""
    cn = _text(unit, 'idbi/cn')
    if cn:
        return cn
    ref = _unit_ref(unit)
    if ref and len(ref) >= 6:
        return 'RU' if ref[5].isalpha() else 'UR'
    return None


def _unit_address(unit):
    ldt = _text(unit, 'ldt')
    if ldt:
        return ldt
    dir_ = unit.find('dt/locs/lous/lourb/dir')
    if dir_ is None:
        dir_ = unit.find('.//lourb/dir')
    if dir_ is None:
        return None
    parts = [_text(dir_, tag) for tag in ('tv', 'nv', 'pnp')]
    return ' '.join(p for p in parts if p) or None


def _unit_ine(unit):
    cp = _text(unit, 'dt/loine/cp')
    cm = _text(unit, 'dt/loine/cm')
    if not cp or not cm:
        return None
    return cp.zfill(2) + cm.zfill(3)


def _list_detail(items, label_path, value_path):
    parts = []
    for item in items:
        label = _text(item, label_path)
        value = _text(item, value_path)
        if label is None and value is None:
            continue
        parts.append('%s: %s m²' % (label or '?', _fmt_number(value) if value else '?'))
    return '; '.join(parts) or None


def _sum(values):
    numbers = [to_number(v) for v in values]
    numbers = [n for n in numbers if n is not None]
    return sum(numbers) if numbers else None


# --------------------------------------------------------------------------------------------------
# Catálogo
# --------------------------------------------------------------------------------------------------
# level 'unit': se lee de cada inmueble y se resume con agg ('sum', 'min', 'join').
# level 'root': se lee de la respuesta completa (parcela, construcciones, cultivos y consulta);
#   solo viene cuando Catastro devuelve un único inmueble.

def _field(key, label, type_, group, scope, level, getter, agg=None):
    return {
        'key': key, 'label': label, 'type': type_, 'group': group, 'scope': scope,
        'level': level, 'get': getter, 'agg': agg or ('sum' if type_ == NUMBER else 'join'),
    }


CATALOG = [
    # Inmueble
    _field('clase', 'Class (UR urban, RU rustic)', TEXT, GROUP_PROPERTY, BOTH, 'unit', _unit_class),
    _field('refcat', 'Full cadastral reference', TEXT, GROUP_PROPERTY, BOTH, 'unit', _unit_ref),
    _field('provincia', 'Province', TEXT, GROUP_PROPERTY, BOTH, 'unit', lambda u: _text(u, 'dt/np')),
    _field('municipio', 'Municipality', TEXT, GROUP_PROPERTY, BOTH, 'unit', lambda u: _text(u, 'dt/nm')),
    _field('cod_ine', 'Municipality INE code', TEXT, GROUP_PROPERTY, BOTH, 'unit', _unit_ine),
    _field('direccion', 'Address', TEXT, GROUP_PROPERTY, BOTH, 'unit', _unit_address),
    _field('cod_postal', 'Postal code', TEXT, GROUP_PROPERTY, BOTH, 'unit', lambda u: _text(u, './/lourb/dp')),
    _field('escalera', 'Staircase', TEXT, GROUP_PROPERTY, URBAN, 'unit', lambda u: _text(u, './/lourb/loint/es')),
    _field('planta', 'Floor', TEXT, GROUP_PROPERTY, URBAN, 'unit', lambda u: _text(u, './/lourb/loint/pt')),
    _field('puerta', 'Door', TEXT, GROUP_PROPERTY, URBAN, 'unit', lambda u: _text(u, './/lourb/loint/pu')),
    _field('uso', 'Main use', TEXT, GROUP_PROPERTY, BOTH, 'unit', lambda u: _text(u, 'debi/luso')),
    _field('sup_const', 'Built area (m²)', NUMBER, GROUP_PROPERTY, BOTH, 'unit', lambda u: _text(u, 'debi/sfc')),
    _field('coef_part', 'Participation coefficient (%)', NUMBER, GROUP_PROPERTY, URBAN, 'unit',
           lambda u: _text(u, 'debi/cpt')),
    _field('anyo_const', 'Year of construction', NUMBER, GROUP_PROPERTY, BOTH, 'unit',
           lambda u: _text(u, 'debi/ant'), agg='min'),
    _field('poligono', 'Polygon', TEXT, GROUP_PROPERTY, RUSTIC, 'unit', lambda u: _text(u, './/lorus/cpp/cpo')),
    _field('parcela', 'Parcel', TEXT, GROUP_PROPERTY, RUSTIC, 'unit', lambda u: _text(u, './/lorus/cpp/cpa')),
    _field('paraje', 'Place name', TEXT, GROUP_PROPERTY, RUSTIC, 'unit', lambda u: _text(u, './/lorus/npa')),
    # Parcela
    _field('sup_suelo', 'Land area of the parcel (m²)', NUMBER, GROUP_PARCEL, BOTH, 'root',
           lambda r: _text(r, 'bico/finca/dff/ss')),
    _field('tipo_finca', 'Parcel type', TEXT, GROUP_PARCEL, BOTH, 'root', lambda r: _text(r, 'bico/finca/ltp')),
    _field('dir_parc', 'Parcel address', TEXT, GROUP_PARCEL, BOTH, 'root', lambda r: _text(r, 'bico/finca/ldt')),
    _field('cartograf', 'Cadastral map link', TEXT, GROUP_PARCEL, BOTH, 'root',
           lambda r: _text(r, 'bico/finca/infgraf/igraf')),
    # Construcciones
    _field('n_constr', 'Number of buildings', NUMBER, GROUP_BUILDINGS, BOTH, 'root',
           lambda r: len(r.findall('bico/lcons/cons')) if r.find('bico') is not None else None),
    _field('sup_constr', 'Total area of buildings (m²)', NUMBER, GROUP_BUILDINGS, BOTH, 'root',
           lambda r: _sum(_texts(r, 'bico/lcons/cons/dfcons/stl'))),
    _field('det_constr', 'Buildings detail (use: m²)', TEXT, GROUP_BUILDINGS, BOTH, 'root',
           lambda r: _list_detail(r.findall('bico/lcons/cons'), 'lcd', 'dfcons/stl')),
    # Cultivos (rústico)
    _field('n_cultivos', 'Number of crop subparcels', NUMBER, GROUP_CROPS, RUSTIC, 'root',
           lambda r: len(r.findall('bico/lspr/spr')) if r.find('bico/lspr') is not None else None),
    _field('sup_cultiv', 'Total area of crops (m²)', NUMBER, GROUP_CROPS, RUSTIC, 'root',
           lambda r: _sum(_texts(r, 'bico/lspr/spr/dspr/ssp'))),
    _field('det_cultiv', 'Crops detail (crop: m²)', TEXT, GROUP_CROPS, RUSTIC, 'root',
           lambda r: _list_detail(r.findall('bico/lspr/spr'), 'dspr/dcc', 'dspr/ssp')),
    # Consulta
    _field('n_inmueb', 'Number of properties returned', NUMBER, GROUP_QUERY, BOTH, 'root',
           lambda r: _text(r, 'control/cudnp')),
    _field('error_cat', 'Cadastre error message', TEXT, GROUP_QUERY, BOTH, 'root', error_of, agg='join'),
]

CATALOG_BY_KEY = {f['key']: f for f in CATALOG}


def catalog_for_client():
    """Catálogo sin las funciones, para la ventana del nodo (las etiquetas se traducen en la vista)."""
    return [{k: f[k] for k in ('key', 'label', 'type', 'group', 'scope')} for f in CATALOG]


# --------------------------------------------------------------------------------------------------
# Referencias y campos elegidos
# --------------------------------------------------------------------------------------------------

def extract_refs(value):
    """Referencias catastrales de un valor.

    Puede traer varias, separadas por «;», «,», «|», «/», saltos de línea o solo espacios, y cada una
    puede venir partida en grupos («0367001 XJ0106E 0005 TA», «0367001-XJ0106E-0005-TA»).
    """
    if value is None:
        return []
    refs = []
    for token in REF_SEPARATORS.split(str(value).upper()):
        for ref in _refs_in_words(re.findall(r'[0-9A-Z]+', token)):
            if ref not in refs:
                refs.append(ref)
    return refs


def _refs_in_words(words):
    """Une palabras alfanuméricas seguidas mientras formen una referencia (prefiere la de 20 a la de 14).

    Así «REF1 REF2» da dos referencias y «0367001 XJ0106E 0005 TA» una.
    """
    found = []
    i = 0
    while i < len(words):
        best = None
        joined = ''
        for j in range(i, len(words)):
            joined += words[j]
            if len(joined) > 20:
                break
            if FULL_REF_RE.match(joined):
                best = (j, joined)
                if len(joined) == 20:
                    break
        if best:
            found.append(best[1])
            i = best[0] + 1
        else:
            i += 1
    return found


def is_valid_ref(value):
    return bool(value) and bool(FULL_REF_RE.match(value))


def normalize_fields(fields):
    """Valida la lista de campos del nodo: [{key | path, column}] → [{key, path, column, type}]."""
    if not isinstance(fields, list) or not fields:
        raise ValueError('Datos catastrales: elige al menos un dato de Catastro.')
    result = []
    columns = set()
    for item in fields:
        if not isinstance(item, dict):
            raise ValueError('Datos catastrales: campo mal definido: %r' % (item,))
        column = str(item.get('column') or '').strip()
        if not COLUMN_RE.match(column):
            raise ValueError('Datos catastrales: nombre de columna no válido: "%s".' % column)
        if column.lower() in columns:
            raise ValueError('Datos catastrales: la columna "%s" está repetida.' % column)
        columns.add(column.lower())
        key = item.get('key')
        path = item.get('path')
        if key:
            if key not in CATALOG_BY_KEY:
                raise ValueError('Datos catastrales: dato desconocido "%s".' % key)
            result.append({'key': key, 'path': None, 'column': column, 'type': CATALOG_BY_KEY[key]['type']})
        elif path:
            path = str(path).strip().strip('/')
            if not PATH_RE.match(path):
                raise ValueError('Datos catastrales: ruta no válida "%s".' % path)
            result.append({'key': None, 'path': path, 'column': column, 'type': TEXT})
        else:
            raise ValueError('Datos catastrales: cada columna necesita un dato o una ruta.')
    return result


# --------------------------------------------------------------------------------------------------
# Extracción y resumen
# --------------------------------------------------------------------------------------------------

def _aggregate(values, type_, agg):
    values = [v for v in values if v is not None and v != '']
    if not values:
        return None
    if type_ == NUMBER:
        numbers = [to_number(v) for v in values]
        numbers = [n for n in numbers if n is not None]
        if not numbers:
            return None
        if agg == 'min':
            return min(numbers)
        if agg == 'max':
            return max(numbers)
        return sum(numbers)
    seen = []
    for v in values:
        v = str(v)
        if v not in seen:
            seen.append(v)
    return '; '.join(seen)


def value_of(root, field):
    """Valor de un campo normalizado ({key|path, type}) para una respuesta de Catastro."""
    if field.get('path'):
        return _aggregate(_texts(root, field['path']), TEXT, 'join')
    spec = CATALOG_BY_KEY[field['key']]
    if spec['level'] == 'root':
        raw = spec['get'](root)
        return _aggregate([raw], spec['type'], spec['agg'])
    raw = [spec['get'](unit) for unit in units_of(root)]
    return _aggregate(raw, spec['type'], spec['agg'])


def extract(root, fields):
    """{columna: valor} de una respuesta. Con error de Catastro solo se rellena «error_cat»."""
    error = error_of(root)
    values = {}
    for field in fields:
        if error and field.get('key') != 'error_cat':
            values[field['column']] = None
        else:
            values[field['column']] = value_of(root, field)
    return values


PARCEL_GROUPS = (GROUP_PARCEL, GROUP_BUILDINGS, GROUP_CROPS)


def parcel_of(ref):
    """Parcela de una referencia: sus 14 primeros caracteres."""
    return ref[:14] if ref else None


def combine(rows, fields, refs=None):
    """Resume los valores de varias referencias de una misma fila.

    Con refs (la referencia de cada fila de rows, en el mismo orden) se evita contar dos veces lo mismo:
    - Datos de parcela (suelo, construcciones, cultivos): una vez por parcela (14 primeros caracteres);
      dos pisos del mismo edificio no suman dos veces el suelo, dos parcelas distintas sí se suman.
    - Datos de inmueble: una referencia de 20 cuya parcela también viene con la de 14 no se cuenta,
      porque la de 14 ya trae todos los inmuebles de la parcela.
    """
    if not rows:
        return {f['column']: None for f in fields}
    if len(rows) == 1:
        return rows[0]
    if refs is not None and len(refs) != len(rows):
        raise ValueError('combine: refs y rows deben tener la misma longitud')
    parcel_refs = set(r for r in (refs or []) if r and len(r) == 14)
    covered = [bool(refs) and len(refs[i] or '') > 14 and parcel_of(refs[i]) in parcel_refs
               for i in range(len(rows))]
    result = {}
    for field in fields:
        spec = CATALOG_BY_KEY.get(field.get('key')) if field.get('key') else None
        agg = spec['agg'] if spec else 'join'
        column = field['column']
        if spec and refs and spec['group'] in PARCEL_GROUPS:
            # Primer valor no vacío de cada parcela (todas sus referencias dan los mismos datos de parcela)
            per_parcel = {}
            order = []
            for ref, row in zip(refs, rows):
                key = parcel_of(ref)
                if key not in per_parcel:
                    order.append(key)
                    per_parcel[key] = None
                if per_parcel[key] in (None, '') and row.get(column) not in (None, ''):
                    per_parcel[key] = row.get(column)
            values = [per_parcel[k] for k in order]
        elif spec and spec['level'] == 'unit' or field.get('key') == 'n_inmueb':
            values = [row.get(column) for row, skip in zip(rows, covered) if not skip]
        else:
            values = [row.get(column) for row in rows]
        result[column] = _aggregate(values, field['type'], agg)
    return result


def leaf_paths(root):
    """Rutas de las hojas de la respuesta con un valor de ejemplo: [(ruta, valor)], sin repetir rutas."""
    paths = []
    seen = set()

    def walk(el, prefix):
        children = list(el)
        path = (prefix + '/' + el.tag) if prefix else el.tag
        if not children:
            text = (el.text or '').strip()
            if text and path not in seen:
                seen.add(path)
                paths.append((path, text))
            return
        for child in children:
            walk(child, path)

    for child in list(root):
        walk(child, '')
    return paths


# --------------------------------------------------------------------------------------------------
# Petición
# --------------------------------------------------------------------------------------------------

def api_url():
    try:
        from gvsigol_plugin_catastro import settings as catastro_settings
        base = getattr(catastro_settings, 'URL_API_CATASTRO', None) or DEFAULT_URL_API
    except Exception:
        base = DEFAULT_URL_API
    return base.rstrip('/') + DNPRC_PATH


def fetch(ref, session=None):
    """Consulta_DNPRC de una referencia → árbol. Reintenta una vez ante errores de red o 5xx."""
    if not is_valid_ref(ref):
        raise ValueError('Referencia catastral no válida: %s' % ref)
    getter = session.get if session is not None else requests.get
    last_error = None
    for attempt in range(ATTEMPTS):
        try:
            response = getter(api_url(), params={'RefCat': ref}, timeout=TIMEOUT)
            if response.status_code >= 500:
                raise requests.HTTPError('HTTP %s' % response.status_code, response=response)
            if response.status_code != 200:
                raise CatastroError('Catastro HTTP %s' % response.status_code)
            return parse(response.content)
        except requests.RequestException as exc:
            last_error = exc
            if attempt < ATTEMPTS - 1:
                time.sleep(RETRY_DELAY)
    raise CatastroError('Catastro no responde: %s' % last_error)
