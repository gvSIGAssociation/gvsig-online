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
from gvsigol import settings
from gvsigol_plugin_geocoding import settings as geocoding_setting
from gvsigol_services.models import Datastore
from django.utils.translation import gettext as _
import json
from gvsigol_core.models import Project

# Dependen de Solr: los que ya existen siguen funcionando, pero no se pueden dar de alta.
# Se migran con el comando migrate_solr_providers.
OBSOLETE_TYPES = ('cartociudad', 'user')
DATASTORE_TYPES = ('cartociudad', 'user', 'postgres')
# Consultan tablas propias: solo responden a quien puede ver alguno de sus proyectos (access.py) y no se
# asignan solos a los proyectos nuevos
OWN_DATA_TYPES = ('postgres', 'user')

def get_default_provider_icon():
    return settings.BASE_URL + '/static/img/geocoding/toponimo.png'
    #return '/gvsigonline/static/img/geocoding/toponimo.png'

class Provider(models.Model):   
    type = models.CharField(max_length=100)
    category = models.CharField(max_length=100, null=True, blank=True)
    
    #datastore = models.ForeignKey(Datastore, null=True, blank=True)
    #resource = models.CharField(max_length=100, null=True, blank=True)   
    params = models.TextField()
    
    #table_name = models.CharField(max_length=100, null=True, blank=True)
    is_active = models.BooleanField(default=True)

    image = models.ImageField(upload_to='images', default=get_default_provider_icon, null=True, blank=True)
    order = models.IntegerField(null=False, default=10)
    last_update = models.DateTimeField(auto_now_add=False, null=True, blank=True) 

    projects = models.ManyToManyField(Project, related_name='providers', blank=True)
    include_new_projects = models.BooleanField(default=False, null=True, blank=True)
    
    @property
    def is_obsolete(self):
        return self.type in OBSOLETE_TYPES

    @property
    def is_broken(self):
        """El proveedor usa un almacén de datos que ya no existe o no lo tiene indicado."""
        if self.type not in DATASTORE_TYPES:
            return False
        try:
            datastore_id = json.loads(self.params).get('datastore_id')
        except (ValueError, AttributeError):
            return True
        return not datastore_id or not Datastore.objects.filter(id=datastore_id).exists()

    def __str__(self):
        values = dict(geocoding_setting.GEOCODING_SUPPORTED_TYPES).get(self.type)
        cadena = str(values)
        
        if self.type == 'googlemaps' or self.type == 'nominatim' or self.type == 'new_cartociudad' or self.type == 'ide_uy' or self.type == 'uy_sudir':
            return cadena
        
        params = json.loads(self.params)
        if 'datastore_id' in params:
            datastore = Datastore.objects.filter(id=params['datastore_id']).first()
            if datastore is None:
                return cadena
            cadena = cadena + '  (' + str(datastore.name)
            if self.type == 'user' or self.type == 'postgres':
                cadena = cadena + ' - ' + params['resource'] #+ ' (' + params['id_field'] + ', ' + params['text_field'] + ', ' + params['geom_field'] + ')'           
            cadena = cadena + ')'
        
        return  cadena


class CachedResponse(models.Model):
    """Respuesta de un servicio externo (ver cache.py)."""
    key = models.CharField(max_length=64, primary_key=True)
    value = models.TextField()
    expires = models.DateTimeField(db_index=True)


def translations_placeholder():
    test = _("gvsigol_plugin_geocoding manual title")
    test = _("gvsigol_plugin_geocoding manual desc")