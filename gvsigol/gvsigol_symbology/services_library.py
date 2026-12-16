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
@author: Javi Rodrigo <jrodrigo@scolab.es>
'''

from .models import Style, Library, Rule, LibraryRule, Symbolizer, PolygonSymbolizer, LineSymbolizer, MarkSymbolizer, ExternalGraphicSymbolizer, ColorRamp, ColorRampFolder, ColorRampLibrary
from gvsigol_services import geographic_servers
from django.utils.translation import gettext as _
from . import utils, sld_utils, sld_builder, sld_reader, external_graphics, symbol_sld, symbol_options
from .symbolizer_factory import create_library_geometry_symbolizer
from django.http import HttpResponse
from django.db import transaction
from gvsigol import settings
from xml.dom import minidom
import logging
LOG = logging.getLogger('gvsigol')
import tempfile, zipfile
import io
import json
import re
import os
import ast

_valid_name_regex=re.compile(r"^[a-zA-Z_\s][a-zA-Z0-9_\s]*$")
_valid_title_regex=re.compile(r"^[a-zA-Z_\s][a-zA-Z0-9_\s]*$")

class RequestError(Exception):
    def __init__(self, status_code=-1, server_message=""):
        self.status_code = status_code
        self.server_message = server_message
        self.message = server_message
    
    def set_message(self, message):
        self.message = message
    
    def get_message(self):
        if self.message:
            return self.message
        else:
            return self.server_message

class InvalidValue(RequestError):
    pass

def add_symbol(request, json_rule, library_id, symbol_type, gs):
    # Todo o nada: si falla el gráfico o GeoServer no queda un símbolo a medias en la BD
    with transaction.atomic():
        return _add_symbol(request, json_rule, library_id, symbol_type, gs)


def _add_symbol(request, json_rule, library_id, symbol_type, gs):
    name = json_rule.get('name')
    title = json_rule.get('title')
    
    library = Library.objects.get(id=int(library_id))

    if _valid_name_regex.search(name) == None:
        raise InvalidValue(-1, _("Invalid name: '{value}'. Name should not contain any special characters").format(value=name))

    # Gráfico externo: PNG (como siempre) o SVG limpio. Se valida antes de crear nada.
    eg_upload = None
    if symbol_type == 'ExternalGraphicSymbolizer':
        eg_upload = external_graphics.prepare_upload(request.FILES['eg-file'])
        
    #if _valid_title_regex.search(title) == None:
    #    raise InvalidValue(-1, _("Invalid title: '{value}'. Title should not contain any special characters").format(value=title))
    
    prefix_name= library.name + "_lib_"
    style_name = prefix_name + name
    
    # Verificar si el símbolo ya existe ANTES de crear nada
    # 1. Verificar si existe un Style con ese nombre en la BD
    try:
        existing_style = Style.objects.get(name=style_name)
        # Si existe el estilo, verificar si está asociado a esta biblioteca
        existing_rules = Rule.objects.filter(style=existing_style, name=style_name)
        for existing_rule in existing_rules:
            if LibraryRule.objects.filter(library=library, rule=existing_rule).exists():
                # El símbolo ya existe en esta biblioteca
                msg_name = name
                error = str(_("There is already a style named")) + " " + msg_name
                raise Exception(error)
    except Style.DoesNotExist:
        pass  # El estilo no existe en la BD, continuar
    
    # 2. Verificar si existe en GeoServer
    if gs.getStyle(style_name) is not None:
        msg_name = name
        error = str(_("There is already a style named")) + " " + msg_name
        raise Exception(error)
    
    # Si llegamos aquí, el símbolo no existe, podemos crearlo
    style = Style(
        name = style_name,
        title = title,
        is_default = False,
        type = "US"
    )
    style.save()
    
    rule = Rule(
        style = style,
        name = prefix_name + name,
        title = title,
        abstract = "",
        filter = str(""),
        minscale = json_rule.get('minscale'),
        maxscale = json_rule.get('maxscale'),
        order = json_rule.get('order')
    )
    rule.save()
    
    
    
    library_rule = LibraryRule(
        library = library,
        rule = rule
    )
    library_rule.save()
    
    symbs = json_rule.get('symbolizers')
    for sym in symbs:
        json_sym = json.loads(sym.get('json'))
        if symbol_type == 'ExternalGraphicSymbolizer':
            library_path = utils.check_library_path(library)
            eg_ext, eg_file, eg_format = eg_upload
            file_name = prefix_name + name + eg_ext
            if not utils.save_external_graphic(library_path, eg_file, file_name):
                # antes quedaba un símbolo sin gráfico que no se podía ver ni borrar
                raise Exception(_('The graphic file could not be saved'))
            online_resource = utils.get_online_resource(library, file_name)
            # Siempre la ruta del fichero recién guardado (el editor manda «online_resource_replace»)
            json_sym['online_resource'] = online_resource
            if eg_format:
                json_sym['format'] = eg_format
                
            symbolizer = ExternalGraphicSymbolizer(
                rule = rule,
                order = json_rule.get('order'),
                opacity = json_sym.get('opacity'),
                size = json_sym.get('size'),
                rotation = json_sym.get('rotation'),
                online_resource = json_sym.get('online_resource'),
                format = json_sym.get('format')
            )
            symbolizer.save()
                
        # Marca, línea o polígono: mismos campos y orden (el del JSON del simbolizador) que antes
        if symbol_type == 'PolygonSymbolizer':
            create_library_geometry_symbolizer(rule, 'PolygonSymbolizer', json_sym, json_sym.get('order'))
        elif symbol_type == 'LineSymbolizer':
            create_library_geometry_symbolizer(rule, 'LineSymbolizer', json_sym, json_sym.get('order'))
        elif symbol_type == 'MarkSymbolizer' or symbol_type == 'PointSymbolizer':
            create_library_geometry_symbolizer(rule, 'MarkSymbolizer', json_sym, json_sym.get('order'))
            
    sld_body = sld_builder.build_library_symbol(rule)

    try:
        if gs.createStyle(style.name, sld_body):       
            return True
        else:          
            gs.updateStyle(None, style.name, sld_body)        
            return True
    except Exception as e:
        # Si falla la creación en GeoServer, limpiar lo que se creó en la BD
        # (puede ocurrir en condiciones de carrera)
        error_message = str(e)
        if "There is already a style named" in error_message or "ya existe un estilo" in error_message.lower():
            # Limpiar lo creado
            try:
                library_rule.delete()
            except:
                pass
            try:
                rule.delete()
            except:
                pass
            try:
                style.delete()
            except:
                pass
            # Lanzar el error para que se muestre al usuario
            msg_name = name
            error = str(_("There is already a style named")) + " " + msg_name
            raise Exception(error)
        else:
            # Otro tipo de error, también limpiar
            try:
                library_rule.delete()
            except:
                pass
            try:
                rule.delete()
            except:
                pass
            try:
                style.delete()
            except:
                pass
            raise e
    
def update_symbol(request, json_rule, rule, library_rule, gs):
    # Todo o nada: si GeoServer rechaza el símbolo, la BD vuelve a como estaba
    with transaction.atomic():
        return _update_symbol(request, json_rule, rule, library_rule, gs)


def _publish_library_symbol(gs, style_name, sld_body):
    '''Actualiza el estilo en GeoServer sin borrarlo antes; si no existe, lo crea.'''
    try:
        ok = gs.updateStyle(None, style_name, sld_body)
    except Exception as e:
        LOG.warning('update_symbol: updateStyle %s: %s', style_name, e)
        ok = False
    if not ok and not gs.getStyle(style_name):
        ok = gs.createStyle(style_name, sld_body)
    if not ok:
        message = getattr(gs, 'last_style_error', None) or _('Error creating style')
        raise Exception(utils._short_style_error(message))
    return True


def _update_symbol(request, json_rule, rule, library_rule, gs):
    try:
        name = json_rule.get('name')
        title = json_rule.get('title')
        
        #if _valid_title_regex.search(title) == None:
        #    raise InvalidValue(-1, _("Invalid title: '{value}'. Title should not contain any special characters").format(value=title))
    
        rule.title = title
        rule.save()
        symbol_type = None
        eg_file = None
        
        eg_ext = eg_format = None
        if 'eg-file' in request.FILES:  
            file_name = json_rule.get('file_name').split('/')[-1]
            # PNG (como siempre) o SVG limpio; se valida antes de borrar o cambiar nada
            eg_ext, eg_file, eg_format = external_graphics.prepare_upload(request.FILES['eg-file'])
        
        # Ruta y formato guardados del gráfico: sin fichero nuevo se conservan (la ruta que manda el
        # navegador no se usa nunca: con ella se podía apuntar a cualquier fichero del servidor, que
        # luego acababa dentro del ZIP al exportar la biblioteca)
        old_resource = old_format = None
        for s in Symbolizer.objects.filter(rule=rule):
            if get_ftype(s) == 'ExternalGraphicSymbolizer':
                old_resource = s.externalgraphicsymbolizer.online_resource
                old_format = s.externalgraphicsymbolizer.format
                symbol_type = get_ftype(s)
                # Solo se borra si el nuevo fichero tiene el mismo nombre (se sobrescribe, como
                # siempre). Si cambia la extensión (PNG <-> SVG) el antiguo se conserva: los
                # estilos de capa que importaron este símbolo apuntan a ese fichero.
                if eg_file is not None and file_name == name + eg_ext:
                    utils.delete_external_graphic_img(library_rule.library, file_name)
            s.delete()
            
        for sym in json_rule.get('symbolizers'):

            json_sym = json.loads(sym.get('json'))
            if json_sym.get('type') == 'ExternalGraphicSymbolizer':
                library_path = utils.check_library_path(library_rule.library)
                saved_new = False
                if eg_file is not None:
                    new_file_name = name + eg_ext
                    if not utils.save_external_graphic(library_path, eg_file, new_file_name):
                        raise Exception(_('The graphic file could not be saved'))
                    online_resource = utils.get_online_resource(library_rule.library, new_file_name)
                    # Ruta y formato del fichero nuevo (con PNG -> PNG es la misma ruta de siempre)
                    json_sym['online_resource'] = online_resource
                    json_sym['format'] = eg_format or external_graphics.FORMAT_PNG
                    saved_new = True
                if not saved_new:
                    if old_resource is not None:
                        json_sym['online_resource'] = old_resource
                        json_sym['format'] = old_format
                    elif not utils.is_library_resource(library_rule.library, json_sym.get('online_resource')):
                        json_sym['online_resource'] = ''

                symbolizer = ExternalGraphicSymbolizer(
                    rule = rule,
                    order = json_rule.get('order'),
                    opacity = json_sym.get('opacity'),
                    size = json_sym.get('size'),
                    rotation = json_sym.get('rotation'),
                    online_resource = json_sym.get('online_resource'),
                    format = json_sym.get('format')
                )
                symbolizer.save()
                    
            # Marca, línea o polígono: mismos campos y orden (el del JSON del simbolizador) que antes
            if json_sym.get('type') in ('PolygonSymbolizer', 'LineSymbolizer', 'MarkSymbolizer'):
                create_library_geometry_symbolizer(rule, json_sym.get('type'), json_sym, json_sym.get('order'))
    
        style = Style.objects.get(id=rule.style.id)

        # Antes: deleteStyle + createStyle; si el segundo fallaba, el símbolo desaparecía de GeoServer
        sld_body = sld_builder.build_library_symbol(rule)
        return _publish_library_symbol(gs, style.name, sld_body)
    
    except Exception as e:
        raise e
    
def delete_symbol(rule, library_rule, gs):
    try:
        style = Style.objects.get(id=rule.style.id)
        library = library_rule.library
        # Gráficos del símbolo (se leen antes: al borrar el estilo se borran en cascada)
        resources = list(ExternalGraphicSymbolizer.objects.filter(rule_id=rule.id)
                         .values_list('online_resource', flat=True))

        if gs.deleteStyle(style.name):
            style.delete()
        symbolizers = Symbolizer.objects.filter(rule_id=rule.id)
        for symbolizer in symbolizers:
            symbolizer.delete()
        LibraryRule.objects.filter(id=library_rule.id).delete()
        Rule.objects.filter(id=rule.id).delete()

        # El fichero solo se borra si ningún otro estilo lo usa (antes nunca se borraba:
        # se comparaba con 'ExternalGraphic' y el nombre se suponía .png)
        for resource in set(resources):
            utils.delete_unused_library_graphic(library, resource, exclude_style_ids=(style.id,))
    
    except Exception as e:
        raise e
    
def get_symbol(r, ftype):
    if ftype == 'ExternalGraphicSymbolizer':       
        symbolizer = Symbolizer.objects.filter(rule=r)[0]
        symbol = {
            'id': r.id,
            'name': r.name,
            'title': r.title,
            'minscale': r.minscale,
            'maxscale': r.maxscale,
            'type': ftype,
            'symbolizer_format': symbolizer.externalgraphicsymbolizer.format,
            'symbolizer_size': symbolizer.externalgraphicsymbolizer.size,
            'symbolizer_online_resource': symbolizer.externalgraphicsymbolizer.online_resource,
        }
        
    
    else:
        symbolizers = []
        for s in Symbolizer.objects.filter(rule=r).order_by('order'):
            symbolizers.append(utils.symbolizer_to_json(s))
        symbol = {
            'id': r.id,
            'name': r.name,
            'title': r.title,
            'minscale': r.minscale,
            'maxscale': r.maxscale,
            'order': r.order,
            'type': ftype,
            'symbolizers': utils.json_for_script(symbolizers)
        }
        
    return symbol
    
def get_ftype(s):
    ftype = None
    if hasattr(s, 'externalgraphicsymbolizer'):
        ftype = 'ExternalGraphicSymbolizer'
        
    elif hasattr(s, 'marksymbolizer'):
        ftype = 'MarkSymbolizer'
            
    elif hasattr(s, 'linesymbolizer'):
        ftype = 'LineSymbolizer'
        
    elif hasattr(s, 'polygonsymbolizer'):
        ftype = 'PolygonSymbolizer'
    
    return ftype

def advanced_symbol_count(library):
    '''
    Símbolos de la biblioteca con simbología avanzada (opciones en marcas, líneas o polígonos).
    Las opciones que solo guardan datos del editor (stroke_follows_fill) no cuentan: se exportan igual.
    '''
    rules = LibraryRule.objects.filter(library=library).values_list('rule_id', flat=True)
    with_options = set()
    for model in (MarkSymbolizer, LineSymbolizer, PolygonSymbolizer):
        for sym in model.objects.filter(rule_id__in=list(rules), options__isnull=False).exclude(options=''):
            if symbol_options.of(sym) is not None:
                with_options.add(sym.rule_id)
    return len(with_options)


def export_library(library, library_rules, compat=False):
    '''
    compat=True: los símbolos con simbología avanzada se exportan como clásicos, para poder
    importarlos en versiones anteriores de gvSIG Online (que leerían mal los nuevos).
    '''
    dir_path = tempfile.mkdtemp(suffix='', prefix='tmp-library-')
    resource_path = dir_path+"/resources/"
    os.makedirs(resource_path)
    i=0
    for library_rule in library_rules:
        try:
            file = open(dir_path+"/symbol-"+library_rule.rule.name+"-"+str(i)+".sld",'wb+')
            file.write(sld_builder.build_library_symbol(library_rule.rule, ignore_options=compat))
            file.close()
            sld_utils.copy_resources(library_rule.rule, resource_path)
            
        except Exception as e:
            raise e
            
        i=i+1
   
    
    buffer = io.BytesIO()
    z = zipfile.ZipFile(buffer, "w")
    relroot = dir_path
    for root, dirs, files in os.walk(dir_path):
            rel_path = os.path.relpath(root, relroot)
            if rel_path != ".":
                z.write(root, os.path.relpath(root, relroot))
            for file in files:
                filename = os.path.join(root, file)
                if os.path.isfile(filename): 
                    arcname = os.path.join(os.path.relpath(root, relroot), file)
                    z.write(filename, arcname)
    z.close()
    buffer.seek(0)
    response = HttpResponse(content_type='application/zip; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename='+library.name+'.zip'
    response.write(buffer.read())
    
    utils.__delete_temporaries(dir_path)
    
    return response


def upload_color_ramp_library(name, description, file):
    '''
    Importa una biblioteca de rampas desde un .zip. Todo o nada, y el temporal se borra
    siempre (antes solo se borraba la última carpeta, y nada si algo fallaba).
    '''
    if ColorRampLibrary.objects.filter(name=name).exists():
        raise Exception(_('There is already a library with that name'))
    state = {'tmp': None}
    try:
        with transaction.atomic():
            _upload_color_ramp_library(name, description, file, state)
    finally:
        if state['tmp']:
            utils.__delete_temporaries(state['tmp'])


def _upload_color_ramp_library(name, description, file, state):
    library = ColorRampLibrary(
        name = name,
        description = description
    )
    library.save()
            
    file_path2 = utils.__get_uncompressed_file_upload_path(file)
    state['tmp'] = file_path2
    
    file_list2 = os.listdir(file_path2)
    for file2 in file_list2:
        if os.path.isdir(file_path2+"/"+file2) and not file2.startswith(('.', '__MACOSX')):
            folder = ColorRampFolder(
                name = file2,
                description = file2,
                color_ramp_library_id = library.id
            )
            folder.save()
            
            file_path = file_path2+"/"+file2
            file_list = os.listdir(file_path)
            
            
            for file in file_list: 
                # ficheros ocultos o carpetas (.DS_Store...) hacían fallar toda la importación
                if file.startswith('.') or os.path.isdir(file_path+"/"+file):
                    continue
                LOG.debug('start file: %s', file)
                file_name = file
                m = re.search('color_ramp-(.+?)-[0-9]+', file)
                if m:
                    file_name = m.group(1)
                    
                xmldoc = minidom.parse(file_path+"/"+file)
                itemcolor = xmldoc.getElementsByTagName('Color')
                itemalpha = xmldoc.getElementsByTagName('Alpha')
                aux_items = {}

                for s in itemcolor:
                    key = str(s.attributes['value'].value)
                    if not key in aux_items:
                        aux_items[key] = {}
                    aux = aux_items[key]
                    color_split = s.attributes['rgb'].value.split(',')
                    aux_color = "#{:02x}{:02x}{:02x}".format(int(color_split[0]),int(color_split[1]),int(color_split[2]))
                    aux["color"] = aux_color
                
                for s in itemalpha:
                    key = str(s.attributes['value'].value)
                    if not key in aux_items:
                        aux_items[key] = {}
                    aux = aux_items[key]
                    aux["alpha"] = s.attributes['alpha'].value
                    
                json_items = {}
                json_items["definition"] = []
                for key_item in aux_items:
                    if "color" not in aux_items[key_item]:
                        continue   # transparencia sin color en ese punto: no se puede pintar
                    aux = {
                        'quantity': key_item,
                        'color': aux_items[key_item]["color"],
                        # sin <Alpha> en ese punto: opaco (antes KeyError y fallaba la importación)
                        'alpha': aux_items[key_item].get("alpha", "255")
                    }
                    json_items["definition"].append(aux)
                    
                color_ramp = ColorRamp(
                    name = file_name,
                    definition = json.dumps(json_items),
                    color_ramp_folder_id = folder.id
                )
                color_ramp.save()
                    
                LOG.debug('end file: %s', file)


def build_library_color_ramp(name, color_ramp_definition):
    result = ''
    result += '<?xml version="1.0" encoding="ISO-8859-15"?>'
    result += '<RasterMetaFile version="1.0">'
    result += '<ColorTable name="'+name+'" interpolated="1" version="1.1">'
    
    aux_alpha = ''
    
    color_ramp_json = ast.literal_eval(color_ramp_definition)
    for definition in color_ramp_json["definition"]:
        h = definition["color"].lstrip('#')
        color = tuple(int(h[i:i+2], 16) for i in (0, 2 ,4))
        result += '    <Color value="'+definition["quantity"]+'" name="" rgb="'+str(color[0])+','+str(color[1])+','+str(color[2])+'" interpolated="50.0"/>'
        aux_alpha += '    <Alpha value="'+definition["quantity"]+'" alpha="'+definition["alpha"]+'" interpolated="50.0"/>'
    
    result += aux_alpha
    result += '</ColorTable>'
    result += '</RasterMetaFile>'
    
    return result
    
    

def export_ramp_color_library(library, library_rules):
    dir_path = tempfile.mkdtemp(suffix='', prefix='tmp-library-')
    
    
    for library_rule in library_rules:
        try:
            resource_path = dir_path+"/"+library_rule+"/"
            os.makedirs(resource_path)
            i=0
            for color_ramp in library_rules[library_rule]:
                file = open(resource_path+"/color_ramp-"+color_ramp.name+"-"+str(i)+".rmf",'w+')
                file.write(build_library_color_ramp(color_ramp.name, color_ramp.definition))
                file.close()
                i=i+1
            
        except Exception as e:
            raise e
        
   
    
    buffer = io.BytesIO()
    z = zipfile.ZipFile(buffer, "w")
    relroot = dir_path
    for root, dirs, files in os.walk(dir_path):
            rel_path = os.path.relpath(root, relroot)
            if rel_path != ".":
                z.write(root, rel_path)
            for file in files:
                filename = os.path.join(root, file)
                if os.path.isfile(filename): 
                    arcname = os.path.join(rel_path, file)
                    z.write(filename, arcname)
    z.close()
    buffer.seek(0)
    response = HttpResponse(content_type='application/zip; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename='+library.name+'.zip'
    response.write(buffer.read())
    
    utils.__delete_temporaries(dir_path)
    
    return response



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
    
    string = re.sub('[^a-z0-9 \_\.]', '', string)
    string = string.replace(' ','_')

    return string

def _symbol_groups(sld_path, expected_count):
    """
    Grupos de simbolizadores nuevos (symbol_sld) de la primera regla de un SLD de biblioteca:
    ({índice inicial: (instancia, nodos)}, índices ocupados por esos grupos sin contar el inicial).
    Si el fichero no se puede leer o no cuadra con el lector antiguo: ({}, set()), como siempre.
    """
    from lxml import etree
    try:
        with open(sld_path, 'rb') as f:
            if symbol_sld.MARKER.encode('utf-8') not in f.read():
                return {}, set()
        root = etree.parse(sld_path).getroot()
        rules = root.xpath('//sld:Rule', namespaces={'sld': symbol_sld.SLD})
        if not rules:
            return {}, set()
        nodes = [c for c in rules[0] if isinstance(c.tag, str)
                 and etree.QName(c).localname in symbol_sld.SYMBOLIZER_TAGS]
        if len(nodes) != expected_count:
            return {}, set()
        groups = symbol_sld.plan_groups(nodes, {'PointSymbolizer': MarkSymbolizer, 'LineSymbolizer': LineSymbolizer,
                                                'PolygonSymbolizer': PolygonSymbolizer})
    except Exception as e:
        LOG.warning('upload_library: símbolos nuevos no reconocidos en %s (%s)', sld_path, e)
        return {}, set()
    consumed = set()
    for start, (instance, used) in groups.items():
        consumed.update(range(start + 1, start + used))
    return groups, consumed


_LIB_PREFIX_RE = re.compile(r'^(?:[a-z0-9_]+?_lib_)+')


def _free_style_name(gs, base_name):
    '''Nombre de estilo libre en la BD y en GeoServer (createStyle sobrescribía en silencio).'''
    candidate = base_name
    n = 2
    while Style.objects.filter(name=candidate).exists() or gs.getStyle(candidate) is not None:
        if n > 1000:   # tope: nunca un bucle sin fin si GeoServer responde algo inesperado
            raise Exception(_('There is already a style named') + ' ' + base_name)
        candidate = '%s_%d' % (base_name, n)
        n += 1
    return candidate


def upload_library(name, description, file):
    '''
    Importa una biblioteca desde un .zip. Todo o nada: si algo falla no queda la
    biblioteca a medias (BD, estilos de GeoServer ni carpeta de gráficos) y el
    temporal se borra siempre.
    '''
    gs = geographic_servers.get_instance().get_default_server()
    if Library.objects.filter(name=name).exists():
        raise Exception("Error nombre") #ya existe una biblioteca con ese nombre

    library_dir = os.path.join(settings.MEDIA_ROOT, "symbol_libraries", name)
    dir_existed = os.path.exists(library_dir)
    state = {'styles': [], 'tmp': None}
    try:
        with transaction.atomic():
            _upload_library(gs, name, description, file, state)
    except Exception:
        for style_name in state['styles']:
            try:
                gs.deleteStyle(style_name)
            except Exception:
                LOG.warning('upload_library: no se pudo borrar el estilo %s', style_name)
        if not dir_existed:
            utils.__delete_temporaries(library_dir)
        raise
    finally:
        if state['tmp']:
            utils.__delete_temporaries(state['tmp'])
    gs.reload_nodes()


def _upload_library(gs, name, description, file, state):
    library = Library(
        name = name,
        description = description
    )
    library.save()
    prefix_name= library.name + "_lib_"        
    library_path = utils.check_library_path(library)
    file_path = utils.__get_uncompressed_file_upload_path(file)
    state['tmp'] = file_path
    # Solo imágenes del primer nivel de resources/ (lo que genera la exportación)
    utils.copy_library_resources(file_path+"/resources/", library_path)
    # Los SVG que vienen en el .zip se limpian igual que los subidos a mano; los que no
    # se pueden limpiar se eliminan (su símbolo queda sin imagen, nunca con código).
    for res in os.listdir(library_path):
        if res.lower().endswith('.svg') and not external_graphics.sanitize_svg_file(os.path.join(library_path, res)):
            os.remove(os.path.join(library_path, res))
            LOG.warning('upload_library: SVG descartado al importar (%s)', res)
        
    file_list = os.listdir(file_path)
    for file in file_list:
        # solo los .sld (README, .DS_Store... hacían fallar toda la importación)
        if not os.path.isdir(file_path+"/"+file) and file.lower().endswith('.sld'):
            with open(file_path+"/"+file, 'r') as f:
                sld = sld_reader.parse(f)
                
            # Los símbolos creados a mano se exportan como «<lib>_lib_<nombre>»: sin quitar ese
            # prefijo, cada exportación e importación añadía otro (lib2_lib_lib1_lib_x)
            style_name = _LIB_PREFIX_RE.sub('', remove_accents(sld.NamedLayer[0].Name)) or remove_accents(sld.NamedLayer[0].Name)
            # «Árbol» y «arbol», o prefijos que coinciden, daban el mismo nombre: se numera
            full_name = _free_style_name(gs, prefix_name + style_name)
            style_name = full_name[len(prefix_name):]
            sld.NamedLayer[0].Name = full_name
            style_title = sld.NamedLayer[0].UserStyle[0].FeatureTypeStyle[0].Rule[0].Title
            r = sld.NamedLayer[0].UserStyle[0].FeatureTypeStyle[0].Rule[0]
                
            style = Style(
                name = full_name,
                title = style_title,
                is_default = True,
                type = "US"
            )
            style.save()
                
            rule = Rule(
                style = style,
                name = style_name,
                title = style_title,
                abstract = '',
                filter = str(""),
                minscale = -1 if r.MinScaleDenominator is None else r.MinScaleDenominator,
                maxscale = -1 if r.MaxScaleDenominator is None else r.MaxScaleDenominator,
                order = 0
            )
            rule.save()
                
            library_rule = LibraryRule(
                library = library,
                rule = rule
            )
            library_rule.save()
                
            scount = r.Symbolizer.__len__()-1
            # Símbolos nuevos exportados desde gvSIG Online (marcador gvsigol-symbol): se
            # recuperan con sus opciones; el resto se lee como siempre.
            groups, consumed = _symbol_groups(file_path + "/" + file, r.Symbolizer.__len__())
            for index, s in enumerate(r.Symbolizer):
                if index in groups:
                    instance = groups[index][0]
                    instance.rule = rule
                    instance.order = scount
                    instance.save()
                    scount -= 1
                    continue
                if index in consumed:
                    scount -= 1
                    continue
                if s.original_tagname_ == 'PointSymbolizer':
                    opacity = s.Graphic.Opacity.valueOf_
                    rotation = s.Graphic.Rotation.valueOf_
                    size = s.Graphic.Size.valueOf_
                    if len(s.Graphic.Mark) >= 1:
                        mark = s.Graphic.Mark[0]
                            
                        stroke = '#000000'
                        if mark.Stroke.CssParameter.__len__() > 0:
                            stroke = mark.Stroke.CssParameter[0].valueOf_
                                
                        stroke_width = 1
                        if mark.Stroke.CssParameter.__len__() > 1:
                            stroke_width = mark.Stroke.CssParameter[1].valueOf_
                                
                        stroke_opacity = 1
                        if mark.Stroke.CssParameter.__len__() > 2:
                            stroke_opacity = mark.Stroke.CssParameter[2].valueOf_
                                
                        stroke_dash_array = 'none'
                        if mark.Stroke.CssParameter.__len__() > 3:
                            stroke_dash_array = mark.Stroke.CssParameter[3].valueOf_
                                
                        symbolizer = MarkSymbolizer(
                            rule = rule,
                            order = scount,
                            opacity = opacity,
                            size = size,
                            rotation = rotation,
                            well_known_name = mark.WellKnownName,
                            fill = mark.Fill.CssParameter[0].valueOf_,
                            fill_opacity = mark.Fill.CssParameter[1].valueOf_,
                            stroke = stroke,
                            stroke_width = stroke_width,
                            stroke_opacity = stroke_opacity,
                            stroke_dash_array = stroke_dash_array 
                        )
                        symbolizer.save()
                            
                    if len(s.Graphic.ExternalGraphic) >= 1:
                        external_graphic = s.Graphic.ExternalGraphic[0]
                        # La ruta se rehace en el servidor (carpeta de esta biblioteca + nombre del
                        # fichero limpio): el href del .zip no se copia tal cual a la página
                        href_file = (external_graphic.OnlineResource.href or '').split('/')[-1]
                        new_online_resource = utils.get_online_resource(library, remove_accents(href_file))
                        symbolizer = ExternalGraphicSymbolizer(
                            rule = rule,
                            order = scount,
                            opacity = opacity,
                            size = size,
                            rotation = rotation,
                            online_resource = new_online_resource,
                            format = external_graphic.Format
                        )
                        symbolizer.save()
                            
                elif s.original_tagname_ == 'LineSymbolizer':
                    stroke = '#000000'
                    if s.Stroke:
                        if s.Stroke.CssParameter.__len__() > 0:
                            stroke = s.Stroke.CssParameter[0].valueOf_
                                
                        stroke_width = 1
                        if s.Stroke.CssParameter.__len__() > 1:
                            stroke_width = s.Stroke.CssParameter[1].valueOf_
                                
                        stroke_opacity = 1
                        if s.Stroke.CssParameter.__len__() > 2:
                            stroke_opacity = s.Stroke.CssParameter[2].valueOf_
                                
                        stroke_dash_array = 'none'
                        if s.Stroke.CssParameter.__len__() > 3:
                            stroke_dash_array = s.Stroke.CssParameter[3].valueOf_
                                
                        symbolizer = LineSymbolizer(
                            rule = rule,
                            order = scount,
                            stroke = stroke,
                            stroke_width = stroke_width,
                            stroke_opacity = stroke_opacity,
                            stroke_dash_array =stroke_dash_array                 
                        )
                        symbolizer.save()
                            
                elif s.original_tagname_ == 'PolygonSymbolizer':
                    stroke = '#000000'
                    if s.Stroke.CssParameter.__len__() > 0:
                        stroke = s.Stroke.CssParameter[0].valueOf_
                            
                    stroke_width = 1
                    if s.Stroke.CssParameter.__len__() > 1:
                        stroke_width = s.Stroke.CssParameter[1].valueOf_
                            
                    stroke_opacity = 1
                    if s.Stroke.CssParameter.__len__() > 2:
                        stroke_opacity = s.Stroke.CssParameter[2].valueOf_
                            
                    stroke_dash_array = 'none'
                    if s.Stroke.CssParameter.__len__() > 3:
                        stroke_dash_array = s.Stroke.CssParameter[3].valueOf_
                        
                        
                    symbolizer = PolygonSymbolizer(
                        rule = rule,
                        order = scount,
                        fill = s.Fill.CssParameter[0].valueOf_,
                        fill_opacity = s.Fill.CssParameter[1].valueOf_,
                        stroke = stroke,
                        stroke_width = stroke_width,
                        stroke_opacity = stroke_opacity,
                        stroke_dash_array =stroke_dash_array                
                    )
                    symbolizer.save()
                        
                scount-= 1
                    
            if groups:
                # el lector antiguo no conserva lo nuevo (tramas, marcas...): se genera de nuevo
                sld_body = sld_builder.build_library_symbol(rule)
            else:
                output = io.StringIO()
                sld.export(output, 0)
                sld_body = output.getvalue()
                output.close()
            
            if not gs.createStyle(style.name, sld_body):
                message = getattr(gs, 'last_style_error', None) or _('Error creating style')
                raise Exception('%s: %s' % (style.name, utils._short_style_error(message)))
            state['styles'].append(style.name)

def upload_sld(file):
    rules = []             
    return rules

