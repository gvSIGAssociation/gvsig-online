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

import requests
from django.utils.translation import gettext as _

from .base import BaseGeocoder


class GoogleMaps(BaseGeocoder):
    type = 'googlemaps'

    def __init__(self, provider):
        self.urls = json.loads(provider.params)
        self.key = self.urls['key']
        super().__init__(provider)

    def get_json_from_url(self, url, params):
        try:
            return super().get_json_from_url(url, dict(params, key=self.key))
        except requests.RequestException as e:
            # El mensaje original lleva la URL con la clave y acabaría en el log
            raise requests.ConnectionError('Google Maps: %s' % type(e).__name__) from None

    def geocode(self, query, exactly_one=False):
        provider = self.providers[0]
        found = self.get_json_from_url(self.urls['candidates_url'], {'input': query}) or {}
        return [{
            'address': row['description'],
            'type': self.type,
            'source': self.type,
            'category': provider.category,
            'data': row,
            'image': str(provider.image),
        } for row in found.get('predictions', [])]

    def _result(self, row):
        return {
            'address': row['formatted_address'],
            'lat': row['geometry']['location']['lat'],
            'lng': row['geometry']['location']['lng'],
            'srs': self.srs,
        }

    def find_fields(self, fields):
        query = fields['data']['description']
        if not query:
            return {}
        found = self.get_json_from_url(self.urls['find_url'], {'address': query}) or {}
        if found.get('results'):
            return self._result(found['results'][0])
        return found if 'error_message' in found else {}

    def lookup(self, lon, lat, temas=None):
        found = self.get_json_from_url(self.urls['reverse_url'], {'latlng': str(lat) + ',' + str(lon)}) or {}
        if found.get('results'):
            return self._result(found['results'][0])
        if found.get('status') == 'OVER_QUERY_LIMIT':
            raise QuotaExceeded()
        return None

    def reverse(self, coordinate, exactly_one=True, language='es', temas=None):
        try:
            return super().reverse(coordinate, exactly_one, language, temas)
        except QuotaExceeded:
            return dict(self.not_found(coordinate), address=_('Not founded. The rate-limit is exceeded for this API'))

    def not_found(self, coordinate):
        return dict(super().not_found(coordinate), address=_('Not founded'))


class QuotaExceeded(Exception):
    pass
