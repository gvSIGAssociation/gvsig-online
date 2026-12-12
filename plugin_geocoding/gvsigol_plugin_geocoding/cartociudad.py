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
import logging

import requests

from gvsigol_services.models import Datastore
from . import settings
from .base import BaseGeocoder

logger = logging.getLogger('gvsigol')


class Cartociudad(BaseGeocoder):
    """Obsoleto: proveedores 'cartociudad' y 'user', que comparten un índice de Solr."""
    type = 'cartociudad'
    srs = 'EPSG:4258'

    def __init__(self, provider):
        self.urls = settings.GEOCODING_PROVIDER['cartociudad']
        self.providers = [provider]


    def set_database_config(self,provider):
        try:
            params = json.loads(provider.params)

            datastore_id = params["datastore_id"]
            datastore = Datastore.objects.get(id=datastore_id)
            connection_params = json.loads(datastore.connection_params)

            response = requests.get(url=self.urls['configuration_url'], params=connection_params, timeout=8)
            return response.status_code == 200
        except Exception:
            logger.exception("Cartociudad source configuration failed")
            return False


    def append(self, provider):
        self.providers.append(provider)
        if provider.type == 'cartociudad':
            self.set_database_config(provider)


    def geocode(self, query, exactly_one=False):
        '''
        http://localhost:8090/geocodersolr/api/geocoder/candidatesJsonp?q=casas&autocancel=true&limit=20&countrycodes=es
        '''

        params = {
            'q': query,
            'autocancel': self.urls['autocancel'],
            'limit': self.urls['max_results'],
            'countrycodes':self.urls['country_codes'],
            'priority': json.dumps(self.get_provider_priority()),
            'filter_ine_mun': settings.CARTOCIUDAD_INE_MUN_FILTER
        }

        #url = "?".join((self.urls['candidates_url'], urlencode(params)))
        return self.get_json_from_url(self.urls['candidates_url'], params)

    def find_fields(self, fields):
        '''
        http://localhost:8090/geocodersolr/api/geocoder/candidatesJsonp?q=casas&autocancel=true&limit=20&countrycodes=es
        '''

        if fields['source'] == 'user':
            params = {
                'id': fields['id'],
                'address': fields['address'],
                'source': fields['source'],
                'type': fields['type'],
                'lat': fields['lat'],
                'lng': fields['lng'],
                'srs' : 'EPSG:4258'
            }
            return params

        params = {
            'id': fields['id'],
            'address': fields['address'],
            'source': fields['source'],
            'type': fields['type'],
            'tip_via': fields['tip_via'],
            'portal': fields['portalNumber'],
            'filter_ine_mun': settings.CARTOCIUDAD_INE_MUN_FILTER
        }

        #url = "?".join((self.urls['candidates_url'], urlencode(params)))
        json_result =  self.get_json_from_url(self.urls['find_url'], params)
        if not json_result:
            updated_data = False
            for provider in self.providers:
                if provider.type == 'cartociudad':
                    updated_data = self.set_database_config(provider)
            if updated_data:
                json_result = self.get_json_from_url(self.urls['find_url'], params)
                if json_result:
                    json_result['srs'] = self.srs

        return json_result




    def lookup(self, lon, lat, temas=None):
        '''
        http://localhost:8090/geocodersolr/api/geocoder/candidatesJsonp?q=casas&autocancel=true&limit=20&countrycodes=es
        '''
        schema = 'cartociudad'
        for provider in self.providers:
            if provider.type == 'cartociudad':
                params = json.loads(provider.params)

                datastore_id = params["datastore_id"]
                datastore = Datastore.objects.get(id=datastore_id)
                connection_params = json.loads(datastore.connection_params)

                if 'schema' in connection_params:
                    schema = connection_params['schema']

        params = {
            'lat': lat,
            'lon': lon,
            'schema': schema,
            'srs' : 'EPSG:4258'
        }

        json_result =  self.get_json_from_url(self.urls['reverse_url'], params)
        if not json_result:
            updated_data = False
            for provider in self.providers:
                if provider.type == 'cartociudad':
                    updated_data = self.set_database_config(provider)
            if updated_data:
                json_result = self.get_json_from_url(self.urls['reverse_url'], params)

        return json_result


    def get_json_from_url(self, url, params):
        data = super().get_json_from_url(url, params)
        providers = {'%s-%s' % (p.type, p.pk): p for p in self.providers}
        if isinstance(data, list):
            # El índice de Solr es común: fuera los resultados de proveedores que no están en esta búsqueda
            data = [row for row in data if row['source'] != 'user' or row['resource'] in providers]
        for row in data if isinstance(data, list) else [data]:
            if row['source'] == 'user' and row.get('resource') in providers:
                row['image'] = str(providers[row['resource']].image)
        return data


    def not_found(self, coordinate):
        return []


    def provider_of(self, raw):
        for provider in self.providers:
            if '%s-%s' % (provider.type, provider.pk) in (raw.get('resource'), raw.get('type')):
                return provider
        return next((p for p in self.providers if p.type == raw.get('source')), self.providers[0])


    def get_provider_priority(self):
        num_total = self.providers.__len__()
        providers_order = {}
        if num_total != 0:
            step = 1/float(num_total)
            for provider in self.providers:
                table_name = provider.type+'-'+str(provider.pk)
                order = provider.order
                if(order == 0 or order >= num_total):
                    order = num_total-1
                providers_order[table_name] = ((num_total-order)*step)
        return providers_order
