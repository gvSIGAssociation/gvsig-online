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
import json

from .base import BaseGeocoder, text


class GenericAPI(BaseGeocoder):
    """Servicio con la API del geocodificador de IDE Uruguay; sus URL se configuran en el proveedor."""
    type = 'generic'
    place_fields = ('municipio', 'provincia')       # datos del lugar que se envían al pedir el detalle
    street_field, crossing_field = 'idCalle', 'idCalleEsq'
    has_buildings = True                            # admite inmuebles, y manzana y solar

    def __init__(self, provider):
        self.urls = json.loads(provider.params)
        super().__init__(provider)

    def geocode(self, query, exactly_one=False):
        rows = self.get_json_from_url(self.urls['candidates_url'], {'q': query, 'limit': self.urls['max_results']})
        for row in rows:
            row['category'] = self.providers[0].category
            self.adapt(row)
        return rows

    def adapt(self, row):
        if row['address'] is None:
            row['address'] = ''

    def find_fields(self, fields):
        params = {
            'type': fields['type'],
            'id': fields['id'],
            'idcalle': fields[self.street_field],
            'idcalleEsq': fields[self.crossing_field],
            'nomvia': fields['nomVia'],
            'source': self.type,
        }
        for name in self.place_fields:
            params[name] = fields[name]
        if text(fields['portalNumber']) != '0':
            params['portal'] = fields['portalNumber']
        if text(fields['letra']):
            params['letra'] = fields['letra']
        if text(fields['km']) != '0':
            params['km'] = fields['km']
        if self.has_buildings:
            params['inmueble'] = text(fields['inmueble'])
            if params['inmueble']:
                params['type'] = 'inmueble'
            if text(fields['manzana']):
                params['manzana'] = fields['manzana']
                params['solar'] = fields['solar']
        # Puede haber varios resultados (portales repetidos, por ejemplo)
        found = self.get_json_from_url(self.urls['find_url'], params)
        if not isinstance(found, list):
            return []
        for row in found:
            row['source'] = self.type
            row['srs'] = self.srs
        return found

    def lookup(self, lon, lat, temas=None):
        found = self.get_json_from_url(self.urls['reverse_url'], {'latitud': lat, 'longitud': lon})
        if not isinstance(found, list) or not found:
            return None
        found[0]['source'] = self.type
        return found[0]
