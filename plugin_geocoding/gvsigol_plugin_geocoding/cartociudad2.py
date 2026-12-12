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
@author: Jose Badia <jbadia@scolab.es>
'''
import json

from django.utils.translation import gettext as _

from . import settings
from .base import BaseGeocoder, text


class CartoCiudad2(BaseGeocoder):
    """Servicio web de CartoCiudad (IGN)."""
    type = 'new_cartociudad'
    srs = 'EPSG:4258'
    filters = ('poblacion_filter', 'municipio_filter', 'provincia_filter', 'comunidad_autonoma_filter')

    def __init__(self, provider):
        self.urls = settings.GEOCODING_PROVIDER['new_cartociudad']
        self.params = json.loads(provider.params)
        super().__init__(provider)

    def geocode(self, query, exactly_one=False):
        '''
        www.cartociudad.es/geocoder/api/geocoder/candidatesJsonp?q=blasco ibañez&limit=10
        '''
        params = {
            'q': query,
            'autocancel': True,
            'limit': self.params.get('max_results'),
            'cod_postal_filter': self.params.get('cod_postal_filter', ''),
        }
        for name in self.filters:
            if self.params.get(name):
                params[name] = self.params[name]
        provider = self.providers[0]
        rows = self.get_json_from_url(self.urls['candidates_url'], params)
        for row in rows:
            row['category'] = provider.category
            row['image'] = str(provider.image)
            row['srs'] = self.srs
        return rows

    def find_fields(self, fields):
        '''
        http://www.cartociudad.es/geocoder/api/geocoder/findJsonp?q=blasco ibañez
        '''
        found = self.get_json_from_url(self.urls['find_url'], {
            'id': fields['id'],
            'address': fields['address'],
            'source': self.type,
            'type': fields['type'],
            'tip_via': fields['tip_via'],
            'portal': fields['portalNumber'],
            'cod_postal_filter': settings.CARTOCIUDAD_INE_MUN_FILTER,
        })
        if isinstance(found, dict):
            found['address'] = fields['address']  # el detalle solo trae el nombre de la vía
        return found

    def lookup(self, lon, lat, temas=None):
        '''
        http://www.cartociudad.es/geocoder/api/geocoder/reverseGeocode?lon=-4.702148&lat=39.727469
        '''
        found = self.get_json_from_url(self.urls['reverse_url'], {'lat': lat, 'lon': lon})
        if not isinstance(found, dict):
            return None
        found['source'] = self.type
        found['srs'] = self.srs
        return found

    def not_found(self, coordinate):
        return dict(super().not_found(coordinate), address=_('Not founded'))

    def reverse_label(self, raw):
        street = ' '.join(p for p in (text(raw.get('tip_via')), text(raw.get('address'))) if p)
        return ', '.join(p for p in (street, text(raw.get('portalNumber')), text(raw.get('muni'))) if p)
