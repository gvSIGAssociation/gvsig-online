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
@author: José Badía <jbadia@scolab.es>
'''
from django.db import models
try:
    from django.db.models import JSONField
except ImportError:
    from django_jsonfield_backport.models import JSONField
from gvsigol_services.models import Layer
from django.utils.translation import gettext as _


__WELL_KNOWN_LABELS = ( # just needed for triggering xgettext makemessages detection
    ('Circle', _('Circle')),
    ('Square', _('Square')),
    ('Triangle', _('Triangle')),
    ('star', _('star')),
    ('cross', _('Cross')),
    )

WELL_KNOWN_NAMES = (
    ('circle', 'Círculo'),
    ('square', 'Cuadrado'),
    ('triangle', 'Triángulo'),
    ('star', 'Estrella'),
    ('cross', 'Cruz'),
)

class IntegralFloatField(models.FloatField):
    '''
    Número decimal que se lee como entero cuando no tiene decimales (1.0 -> 1).

    Sustituye a IntegerField en grosores, tamaños y opacidad de las marcas: admite valores como
    0.5, y los valores existentes (todos enteros) se siguen leyendo como int, de modo que el SLD,
    el JSON del editor, las exportaciones y el estilo del SPA no cambian ("1", nunca "1.0").
    '''

    @staticmethod
    def _integral(value):
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return value

    def from_db_value(self, value, expression, connection, *args):
        return self._integral(value)

    def to_python(self, value):
        return self._integral(super().to_python(value))


UNIQUE_SYMBOL = 'US'
UNIQUE_VALUES = 'UV'
INTERVALS = 'IN'
EXPRESSIONS = 'EX'
COLOR_TABLES = 'CT'
CLUSTERED_POINTS = 'CP'
CHARTS = 'CH'
AREA_AGGREGATION = 'AG'
MULTISCALE_CHOROPLETH = 'MS'
LEGEND_TYPES = (
    (UNIQUE_SYMBOL, 'Unique symbol'),
    (UNIQUE_VALUES, 'Unique values'),
    (INTERVALS, 'Intervals'),
    (EXPRESSIONS, 'Expressions'),
    (CLUSTERED_POINTS, 'Clustered Points'),
    (COLOR_TABLES, 'Color table'),
    (CHARTS, 'Graphics'),
    (AREA_AGGREGATION, 'Area aggregation'),
    (MULTISCALE_CHOROPLETH, 'Multiscale choropleth'),
)

class Style(models.Model):   
    name = models.CharField(max_length=100)
    title = models.CharField(max_length=100, blank=True, null=True)   
    is_default = models.BooleanField(default=False)
    type = models.CharField(max_length=2, choices=LEGEND_TYPES, default=UNIQUE_SYMBOL)
    minscale = models.FloatField(null=True, blank=True, default=-1)
    maxscale = models.FloatField(null=True, blank=True, default=-1)
    order = models.IntegerField(null=False, default=0)
    has_custom_legend = models.BooleanField(default=False)
    custom_legend_url = models.CharField(max_length=250, blank=True, null=True)
    sld = models.TextField(null=True, blank=True)
    # Configuración propia del tipo (JSON en texto). Hoy solo la usa 'AG' (area_aggregation.py).
    options = models.TextField(null=True, blank=True)
    
    def __str__(self):
        return self.name

class StyleLayer(models.Model):
    style = models.ForeignKey(Style, on_delete=models.CASCADE)
    layer = models.ForeignKey(Layer, on_delete=models.CASCADE)  
    
    def __str__(self):
        return self.layer.name + ' - ' + self.style.name
      
class Rule(models.Model):
    style = models.ForeignKey(Style, on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    title = models.CharField(max_length=500, blank=True, null=True)
    abstract = models.CharField(max_length=500, blank=True, null=True)
    filter = models.CharField(max_length=5000, blank=True, null=True)    
    minscale = models.FloatField(null=True, blank=True, default=-1)
    maxscale = models.FloatField(null=True, blank=True, default=-1)
    order = models.IntegerField(null=False, default=0)
    
class Symbolizer(models.Model):
    rule = models.ForeignKey(Rule, on_delete=models.CASCADE)
    order = models.IntegerField(null=False, default=0)
    
# options: opciones avanzadas (JSON en texto, compatible con Django 2; ver symbol_options.py).
# NULL = simbolizador "antiguo": se genera exactamente como siempre.
class MarkSymbolizer(Symbolizer):
    opacity = IntegralFloatField(default=1)
    size = IntegralFloatField(default=8)
    rotation = models.IntegerField(default=0)
    well_known_name = models.CharField(max_length=25, choices=WELL_KNOWN_NAMES, default='circle')
    fill = models.CharField(max_length=100)
    fill_opacity = models.FloatField(default=1.0)
    stroke = models.CharField(max_length=100)
    stroke_width = IntegralFloatField(default=1)
    stroke_opacity = models.FloatField(default=1.0)
    stroke_dash_array = models.CharField(max_length=100)
    options = models.TextField(null=True, blank=True)
    
class ExternalGraphicSymbolizer(Symbolizer):
    opacity = models.IntegerField(default=1)
    size = models.IntegerField(default=8)
    rotation = models.IntegerField(default=0)
    online_resource = models.CharField(max_length=1000)
    format = models.CharField(max_length=100)
    
class LineSymbolizer(Symbolizer):
    stroke = models.CharField(max_length=100)
    stroke_width = IntegralFloatField(default=1)
    stroke_opacity = models.FloatField(default=1.0)
    stroke_dash_array = models.CharField(max_length=100)
    options = models.TextField(null=True, blank=True)
    
class PolygonSymbolizer(Symbolizer):
    fill = models.CharField(max_length=100)
    fill_opacity = models.FloatField(default=1.0)
    stroke = models.CharField(max_length=100)
    stroke_width = IntegralFloatField(default=1)
    stroke_opacity = models.FloatField(default=1.0)
    stroke_dash_array = models.CharField(max_length=100)
    options = models.TextField(null=True, blank=True)
    
class TextSymbolizer(Symbolizer):
    is_actived = models.BooleanField(default=False)
    label = models.CharField(max_length=100)
    font_family = models.CharField(max_length=100)
    font_size = models.IntegerField(default=12)
    font_style = models.CharField(max_length=100)
    font_weight = models.CharField(max_length=100)
    fill = models.CharField(max_length=100)
    fill_opacity = models.FloatField(default=1.0)
    halo_radius = models.IntegerField(default=12)
    halo_fill = models.CharField(max_length=100)
    halo_fill_opacity = models.FloatField(default=1.0)
    anchor_point_x = models.FloatField(default=0.5)
    anchor_point_y = models.FloatField(default=-1.5)
    # Opciones avanzadas de etiquetado (JSON en texto, compatible con Django 2; ver label_options.py).
    # NULL = etiqueta "antigua": se genera exactamente como siempre.
    options = models.TextField(null=True, blank=True)

class ColorMap(models.Model):
    type = models.CharField(max_length=100)
    extended = models.BooleanField(default=False)
    
class ColorMapEntry(models.Model):
    order = models.IntegerField(null=False, default=0)
    color_map = models.ForeignKey(ColorMap, on_delete=models.CASCADE)
    color = models.CharField(max_length=100)
    quantity = models.FloatField()
    label = models.CharField(max_length=100)
    opacity = models.FloatField(default=1.0)
    
class RasterSymbolizer(Symbolizer):
    opacity = models.FloatField(default=1.0)
    color_map = models.OneToOneField(ColorMap, null=True, on_delete=models.CASCADE)


# Tipos hijos de Symbolizer (herencia multitabla)
SYMBOLIZER_CHILDREN = ('marksymbolizer', 'externalgraphicsymbolizer', 'linesymbolizer', 'polygonsymbolizer',
                       'textsymbolizer', 'rastersymbolizer', 'rastersymbolizer__color_map')


def symbolizers_with_children(queryset):
    """
    Simbolizadores con su tipo hijo ya cargado en la misma consulta. Sin esto, cada
    hasattr(s, 'marksymbolizer')... lanza una consulta por tipo y simbolizador (N+1 al generar
    el SLD o los editores de estilos con muchas reglas). No cambia el resultado.
    """
    return queryset.select_related(*SYMBOLIZER_CHILDREN)
   
class Library(models.Model):
    name = models.CharField(max_length=100, blank=False, null=False)
    description = models.CharField(max_length=500, blank=True, null=True)
    
    def __str__(self):
        return self.name
 
class LibraryRule(models.Model):
    library = models.ForeignKey(Library, on_delete=models.CASCADE)
    rule = models.ForeignKey(Rule, on_delete=models.CASCADE)
    
    def __str__(self):
        return self.library.name + ' - ' + self.rule.name

class ColorRampLibrary(models.Model):
    name = models.CharField(max_length=100, blank=False, null=False)
    description = models.CharField(max_length=500, blank=True, null=True)
    
    def __str__(self):
        return self.name
    
class ColorRampFolder(models.Model):
    name = models.CharField(max_length=100, blank=False, null=False)
    description = models.CharField(max_length=500, blank=True, null=True)
    color_ramp_library = models.ForeignKey(ColorRampLibrary, on_delete=models.CASCADE)
    
    def __str__(self):
        return self.name
   
class ColorRamp(models.Model):
    name = models.CharField(max_length=100, blank=False, null=False)
    definition = models.TextField()
    color_ramp_folder = models.ForeignKey(ColorRampFolder, on_delete=models.CASCADE)
    
    def __str__(self):
        return self.name


class MapboxStyleCache(models.Model):
    """
    Caché de estilos Mapbox GL generados por capa.
    Almacena el JSON completo de get_all_styles_for_layer().
    
    La caché se invalida automáticamente cuando se guarda o elimina un Style
    asociado a la capa (ver signals.py).
    """
    layer = models.OneToOneField(
        Layer,
        on_delete=models.CASCADE,
        related_name='mapbox_cache',
        primary_key=True,
        help_text="Capa a la que pertenece esta caché"
    )
    json_cache = JSONField(
        help_text="JSON completo con tile_url, source_layer y styles[]"
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        help_text="Fecha de creación de la caché"
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        help_text="Fecha de última actualización de la caché"
    )
    
    class Meta:
        verbose_name = 'Mapbox Style Cache'
        verbose_name_plural = 'Mapbox Style Caches'
    
    def __str__(self):
        return f"Cache for Layer {self.layer_id}"