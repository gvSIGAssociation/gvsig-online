# -*- coding: utf-8 -*-

'''
    gvSIG Online.
    Copyright (C) 2010-2017 SCOLAB.

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU Affero General Public License as
    published by the Free Software Foundation, either version 3 of the
    License, or (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU Affero General Public License for more details.

    You should have received a copy of the GNU Affero General Public License
    along with this program.  If not, see <http://www.gnu.org/licenses/>.
'''
'''
@author: Javier Rodrigo <jrodrigo@scolab.es>
'''

from gvsigol_symbology.models import  StyleLayer, Symbolizer, Style, ExternalGraphicSymbolizer
from gvsigol_symbology import sld_builder
from gvsigol_services.backend_postgis import Introspect
from gvsigol_services.utils import set_default_permissions
from django.core import serializers
from django.db import transaction
from django.utils.translation import gettext as _
from gvsigol import settings
import tempfile, zipfile
import os, shutil, errno
import html
import json
import logging
import re
import threading
import gdaltools
import xml.etree.ElementTree as ET

from PIL import Image, ImageColor, ImageDraw, ImageFont

LOG = logging.getLogger('gvsigol')
_style_error = threading.local()

# Tope de valores distintos que se leen de un campo (valores únicos y expresiones):
# un campo casi único en una tabla grande colgaba la página y daba un SLD inmanejable.
UNIQUE_VALUES_LIMIT = getattr(settings, 'SYMBOLOGY_UNIQUE_VALUES_LIMIT', 500)


def is_null_rule(rule):
    '''¿La regla es la clase «Sin valor» (filtro is_null)? Admite el filtro como objeto o lista de uno.'''
    try:
        f = json.loads(rule.filter) if isinstance(rule.filter, str) and rule.filter else rule.filter
    except ValueError:
        return False
    if isinstance(f, list):
        f = f[0] if len(f) == 1 else None
    return isinstance(f, dict) and f.get('operation') == 'is_null'


def limited_unique_values(introspect, schema, table, field, limit=None):
    '''
    Primeros `limit` valores distintos del campo y si había más ({'values', 'truncated', 'limit'}).
    Se pide una fila de más para saber si se ha recortado sin contar toda la tabla.
    '''
    limit = limit or UNIQUE_VALUES_LIMIT
    values = introspect.get_unique_values(schema, table, field, limit=limit + 1)
    truncated = len(values) > limit
    return {'values': values[:limit], 'truncated': truncated, 'limit': limit}


def clear_style_error():
    _style_error.message = None


def set_style_error(message):
    _style_error.message = message


def get_style_error():
    return getattr(_style_error, 'message', None)


def _short_style_error(exc):
    text = str(exc).replace('\n', ' ').strip()
    if '<html' in text.lower() or '<body' in text.lower():
        # Página de error de GeoServer/Tomcat: solo el «Message», o el texto sin etiquetas
        text = re.sub(r'(?is)<(style|script|head)\b.*?</\1>', ' ', text)
        message = re.search(r'(?is)<b>\s*Message\s*</b>(.*?)</p>', text)
        text = re.sub(r'<[^>]+>', ' ', message.group(1) if message else text)
        text = re.sub(r'\s+', ' ', html.unescape(text)).strip()
    if len(text) > 300:
        text = text[:300]
    return text or _('Error creating style')


def resolve_is_default(layer, is_default, is_preview=False):
    """Decide si el estilo nuevo será el predeterminado, sin tocar el resto."""
    if isinstance(is_default, str):
        is_default = is_default.lower() == 'true'
    if is_preview:
        return False
    if is_default:
        return True
    return not has_default_style(layer)


def apply_default_style(layer, style):
    if style is None or not style.is_default:
        return
    set_not_default_styles(layer)
    style.is_default = True
    style.save(update_fields=['is_default'])


# Caracteres que nunca van en el nombre de un estilo: separan rutas (la leyenda del mapa de calor
# usa el nombre como fichero), rompen el XML/HTML o la URL REST de GeoServer. Se admite todo lo
# demás porque hay capas con nombres como «sigpac2026_t$recinto» y sus estilos llevan ese nombre.
_STYLE_NAME_FORBIDDEN = re.compile(r'[\s/\\<>"\'&?#%*|:;,]')
STYLE_NAME_MAX_LENGTH = 100
PREVIEW_SUFFIX = '__tmp'


def style_name_prefix(layer):
    '''Prefijo de los nombres que genera gvSIG para los estilos de la capa: <workspace>_<capa>_.'''
    try:
        return layer.datastore.workspace.name + '_' + layer.name + '_'
    except Exception:
        return None


def new_style_name_error(gs, name, layer):
    '''
    Motivo por el que no se puede crear un estilo con este nombre en la capa, o None si se puede.

    No mira la base de datos (eso lo hace quien llama). Comprueba que el nombre sea seguro y que no
    pise un estilo de GeoServer ajeno a gvSIG: los estilos son globales y crearlos con un nombre que
    ya existe lo sobrescribe (backend_geoserver.createOverwrittenStyle), así que «point», «polygon» o
    el de otra aplicación cambiarían el dibujo de todas las capas que lo usan. Solo se sobrescribe un
    estilo de GeoServer sin fila en gvSIG si es de esta capa (prefijo que genera gvSIG: restos de un
    alta que falló a medias) o una vista previa (__tmp).
    '''
    name = name or ''
    if (not name or len(name) > STYLE_NAME_MAX_LENGTH or name.startswith('.') or '..' in name
            or _STYLE_NAME_FORBIDDEN.search(name) or any(ord(c) < 32 for c in name)):
        return _('Invalid style name')
    if gs is None:
        return None
    prefix = style_name_prefix(layer)
    if name.endswith(PREVIEW_SUFFIX) or (prefix and name.startswith(prefix)):
        return None
    try:
        existing = gs.getStyle(name)
    except Exception:
        existing = None
    if existing is not None:
        return _('There is already a style named') + ' ' + name
    return None


def begin_style_creation(gs, name, layer):
    """
    Evita insertar otra fila cuando el mismo formulario se envía dos veces.

    Devuelve el Style ya asociado a la capa para reutilizarlo, False si el
    nombre pertenece a otra capa (o no se puede usar, ver new_style_name_error),
    o None si hay que crear uno nuevo.
    """
    clear_style_error()
    if gs is not None:
        gs.last_style_error = None
    if not name:
        set_style_error(_('Error creating style'))
        return False

    matches = list(Style.objects.filter(name=name))
    for style in matches:
        if StyleLayer.objects.filter(style=style, layer=layer).exists():
            return style
    message = None
    if matches:
        message = _('There is already a style named') + ' ' + name
    else:
        message = new_style_name_error(gs, name, layer)
    if message:
        set_style_error(message)
        if gs is not None:
            gs.last_style_error = message
        return False
    return None


def discard_unpublished_style(style):
    try:
        style.delete()
    except Exception:
        LOG.exception('Error eliminando el estilo no publicado %s', getattr(style, 'name', None))


def publish_style(gs, layer, style, sld_body, is_preview=False, raw=False, overwrite=False):
    """
    Publica el estilo en GeoServer. Si falla, borra la fila recién creada
    para que un reintento no deje el mismo nombre duplicado.
    """
    try:
        if is_preview or overwrite:
            created = gs.createOverwrittenStyle(style.name, sld_body, True, raw=raw)
        else:
            created = gs.createStyle(style.name, sld_body, raw=raw)
    except Exception as exc:
        message = _short_style_error(exc)
        set_style_error(message)
        if gs is not None:
            gs.last_style_error = message
        discard_unpublished_style(style)
        return None
    if not created:
        message = getattr(gs, 'last_style_error', None) or _('Error creating style')
        message = _short_style_error(message)
        set_style_error(message)
        if gs is not None:
            gs.last_style_error = message
        discard_unpublished_style(style)
        return None
    if not is_preview:
        apply_default_style(layer, style)
        try:
            gs.setLayerStyle(layer, style.name, style.is_default)
        except Exception:
            LOG.exception('Error asignando el estilo %s a la capa %s', style.name, getattr(layer, 'name', ''))
    return style

def __get_uncompressed_file_upload_path(f):
    dir_path = tempfile.mkdtemp(suffix='', prefix='tmp-library-')
    z = zipfile.ZipFile(f, "r")
    z.extractall(dir_path)
    return dir_path

def __delete_temporaries(file_path):
    try:
        # delete the whole dir if file_path is a dir
        # otherwise just delete file_path
        if os.path.isdir(file_path):
            shutil.rmtree(file_path)
        else:
            os.remove(file_path)
    except:
        # ignore any errors deleting temporaries
        pass

def __compress_folder(file_path):
        #(fd, zip_path) = tempfile.mkstemp(prefix='tmp-library-', suffix=".zip")
        #os.close(fd)
        s = tempfile.TemporaryFile()
        
        relroot = file_path
        with zipfile.ZipFile(s, "w", zipfile.ZIP_DEFLATED) as zip:
            for root, dirs, files in os.walk(file_path):
                # add directory (needed for empty dirs)
                rel_path = os.path.relpath(root, relroot)
                if rel_path != ".":
                    zip.write(root, os.path.relpath(root, relroot))
                for file in files:
                    filename = os.path.join(root, file)
                    if os.path.isfile(filename): # regular files only
                        arcname = os.path.join(os.path.relpath(root, relroot), file)
                        zip.write(filename, arcname)

        return zip

def remove_accents(string):
    if type(string) is not str:
        string = str(string, encoding='utf-8')

    string = string.lower()

    string = re.sub("[àáâãäå]", 'a', string)
    string = re.sub("[èéêë]", 'e', string)
    string = re.sub("[ìíîï]", 'i', string)
    string = re.sub("[òóôõö]", 'o', string)
    string = re.sub("[ùúûü]", 'u', string)
    string = re.sub("[ýÿ]", 'y', string)
    
    string = re.sub(r'[^a-z0-9 _.]', '', string)
    string = string.replace(' ','_')

    return string
   
LIBRARY_RESOURCE_EXTENSIONS = ('.png', '.svg', '.jpg', '.jpeg', '.gif')


def copy_library_resources(source_folder, destination_folder):
    '''
    Gráficos de un .zip de biblioteca (carpeta resources/) a la carpeta pública de la biblioteca.

    Solo imágenes del primer nivel, que es lo que genera la exportación (sld_utils.copy_resources):
    cualquier otro fichero (.html, .js...) o subcarpeta se ignora, porque /media se sirve en el mismo
    origen que la aplicación. Los SVG se limpian después (upload_library).
    '''
    if not os.path.isdir(source_folder):
        return
    for item in os.listdir(source_folder):
        src_path = os.path.join(source_folder, item)
        if not os.path.isfile(src_path) or os.path.islink(src_path):
            if os.path.isdir(src_path):
                LOG.warning('Importar biblioteca: se ignora la subcarpeta %s', item)
            continue
        if not item.lower().endswith(LIBRARY_RESOURCE_EXTENSIONS):
            LOG.warning('Importar biblioteca: se ignora el fichero %s (no es una imagen)', item)
            continue
        dst_name = remove_accents(item)
        if not dst_name or dst_name in ('.', '..'):
            continue
        dst_path = os.path.join(destination_folder, dst_name)
        if os.path.exists(dst_path) and os.stat(src_path).st_mtime <= os.stat(dst_path).st_mtime:
            continue
        shutil.copyfile(src_path, dst_path)
        set_default_permissions(dst_path)


def copyrecursively(source_folder, destination_folder):
    for root, dirs, files in os.walk(source_folder):
        for item in files:
            item2 = remove_accents(item)
            src_path = os.path.join(root, item)
            src_path2 = os.path.join(root, item2)
            dst_path = os.path.join(destination_folder, src_path2.replace(source_folder, ""))
            if os.path.exists(dst_path):
                if os.stat(src_path).st_mtime > os.stat(dst_path).st_mtime:
                    shutil.copyfile(src_path, dst_path)
                    set_default_permissions(dst_path)
            else:
                if not os.path.exists(os.path.dirname(dst_path)):
                    try:
                        os.makedirs(os.path.dirname(dst_path))
                        os.chmod(os.path.dirname(dst_path), settings.FOLDER_DEFAULT_PERMISSIONS)
                    except OSError as exc: # Guard against race condition
                        if exc.errno != errno.EEXIST:
                            raise
                shutil.copyfile(src_path, dst_path)
                set_default_permissions(dst_path)
        for item in dirs:
            src_path = os.path.join(root, item)
            dst_path = os.path.join(destination_folder, src_path.replace(source_folder, ""))
            if not os.path.exists(dst_path):
                os.mkdir(dst_path)
                os.chmod(dst_path, settings.FOLDER_DEFAULT_PERMISSIONS)
                
def copy_resources(symbol, resource_path):
    symbolizers = Symbolizer.objects.filter(rule = symbol)
    for symbolizer in symbolizers:
        if hasattr(symbolizer, 'externalgraphicsymbolizer'):
            local_path = symbolizer.externalgraphicsymbolizer.online_resource.replace(settings.MEDIA_URL, '')
            file_name = local_path.split('/')[-1]
            absolute_path = os.path.join(settings.MEDIA_ROOT, local_path)
            copy(absolute_path, resource_path + file_name)

def copy(src, dest):
    try:
        if os.path.isdir(src):
            shutil.copytree(src, dest, False, None)
        else:
            if dest.rfind('/') >= 0:
                local_dir_url = dest[:dest.rfind('/')]
                if not os.path.exists(local_dir_url):
                    os.mkdir(local_dir_url)
                    os.chmod(local_dir_url, settings.FOLDER_DEFAULT_PERMISSIONS)
            shutil.copy2(src, dest)
            set_default_permissions(dest)
    except OSError as e:
        # If the error was caused because the source wasn't a directory
        if e.errno == errno.ENOTDIR:
            shutil.copy(src, dest)
            set_default_permissions(dest)
        else:
            LOG.warning('Directory not copied. Error: %s', e)


def sortFontsArray(array):
    sortedArray = sorted(array)
    output = {}
    seen = set()
    for val in sortedArray:
        value = str(val)
        index = value.find(".") 
        
        if index != -1:
            value = value[0:index]
        
        if value not in seen:
            output[value] = value
            seen.add(value)
    return output

def create_style_name(layer):
    layer_styles = StyleLayer.objects.filter(layer=layer)
    index = len(layer_styles)
    style_name = layer.name + '_' + str(index)
    
    return style_name

def get_symbolizer_type(r):
    type = ''
    if r.PointSymbolizer is not None:
        type = 'PointSymbolizer'
    elif r.LineSymbolizer is not None:
        type = 'LineSymbolizer'
    elif r.PolygonSymbolizer is not None:
        type = 'PolygonSymbolizer'
    elif r.TextSymbolizer is not None:
        type = 'TextSymbolizer'
        
    return type
    
            
def check_library_path(library):
    library_path = os.path.join(settings.MEDIA_ROOT, "symbol_libraries", library.name) + "/"
    try:        
        os.mkdir(library_path)
        os.chmod(library_path, settings.FOLDER_DEFAULT_PERMISSIONS)
        return library_path
     
    except OSError as e:
        LOG.info('Info: %s', e)
        return library_path
    
def check_custom_legend_path():
    """Ensure MEDIA_ROOT/custom_legends/ exists and is usable for writes."""
    legend_path = os.path.join(settings.MEDIA_ROOT, "custom_legends") + "/"
    try:
        os.makedirs(legend_path, mode=settings.FOLDER_DEFAULT_PERMISSIONS, exist_ok=True)
    except OSError as e:
        LOG.warning('Could not create custom_legends directory %s: %s', legend_path, e)
        return legend_path
    try:
        os.chmod(legend_path, settings.FOLDER_DEFAULT_PERMISSIONS)
    except OSError:
        pass
    if not os.access(legend_path, os.W_OK):
        LOG.warning(
            'custom_legends directory is not writable by process user: %s',
            legend_path,
        )
    return legend_path
    
def save_custom_legend(legend_path, file, file_name):    
    try: 
        file_name = os.path.basename(file_name)  # nunca una ruta (sale del nombre del estilo)
        file_path = legend_path + file_name
        if os.path.exists(file_path):
            os.remove(file_path)
        with open(file_path, 'wb+') as destination:
            for chunk in file.chunks():
                destination.write(chunk)
        set_default_permissions(file_path)
        legend_url = settings.MEDIA_URL + "custom_legends/" + file_name   
        return legend_url
     
    except Exception as e:
        return False


def generate_heatmap_legend_from_sld(legend_path, sld, file_name):
    try:
        file_name = os.path.basename(file_name)  # nunca una ruta (sale del nombre del estilo)
        namespaces = {
            'sld': 'http://www.opengis.net/sld',
        }
        root = ET.fromstring(sld)
        color_map = root.find('.//sld:ColorMap', namespaces)
        if color_map is None:
            return False

        entries = []
        for entry in color_map.findall('sld:ColorMapEntry', namespaces):
            label = (entry.get('label') or '').lower()
            if 'nodata' in label:
                continue

            color = entry.get('color')
            quantity = entry.get('quantity')
            opacity = entry.get('opacity')
            if not color or quantity is None:
                continue

            try:
                quantity = float(quantity)
                opacity = float(opacity) if opacity is not None else 1.0
            except Exception:
                continue

            entries.append({
                'quantity': quantity,
                'color': color,
                'opacity': max(0.0, min(1.0, opacity))
            })

        if len(entries) < 2:
            return False

        entries.sort(key=lambda item: item['quantity'])

        width = 260
        height = 76
        margin_x = 18
        margin_top = 14
        bar_height = 22
        bar_width = width - (margin_x * 2)
        bar_y = margin_top

        image = Image.new('RGBA', (width, height), (255, 255, 255, 255))
        draw = ImageDraw.Draw(image)
        font = ImageFont.load_default()

        def interpolate_channel(start, end, factor):
            return int(round(start + ((end - start) * factor)))

        def get_rgba_for_ratio(ratio):
            if ratio <= entries[0]['quantity']:
                base = entries[0]
                rgba = ImageColor.getrgb(base['color'])
                return rgba + (int(base['opacity'] * 255),)

            for idx in range(len(entries) - 1):
                current_entry = entries[idx]
                next_entry = entries[idx + 1]
                if ratio <= next_entry['quantity']:
                    current_rgb = ImageColor.getrgb(current_entry['color'])
                    next_rgb = ImageColor.getrgb(next_entry['color'])
                    span = next_entry['quantity'] - current_entry['quantity']
                    factor = 0 if span == 0 else (ratio - current_entry['quantity']) / span
                    alpha = interpolate_channel(
                        int(current_entry['opacity'] * 255),
                        int(next_entry['opacity'] * 255),
                        factor
                    )
                    return (
                        interpolate_channel(current_rgb[0], next_rgb[0], factor),
                        interpolate_channel(current_rgb[1], next_rgb[1], factor),
                        interpolate_channel(current_rgb[2], next_rgb[2], factor),
                        alpha
                    )

            base = entries[-1]
            rgba = ImageColor.getrgb(base['color'])
            return rgba + (int(base['opacity'] * 255),)

        for x in range(bar_width):
            ratio = 0 if bar_width == 1 else float(x) / float(bar_width - 1)
            rgba = get_rgba_for_ratio(ratio)
            draw.line(
                [(margin_x + x, bar_y), (margin_x + x, bar_y + bar_height)],
                fill=rgba
            )

        draw.rectangle(
            [margin_x, bar_y, margin_x + bar_width, bar_y + bar_height],
            outline=(120, 120, 120, 255),
            width=1
        )

        first_quantity = "{:g}".format(entries[0]['quantity'])
        last_quantity = "{:g}".format(entries[-1]['quantity'])
        draw.text((margin_x, bar_y + bar_height + 10), first_quantity, fill=(70, 70, 70, 255), font=font)

        last_bbox = draw.textbbox((0, 0), last_quantity, font=font)
        last_text_width = last_bbox[2] - last_bbox[0]
        draw.text(
            (margin_x + bar_width - last_text_width, bar_y + bar_height + 10),
            last_quantity,
            fill=(70, 70, 70, 255),
            font=font
        )

        file_path = legend_path + file_name
        if os.path.exists(file_path):
            os.remove(file_path)
        image.save(file_path, format='PNG')
        set_default_permissions(file_path)
        return settings.MEDIA_URL + "custom_legends/" + file_name

    except Exception as e:
        LOG.warning('generate_heatmap_legend_from_sld failed for %s: %s', file_name, e)
        return False
    
            
def save_external_graphic(library_path, file, file_name):    
    try: 
        file_path = library_path + file_name
        if os.path.exists(file_path):
            os.remove(file_path)
        with open(file_path, 'wb+') as destination:
            for chunk in file.chunks():
                destination.write(chunk)
        set_default_permissions(file_path)
        return True
     
    except Exception:
        return False
    
def delete_external_graphic_img(library, file_name):    
    try: 
        library_path = os.path.join(settings.MEDIA_ROOT, "symbol_libraries", library.name) + "/"
        file_path = os.path.join(library_path, file_name)
        if os.path.exists(file_path):
            os.remove(file_path)
                
        return True
     
    except Exception as e:
        LOG.warning('Error: %s', e)
        return False
    
def delete_library_dir(library):    
    try: 
        library_path = os.path.join(settings.MEDIA_ROOT, "symbol_libraries", library.name)
        if os.path.exists(library_path):
            shutil.rmtree(library_path)
                
        return True
     
    except Exception as e:
        LOG.warning('Error: %s', e)
        return False

def get_relative_url(url):
    if url.startswith(settings.BASE_URL + '/'):
        return url[len(settings.BASE_URL):]
    return url


def localize_media_asset_url(url):
    """Rewrite absolute/foreign media asset URLs to a local MEDIA_URL path.

    Project packages often embed ExternalGraphic hrefs as absolute URLs from the
    source server (e.g. https://demo.../media/symbol_libraries/lib/icon.png).
    After import the files live under this server's MEDIA_ROOT; keep portable
    relative paths so the viewer does not fetch from the old host (CORS).
    """
    if not url or not isinstance(url, str):
        return url
    url = url.strip()
    if not url:
        return url

    media_url = (getattr(settings, 'MEDIA_URL', None) or '/media/').rstrip('/') + '/'
    for marker in ('symbol_libraries/', 'custom_legends/'):
        idx = url.find(marker)
        if idx != -1:
            return media_url + url[idx:]

    # Same deployment absolute URL → relative; leave unrelated absolute URLs alone
    return get_relative_url(url)


def localize_media_urls_in_sld(sld_text):
    """Rewrite absolute media asset hrefs inside an SLD document to local paths."""
    if not sld_text or not isinstance(sld_text, str):
        return sld_text
    import re
    media_url = (getattr(settings, 'MEDIA_URL', None) or '/media/').rstrip('/') + '/'

    def _repl(match):
        return match.group(1) + media_url + match.group(2)

    # https://host/.../symbol_libraries/..., file:///.../symbol_libraries/... or /media/...
    # Anything before the marker is dropped so an exported or reimported SLD
    # never keeps another server's host or disk path.
    return re.sub(
        r'''((?:xlink:)?href\s*=\s*["'])[^"']*?((?:symbol_libraries|custom_legends)/[^"'>\s]*)''',
        _repl,
        sld_text,
        flags=re.IGNORECASE,
    )


def get_online_resource(library, file_name):
    return settings.MEDIA_URL + "symbol_libraries/" + library.name + "/" + file_name


def is_library_resource(library, online_resource):
    '''¿Es la ruta web de un fichero directamente dentro de la carpeta de la biblioteca?'''
    if not online_resource or not isinstance(online_resource, str):
        return False
    base = get_online_resource(library, '')
    if not online_resource.startswith(base):
        return False
    file_name = online_resource[len(base):]
    return bool(file_name) and '/' not in file_name and '\\' not in file_name and file_name not in ('.', '..')


def media_file_path(online_resource):
    '''
    Fichero en disco de una ruta web de MEDIA_URL, o None si no queda dentro de MEDIA_ROOT
    (rutas absolutas, «..», URL externas...).
    '''
    if not online_resource or not isinstance(online_resource, str):
        return None
    if not online_resource.startswith(settings.MEDIA_URL):
        return None
    relative = online_resource[len(settings.MEDIA_URL):].lstrip('/')
    root = os.path.realpath(settings.MEDIA_ROOT)
    path = os.path.realpath(os.path.join(root, relative))
    if path != root and path.startswith(root.rstrip(os.sep) + os.sep):
        return path
    return None


def geoserver_online_resource(url):
    """File href GeoServer can open for a graphic stored under MEDIA_ROOT.

    The value kept in the database and in exported projects is the web path
    (/media/ or /media-libra/). Apache serves that alias. GeoServer does not:
    it reads the file on disk. Each environment has its own MEDIA_ROOT, so the
    same rewrite works on every install. http(s) and file URLs are left as they
    are, and nothing else is turned into an absolute host URL.
    """
    if not url or not isinstance(url, str):
        return url
    url = url.strip()
    if url.startswith(('http://', 'https://', 'file:')):
        return url
    media_url = (getattr(settings, 'MEDIA_URL', None) or '/media/').rstrip('/') + '/'
    media_root = (getattr(settings, 'MEDIA_ROOT', None) or '').rstrip('/')
    if media_root and url.startswith(media_url):
        return 'file://' + media_root + '/' + url[len(media_url):]
    return url


def geoserver_sld(sld_text):
    """Copy of an SLD whose media graphics point at the local file.

    Only the document sent to GeoServer is rewritten. Callers keep the
    original text, which stays a portable web path.
    """
    if isinstance(sld_text, (bytes, bytearray)):
        try:
            text = sld_text.decode('utf-8')
        except UnicodeDecodeError:
            return sld_text
        rewritten = geoserver_sld(text)
        if rewritten == text:
            return sld_text
        return rewritten.encode('utf-8')
    if not isinstance(sld_text, str) or not sld_text:
        return sld_text

    def _repl(match):
        prefix, quote, url = match.group(1), match.group(2), match.group(3)
        new_url = geoserver_online_resource(url)
        if not new_url or new_url == url:
            return match.group(0)
        return prefix + quote + new_url + quote

    return re.sub(
        r'''((?:xlink:)?href\s*=\s*)(["'])([^"']*)\2''',
        _repl,
        sld_text,
        flags=re.IGNORECASE,
    )

def get_fields(resource):
    fields = None
    if resource != None:
        fields = resource.get('featureType').get('attributes').get('attribute')
        if isinstance(fields, dict):
            fields = [fields]
        
    return fields

def get_alphanumeric_fields(fields):
    alphanumeric_fields = []
    for field in fields:
        if not 'jts.geom' in field.get('binding'):
            alphanumeric_fields.append(field)
            
    return alphanumeric_fields

def get_numeric_fields(fields):
    numeric_fields = []
    for field in fields:
        if (field.get('binding').startswith('java.math') or 
        field.get('binding') == ('java.lang.Number') or
        field.get('binding') == ('java.lang.Byte') or
        field.get('binding') == ('java.lang.Float') or
        field.get('binding') == ('java.lang.Integer') or
        field.get('binding') == ('java.lang.Long') or
        field.get('binding') == ('java.lang.Short') or
        field.get('binding') == ('java.lang.Double')):
            numeric_fields.append(field)
            
    return numeric_fields

def get_feature_type(fields):
    featureType = None
    if not fields:
        return featureType
    for field in fields:
        if 'jts.geom' in field.get('binding'):
            auxType = field.get('binding').split('.')[-1]
            if auxType in ("Point", "MultiPoint"):
                featureType = "PointSymbolizer"
            elif auxType in ("Line", "LineString", "MultiLineString"):
                featureType = "LineSymbolizer"
            elif auxType in ("Polygon", "MultiPolygon"):
                featureType = "PolygonSymbolizer"
                
    return featureType


def clean_color_ramp_definition(text):
    '''
    Definición de una rampa de color tal como llega del formulario ({"definition": [{quantity,
    color, alpha}, ...]}), comprobada y serializada de nuevo; None si no es válida. Antes se
    guardaba el texto tal cual y un JSON roto daba un 500 en el listado de la carpeta.
    '''
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get('definition'), list):
        return None
    for entry in data['definition']:
        if not isinstance(entry, dict):
            return None
    return json.dumps(data)


def json_for_script(obj):
    """
    JSON para incrustar en un <script> de plantilla con |safe: escapa <, > y & como
    \\u003c, \\u003e y \\u0026. Sigue siendo JSON/JS válido y el navegador obtiene las
    mismas cadenas, pero un valor con "</script>" ya no puede cerrar el bloque.
    """
    return json.dumps(obj).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')

def symbolizer_to_json(symbolizer):
    json_symbolizer = {}
    
    if hasattr(symbolizer, 'polygonsymbolizer'):
        json_symbolizer['type'] = 'PolygonSymbolizer'
        json_symbolizer['order'] = symbolizer.order
        json_symbolizer['json'] = serializers.serialize('json', [ symbolizer.polygonsymbolizer, ])
        
    elif hasattr(symbolizer, 'linesymbolizer'):
        json_symbolizer['type'] = 'LineSymbolizer'
        json_symbolizer['order'] = symbolizer.order
        json_symbolizer['json'] = serializers.serialize('json', [ symbolizer.linesymbolizer, ])
        
    elif hasattr(symbolizer, 'marksymbolizer'):
        json_symbolizer['type'] = 'MarkSymbolizer'
        json_symbolizer['order'] = symbolizer.order
        json_symbolizer['json'] = serializers.serialize('json', [ symbolizer.marksymbolizer])
        
    elif hasattr(symbolizer, 'externalgraphicsymbolizer'):
        json_symbolizer['type'] = 'ExternalGraphicSymbolizer'
        json_symbolizer['order'] = symbolizer.order
        json_symbolizer['json'] = serializers.serialize('json', [ symbolizer.externalgraphicsymbolizer])
        
    elif hasattr(symbolizer, 'textsymbolizer'):
        json_symbolizer['type'] = 'TextSymbolizer'
        json_symbolizer['order'] = symbolizer.order
        json_symbolizer['json'] = serializers.serialize('json', [ symbolizer.textsymbolizer, ])
        
    return json_symbolizer

def entry_to_json(entry):
    json_entry = serializers.serialize('json', [ entry, ])       
    return json_entry

def filter_to_json(filter):
    json_filter = {}
    
    if filter.comparisonOps.original_tagname_ == 'PropertyIsEqualTo':
        json_filter['type'] = 'is_equal_to'
        json_filter['property_name'] = filter.comparisonOps.PropertyName
        json_filter['value1'] = filter.comparisonOps.Literal
        
    elif filter.comparisonOps.original_tagname_ == 'PropertyIsNull':
        json_filter['type'] = 'is_null'
        json_filter['property_name'] = filter.comparisonOps.PropertyName
        
    elif filter.comparisonOps.original_tagname_ == 'PropertyIsLike':
        json_filter['type'] = 'is_like'
        json_filter['property_name'] = filter.comparisonOps.PropertyName
        json_filter['value1'] = filter.comparisonOps.Literal
        
    elif filter.comparisonOps.original_tagname_ == 'PropertyIsNotEqualTo':
        json_filter['type'] = 'is_not_equal_to'
        json_filter['property_name'] = filter.comparisonOps.PropertyName
        json_filter['value1'] = filter.comparisonOps.Literal
        
    elif filter.comparisonOps.original_tagname_ == 'PropertyIsGreaterThan':
        json_filter['type'] = 'is_greater_than'
        json_filter['property_name'] = filter.comparisonOps.PropertyName
        json_filter['value1'] = filter.comparisonOps.Literal
        
    elif filter.comparisonOps.original_tagname_ == 'PropertyIsGreaterThanOrEqualTo':
        json_filter['type'] = 'is_greater_than_or_equal_to'
        json_filter['property_name'] = filter.comparisonOps.PropertyName
        json_filter['value1'] = filter.comparisonOps.Literal
        
    elif filter.comparisonOps.original_tagname_ == 'PropertyIsLessThan':
        json_filter['type'] = 'is_less_than'
        json_filter['property_name'] = filter.comparisonOps.PropertyName
        json_filter['value1'] = filter.comparisonOps.Literal
        
    elif filter.comparisonOps.original_tagname_ == 'PropertyIsLessThanOrEqualTo':
        json_filter['type'] = 'is_less_than_or_equal_to'
        json_filter['property_name'] = filter.comparisonOps.PropertyName
        json_filter['value1'] = filter.comparisonOps.Literal
        
    elif filter.comparisonOps.original_tagname_ == 'PropertyIsBetween':
        json_filter['type'] = 'is_between'
        json_filter['property_name'] = filter.comparisonOps.PropertyName
        json_filter['value1'] = filter.comparisonOps.LowerBoundary.expression
        json_filter['value2'] = filter.comparisonOps.UpperBoundary.expression
        
    else:
        json_filter = None
        
    return json_filter


def sld_filter_to_json(flt):
    """
    Convert a gvsigol_symbology.sld.Filter wrapper (lxml-backed) into the JSON
    dict shape expected by sld_builder.create_rule (operation, field, value).
    """
    from lxml import etree

    if flt is None:
        return None

    OGC = 'http://www.opengis.net/ogc'
    ns = {'ogc': OGC}
    root = flt._node
    child = None
    for c in root:
        if isinstance(c.tag, str) and etree.QName(c).namespace == OGC:
            child = c
            break
    if child is None:
        return None

    tag = etree.QName(child).localname

    if tag == 'Not':
        inner = None
        for c in child:
            if isinstance(c.tag, str) and etree.QName(c).namespace == OGC:
                inner = c
                break
        if inner is not None and etree.QName(inner).localname == 'PropertyIsNull':
            hit = inner.xpath('ogc:PropertyName', namespaces=ns)
            field = None
            if hit and hit[0].text:
                field = hit[0].text.strip()
            return {'operation': 'is_not_null', 'field': field}
        return None

    def _text(xpath):
        hit = child.xpath(xpath, namespaces=ns)
        if not hit:
            return None
        t = hit[0].text
        return (t or '').strip() if t is not None else None

    field = _text('ogc:PropertyName')
    literal = _text('ogc:Literal')

    if tag == 'PropertyIsEqualTo':
        return {'operation': 'is_equal_to', 'field': field, 'value': literal}
    if tag == 'PropertyIsNull':
        return {'operation': 'is_null', 'field': field}
    if tag == 'PropertyIsLike':
        return {'operation': 'is_like', 'field': field, 'value': literal}
    if tag == 'PropertyIsNotEqualTo':
        return {'operation': 'is_not_equal', 'field': field, 'value': literal}
    if tag == 'PropertyIsGreaterThan':
        return {'operation': 'is_greater_than', 'field': field, 'value': literal}
    if tag == 'PropertyIsGreaterThanOrEqualTo':
        return {'operation': 'is_greater_than_or_equal_to', 'field': field, 'value': literal}
    if tag == 'PropertyIsLessThan':
        return {'operation': 'is_less_than', 'field': field, 'value': literal}
    if tag == 'PropertyIsLessThanOrEqualTo':
        return {'operation': 'is_less_than_or_equal_to', 'field': field, 'value': literal}
    if tag == 'PropertyIsBetween':
        v1 = _text('ogc:LowerBoundary/ogc:Literal')
        v2 = _text('ogc:UpperBoundary/ogc:Literal')
        return {'operation': 'is_between', 'field': field, 'value1': v1, 'value2': v2}

    return None

    
def get_geometry_field(layer):
    if layer.type == 'v_PostGIS':
        params = json.loads(layer.datastore.connection_params)
        host = params['host']
        port = params['port']
        dbname = params['database']
        user = params['user']
        passwd = params['passwd']
        schema = params.get('schema', 'public')
        i = Introspect(database=dbname, host=host, port=port, user=user, password=passwd)
        
        layer_name_split = layer.name.split(':')
        layer_name = layer.name
        if layer_name_split.__len__() > 1: 
            layer_name = layer_name_split[1]
        if layer_name:
            geom_fields = i.get_geometry_columns_info(layer_name, schema)
            i.close()
            if geom_fields.__len__() > 0: 
                return {
                    'field_name': geom_fields[0][2],
                    'field_type': geom_fields[0][5],
                    } 
    return ''

def get_next_index(layer):
    index = len(StyleLayer.objects.filter(layer=layer))
    styleLayers = StyleLayer.objects.filter(layer=layer)
    for style_layer in styleLayers:
        aux_name = style_layer.style.name
        aux_name = aux_name.replace(layer.datastore.workspace.name + '_' + layer.name + '_' , '')
        
        try:
            aux_index = int(aux_name)
            if index < aux_index+1:
                index = aux_index + 1
        except ValueError:
            pass
    return index


def has_default_style(layer, style=None):
    '''¿Tiene la capa otro estilo predeterminado distinto de `style`? (una consulta; antes, una por estilo)'''
    links = StyleLayer.objects.filter(layer=layer, style__is_default=True)
    if style is not None and getattr(style, 'pk', None) is not None:
        links = links.exclude(style_id=style.pk)
    return links.exists()

    
def rule_scale(value):
    """Denominador de escala de una regla: número >= 0, o -1 (sin límite) si va vacío o no vale."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return -1
    return number if number >= 0 else -1


def layer_field_minmax(layer, field):
    """Mínimo y máximo de un campo numérico de la capa: {'min': x, 'max': y} o None.

    Antes (get_minmax_query) se consultaba <schema>.<nombre de la capa>: fallaba en las capas
    publicadas con otro nombre que su tabla (source_name), leía connection_params con
    ast.literal_eval, concatenaba esquema y tabla sin comillas y daba un 500 si el campo era todo
    nulo. None si el campo no tiene valores, no es numérico o la consulta falla.
    """
    from psycopg2 import sql as sqlbuilder
    if not field:
        return None
    try:
        i, source_name, schema = layer.get_db_connection()
        query = sqlbuilder.SQL('SELECT MIN({f}), MAX({f}) FROM {s}.{t} WHERE {f} IS NOT NULL').format(
            f=sqlbuilder.Identifier(field), s=sqlbuilder.Identifier(schema), t=sqlbuilder.Identifier(source_name))
        with i as c:
            c.cursor.execute(query)
            row = c.cursor.fetchone()
    except Exception:
        LOG.exception('Error calculando el mínimo y el máximo de %s.%s', getattr(layer, 'name', ''), field)
        return None
    if not row or row[0] is None or row[1] is None:
        return None
    try:
        return {'min': float(row[0]), 'max': float(row[1])}
    except (TypeError, ValueError):
        return None


def set_not_default_styles(layer):
    '''
    Quita la marca de predeterminado a los estilos de la capa. Solo se guardan los que la tenían
    (antes se leía y guardaba cada estilo); save() se mantiene para que las señales invaliden la
    caché Mapbox de la capa.
    '''
    for s in Style.objects.filter(stylelayer__layer=layer, is_default=True).distinct():
        s.is_default = False
        s.save()
    
def set_default_style(layer, gs, style=None, is_preview=False, is_default=False):
    '''
    ¿Será `style` el estilo por defecto de la capa? Si lo es, quita la marca a los demás (solo en
    la BD: dentro de la transacción del guardado, que se deshace si GeoServer falla).

    En GeoServer el estilo por defecto lo asigna publish_style_update cuando el SLD nuevo ya está
    publicado; antes se asignaba aquí, al empezar, y un fallo posterior dejaba GeoServer con un
    predeterminado distinto del de la BD.
    '''
    if is_preview:
        is_default = False
    else:
        if is_default:
            set_not_default_styles(layer)
        elif not has_default_style(layer, style):
            # Sin otro predeterminado: este lo sigue siendo (antes, al desmarcar el que ya lo era,
            # la capa se quedaba sin ninguno, porque se contaba a sí mismo)
            is_default = True
    return is_default


def publish_style_update(gs, layer, style, sld_body, is_preview=False, raw=False):
    '''
    Publica en GeoServer el SLD de un estilo que se está editando (update_style de cada tipo).

    - Vista previa: sobrescribe <nombre>__tmp.
    - Guardado: actualiza el estilo; si GeoServer no lo tiene (BD y GeoServer desincronizados) lo
      crea con ESE MISMO SLD (antes se reconstruía desde las reglas, que en SLD libre y mapa de calor
      no existen: se publicaba un estilo vacío) y lo asigna a la capa.

    Si GeoServer falla, deshace la transacción del guardado (la BD queda como estaba, igual que
    GeoServer) y devuelve None con el error en get_style_error(); si no, devuelve el estilo.
    '''
    extra = {'raw': True} if raw else {}
    clear_style_error()
    ok = False
    try:
        if is_preview:
            ok = gs.createOverwrittenStyle(style.name, sld_body, True, **extra)
        else:
            ok = gs.updateStyle(layer, style.name, sld_body, **extra)
            if not ok and not gs.getStyle(style.name):
                # BD y GeoServer desincronizados: el estilo no está en GeoServer. Si está, el fallo
                # es del SLD y se informa sin tocar el estilo publicado.
                ok = gs.createStyle(style.name, sld_body, **extra)
            if ok and not gs.setLayerStyle(layer, style.name, style.is_default):
                LOG.warning('No se pudo asignar el estilo %s a la capa %s en GeoServer',
                            style.name, getattr(layer, 'name', ''))
    except Exception as exc:
        LOG.exception('Error publicando el estilo %s', getattr(style, 'name', ''))
        set_style_error(_short_style_error(exc))
        ok = False
    if ok:
        return style
    if not get_style_error():
        set_style_error(_short_style_error(getattr(gs, 'last_style_error', None) or _('Error creating style')))
    if transaction.get_connection().in_atomic_block:
        transaction.set_rollback(True)
    return None

def reset_geoserver_style(gs, layer, style):
    '''Obsoleta (sin usos desde 12/2026): usar publish_style_update. Se conserva por si la usa algún
    plugin externo. Ojo: reconstruye desde las reglas, y en CS/MC publica un estilo vacío.'''
    sld_body = sld_builder.build_sld(layer, style)
    return gs.createStyle(style.name, sld_body)
    
def get_raster_stats(raster_path):
    """
    Gets the statistics of a raster file or a directory containing .tif files.
    If the path is a directory, the bands of each raster are concatenated as
    if we had a single raster with lots of bands.
    
    Usage:
    import gdal_tools
    stats = gdal_tools.get_raster_stats('path_to_my_raster')
    (band0_ min, band0_max, band0_mean, band0_stdev) = stats[0]
    (band1_ min, band1_max, band1_mean, band1_stdev) = stats[1]
    """
    
    main_path = raster_path.replace("file://", "")
    files = []
    result = []
    
    if os.path.isdir(main_path):
        files = [os.path.join(main_path, f) for f in os.listdir(main_path) if os.path.isfile(os.path.join(main_path, f)) and str(f).endswith('.tif')]
    else:
        files.append(main_path)
    
    for file_path in files:
        band_results = gdaltools.get_raster_stats(file_path)
        result = result + band_results
    return result

def encode_xml(xml_string):
    encoding = get_declared_xml_encoding(xml_string)
    try:
        return xml_string.encode(encoding)
    except LookupError:
        return xml_string.encode('utf-8')

def get_declared_xml_encoding(xml_string):
    """
    Fast way to get the declared encoding of an XML string. If no
    encoding is declared, utf-8 is assumed.
    xml_string: must be an string, not bytes. 
    """
    pattern = r'^<\?xml(?: *version="[0-9\.]+")? +encoding="([^"]*)"'
    m = re.match(pattern, xml_string)
    if m and m.lastindex == 1:
        return m.group(1)
    return 'utf-8'

def set_auth_settings(request, conf):
    conf['username'] = request.session.get('username', '')
    # El navegador nunca recibe credenciales de GeoServer: la previsualización pide siempre a través de
    # symbology_geoserver_proxy. Con contraseña en la sesión el proxy usa las del usuario; con Keycloak,
    # cuyo token de acceso caduca antes de que Django lo renueve (y daba «Geoserver session has expired»),
    # comprueba los permisos en gvSIG y usa las credenciales de servicio (ver geoserver_proxy.py).
    conf['gs_proxy'] = bool(request.session.get('password') or request.session.get('oidc_access_token')
                            or getattr(getattr(request, 'user', None), 'is_authenticated', False))


def get_preview_url(workspace, feature_type):
    preview_url = ''
    if feature_type == 'PointSymbolizer':
        preview_url = workspace.server.frontend_url + '/wms?REQUEST=GetLegendGraphic&VERSION=1.0.0&FORMAT=image/png&WIDTH=20&HEIGHT=20&LAYER=preview_point'
    elif feature_type == 'LineSymbolizer':
        preview_url = workspace.server.frontend_url + '/wms?REQUEST=GetLegendGraphic&VERSION=1.0.0&FORMAT=image/png&WIDTH=20&HEIGHT=20&LAYER=preview_line'
    elif feature_type == 'PolygonSymbolizer':
        preview_url = workspace.server.frontend_url + '/wms?REQUEST=GetLegendGraphic&VERSION=1.0.0&FORMAT=image/png&WIDTH=20&HEIGHT=20&LAYER=preview_polygon'
    if preview_url.startswith(settings.BASE_URL + '/'):
        preview_url = preview_url.replace(settings.BASE_URL, '')
    return preview_url


def library_folder_fragment(library):
    '''Trozo de ruta web común a todos los gráficos de la biblioteca (nombres [a-z0-9_]).'''
    return '/symbol_libraries/' + library.name + '/'


def styles_using_graphic(fragment, exclude_style_ids=()):
    '''
    Estilos que referencian un gráfico (o una carpeta de gráficos) por su ruta web:
    simbolizadores de gráfico externo y SLD guardados (estilos personalizados y multiescala).
    '''
    if not fragment:
        return Style.objects.none()
    ids = set(ExternalGraphicSymbolizer.objects.filter(online_resource__contains=fragment)
              .values_list('rule__style_id', flat=True))
    ids |= set(Style.objects.filter(sld__contains=fragment).values_list('id', flat=True))
    ids -= set(exclude_style_ids)
    return Style.objects.filter(id__in=ids)


def styles_usage_labels(styles, limit=10):
    '''«capa (estilo)» de cada estilo en uso, para avisar al usuario; como mucho «limit».'''
    labels = []
    for style in styles.order_by('name'):
        layers = [sl.layer.title or sl.layer.name
                  for sl in StyleLayer.objects.filter(style=style).select_related('layer')]
        labels.append('%s (%s)' % (', '.join(layers), style.name) if layers else style.name)
    if len(labels) > limit:
        labels = labels[:limit] + ['…']
    return labels


def delete_unused_library_graphic(library, online_resource, exclude_style_ids=()):
    '''
    Borra el fichero de un gráfico de la biblioteca si ningún otro estilo lo usa
    (al importar un símbolo en un estilo de capa se copia su ruta, no el fichero).
    '''
    if not is_library_resource(library, online_resource):
        return False
    if styles_using_graphic(online_resource, exclude_style_ids).exists():
        return False
    return delete_external_graphic_img(library, online_resource.split('/')[-1])
