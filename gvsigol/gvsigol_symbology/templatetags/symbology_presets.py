# -*- coding: utf-8 -*-
'''
{% symbol_presets_json %}: catálogo de símbolos predefinidos (symbol_presets.catalog) traducido al
idioma de la petición, como <script type="application/json" id="gol-symbol-presets">. Lo lee
SymbolPresets.js; si la etiqueta falta en una página, el botón «Predefinidos» no se muestra.
'''
from django import template
from django.utils.html import json_script

from gvsigol_symbology import symbol_presets

register = template.Library()


@register.simple_tag
def symbol_presets_json():
    return json_script(symbol_presets.catalog(), 'gol-symbol-presets')
