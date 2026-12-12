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
from geopy.geocoders import Nominatim as Nominatim_geocoder
from geopy.exc import GeocoderServiceError, GeocoderTimedOut, GeocoderUnavailable
import json
import logging
import threading
import time
from urllib.parse import urlparse
from gvsigol import settings
from .base import BaseGeocoder
from .cache import cached

logger = logging.getLogger('gvsigol')

PUBLIC_HOST = 'nominatim.openstreetmap.org'

class Nominatim(BaseGeocoder):
    type = 'nominatim'
    _rate_lock = threading.Lock()
    _last_request = 0.0
    
    def __init__(self, provider):
        self.geolocators = {}  # por id de proveedor
        super().__init__(provider)


    def _endpoint(self, url):
        """Host y esquema que espera geopy. geopy añade /search al dominio."""
        parsed = urlparse((url or '').strip())
        scheme = parsed.scheme or 'https'
        host = parsed.netloc
        path = (parsed.path or '').rstrip('/')
        if path.endswith('/search'):
            path = path[:-len('/search')].rstrip('/')
        # El servicio público solo responde en HTTPS; el HTTP devuelve 301.
        if host == PUBLIC_HOST:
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
        self.geolocators[provider.pk] = {
            'geocoder': Nominatim_geocoder(scheme=scheme, domain=domain, user_agent=user_agent, timeout=10), 
            'provider': provider,
            'country_code': country_code,
            'domain': domain
        }
        super().append(provider)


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
        except (GeocoderServiceError, GeocoderTimedOut, GeocoderUnavailable) as exc:
            logger.warning('Nominatim rechazó la búsqueda %r (%s). Reintento.', query, exc)
            self._respect_rate_limit()
            return geocoder.geocode(query, **kwargs)
        
        
    def _cached(self, geolocator, key, load):
        # La política del servidor público obliga a guardar los resultados. Con uno propio se
        # pregunta siempre, para ver los cambios de sus datos al momento.
        if geolocator['domain'] != PUBLIC_HOST:
            return load()
        return cached(['nominatim'] + key, load)


    def _search(self, geolocator, query):
        """[[dirección, lat, lon]]"""
        def load():
            rows = []
            for location in self._query_locations(geolocator, query) or []:
                raw = getattr(location, 'raw', None) or {}
                rows.append([location.address or raw.get('display_name'), raw.get('lat'), raw.get('lon')])
            return rows
        key = ['search', ' '.join(str(query).split()).lower(), geolocator['country_code'].lower()]
        return self._cached(geolocator, key, load)


    def geocode(self, query, exactly_one=False):
        suggestions = []
        if not query or not str(query).strip():
            return suggestions

        for geolocator in [self.geolocators[p.pk] for p in self.providers]:
            try:
                rows = self._search(geolocator, query)
            except Exception:
                logger.exception('Error al geocodificar %r con Nominatim', query)
                continue
            for address, lat, lon in rows:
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
    
    
    def find_fields(self, fields):
        return {
            'source': self.type,
            'type': fields['type'],
            'address': fields['address'],
            'id': fields['address'],
            'lat': fields['lat'],
            'lng': fields['lng'],
            'srs': self.srs,
        }


    def lookup(self, lon, lat, temas=None):
        for provider in self.providers:
            geolocator = self.geolocators[provider.pk]

            def load():
                found = geolocator['geocoder'].reverse([lat, lon], exactly_one=True, language='es')
                return [found.address, found.raw['lat'], found.raw['lon']] if found and found.address else []

            found = self._cached(geolocator, ['reverse', str(lat), str(lon)], load)
            if found:
                return {
                    'source': self.type,
                    'type': self.type,
                    'address': found[0],
                    'id': found[0],
                    'lat': found[1],
                    'lng': found[2],
                    'srs': self.srs,
                }
        return None


    def provider_of(self, raw):
        for provider in self.providers:
            if raw.get('type') == 'nominatim-' + str(provider.pk):
                return provider
        return self.providers[0]
