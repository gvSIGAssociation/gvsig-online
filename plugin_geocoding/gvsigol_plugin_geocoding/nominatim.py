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
from builtins import RuntimeError
'''
@author: Jose Badia <jbadia@scolab.es>
'''
from django.utils.translation import gettext as _
from geopy.geocoders import Nominatim as Nominatim_geocoder
from geopy.exc import GeocoderServiceError, GeocoderTimedOut, GeocoderUnavailable
import json
import logging
import threading
import time
from urllib.parse import urlparse
from gvsigol import settings

logger = logging.getLogger('gvsigol')

class Nominatim():
    _rate_lock = threading.Lock()
    _last_request = 0.0
    
    def __init__(self, provider):
        self.geolocators = []
        self.append(provider)
        
        
    def is_unique_instance(self):
        return True  
    
        
    def get_type(self):
        return 'nominatim'


    def _endpoint(self, url):
        """Host y esquema que espera geopy. geopy añade /search al dominio."""
        parsed = urlparse((url or '').strip())
        scheme = parsed.scheme or 'https'
        host = parsed.netloc
        path = (parsed.path or '').rstrip('/')
        if path.endswith('/search'):
            path = path[:-len('/search')].rstrip('/')
        # El servicio público solo responde en HTTPS; el HTTP devuelve 301.
        if host == 'nominatim.openstreetmap.org':
            scheme = 'https'
        return scheme, host + path


    def _respect_rate_limit(self):
        # Nominatim público admite como mucho una petición por segundo.
        with Nominatim._rate_lock:
            elapsed = time.monotonic() - Nominatim._last_request
            if elapsed < 1.0:
                time.sleep(1.0 - elapsed)
            Nominatim._last_request = time.monotonic()
    
    
    def append(self, provider):
        params = json.loads(provider.params)
        scheme, domain = self._endpoint(params.get('url') or 'https://nominatim.openstreetmap.org')
        country_code = (params.get('country_codes') or '').strip()
        app_name = getattr(settings, 'GVSIGOL_NAME', None) or 'gvSIG Online'
        app_version = getattr(settings, 'GVSIGOL_VERSION', None) or ''
        user_agent = (app_name + ' ' + app_version).strip()
        self.geolocators.append({
            'geocoder': Nominatim_geocoder(scheme=scheme, domain=domain, user_agent=user_agent, timeout=10), 
            'provider': provider,
            'country_code': country_code
        })


    def _query_locations(self, geolocator, query):
        kwargs = {
            'exactly_one': False,
            'limit': 10,
            'language': 'es',
            'addressdetails': True,
        }
        country_code = geolocator.get('country_code')
        if country_code:
            kwargs['country_codes'] = country_code

        geocoder = geolocator['geocoder']
        self._respect_rate_limit()
        try:
            return geocoder.geocode(query, **kwargs)
        except GeocoderTimedOut:
            raise  # ya ha esperado el tiempo máximo: repetir lo doblaría
        except (GeocoderServiceError, GeocoderUnavailable) as exc:
            logger.warning('Nominatim rechazó la búsqueda %r (%s). Reintento.', query, exc)
            self._respect_rate_limit()
            return geocoder.geocode(query, **kwargs)
        
        
    def geocode(self, query, exactly_one):
        suggestions = []
        if not query or not str(query).strip():
            return suggestions

        for geolocator in self.geolocators:
            try:
                locations = self._query_locations(geolocator, query)
            except Exception:
                logger.exception('Error al geocodificar %r con Nominatim', query)
                continue
            for location in locations or []:
                raw = getattr(location, 'raw', None) or {}
                lat = raw.get('lat')
                lon = raw.get('lon')
                address = location.address or raw.get('display_name')
                if not address or lat is None or lon is None:
                    continue
                category = geolocator['provider'].category or 'Nominatim'
                suggestions.append({
                    'source': 'nominatim',
                    'type': 'nominatim-' + str(geolocator['provider'].id),
                    'address': address,
                    'id': address,
                    'lat': lat,
                    'lng': lon,
                    'image': str(geolocator['provider'].image),
                    'category': category,
                })
        
        return suggestions
    
    
    def find(self, address_str, exactly_one):
        locations = json.loads(address_str)
        suggestion = {}
        suggestion['source'] = locations['address[source]']
        suggestion['type'] = locations['address[type]']
        suggestion['address'] = locations['address[address]']
        suggestion['id'] = locations['address[address]']
        suggestion['lat'] = locations['address[lat]']
        suggestion['lng'] = locations['address[lng]']
        suggestion['srs'] = 'EPSG:4326'

        return suggestion
        
        
    def reverse(self, coordinate, exactly_one, language): 
        #point = query.split(',')
        coordinate2 = [coordinate[1], coordinate[0]]
        suggestion = {}
        for geolocator in self.geolocators:
            l = geolocator['geocoder'].reverse(coordinate2,exactly_one=True,language='es')
            if l.address:
                suggestion = {}
                suggestion['source'] = 'nominatim'
                suggestion['type'] = 'nominatim'
                suggestion['address'] = l.address
                suggestion['id'] = l.address
                suggestion['lat'] = l._raw['lat']
                suggestion['lng'] = l._raw['lon'] 
                suggestion['srs'] = 'EPSG:4326'
                return suggestion
        
        suggestion = {}
        suggestion['source'] = 'nominatim'
        suggestion['type'] = 'nominatim'
        suggestion['address'] = _('Not founded')
        suggestion['lat'] = coordinate[1]
        suggestion['lng'] = coordinate[0]
        suggestion['srs'] = 'EPSG:3857'
        return suggestion
        