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

"""
@author: Javier Rodrigo <jrodrigo@scolab.es>
"""
import json
import logging
from concurrent.futures import ThreadPoolExecutor, wait

from django.db import connections

from .base import read_address
from .cartociudad import Cartociudad
from .cartociudad2 import CartoCiudad2
from .generic import GenericAPI
from .geocoder_postgres import GeocoderPostgres
from .googlemaps import GoogleMaps
from .icv import icv
from .ide_uy import IdeUY
from .limits import SEARCH_TIMEOUT
from .models import Provider
from .nominatim import Nominatim
from .uy_sudir import UY_SuDIR

logger = logging.getLogger(__name__)

PROVIDER_CLASSES = {c.type: c for c in (
    CartoCiudad2, Nominatim, icv, GoogleMaps, IdeUY, GenericAPI, GeocoderPostgres, Cartociudad, UY_SuDIR)}


def geocoder_key(provider_type):
    """Los proveedores 'user' comparten geocodificador con 'cartociudad' (el índice de Solr)."""
    return 'cartociudad' if provider_type == 'user' else provider_type


class Geocoder():
    """Conjunto de proveedores con los formatos de respuesta de siempre.

    El código nuevo debe usar service.py, que da un formato único y limita los proveedores a los que
    puede consultar cada usuario.
    """

    def __init__(self):
        self.geocoders = []  # [{tipo: geocodificador}], en el orden de los proveedores

    def add_provider(self, provider):
        key = geocoder_key(provider.type)
        geocoder = self.get(key)
        if geocoder:
            geocoder.append(provider)
        elif key in PROVIDER_CLASSES:
            self.geocoders.append({key: PROVIDER_CLASSES[key](provider)})

    def items(self):
        return [item for geocoder_types in self.geocoders for item in geocoder_types.items()]

    def get(self, geocoder_type):
        return next((geocoder for key, geocoder in self.items() if key == geocoder_type), None)

    def subset(self, provider_ids, types=None):
        """Copia limitada a esos proveedores (ver access.visible_provider_ids) y, si se indican, a esos tipos."""
        other = Geocoder()
        for key, geocoder in self.items():
            geocoder = geocoder.subset(provider_ids, types)
            if geocoder is not None:
                other.geocoders.append({key: geocoder})
        return other

    def run(self, operation):
        """[(geocodificador, resultado de operation(geocodificador))], en el orden de los proveedores.

        Se consultan a la vez, así que uno lento no suma su espera a la de los demás. Los que fallan o no
        llegan antes de SEARCH_TIMEOUT se anotan en el log y quedan fuera.
        """
        items = self.items()
        if len(items) == 1:
            outcomes = [self._attempt(operation, *items[0])]
        elif items:
            executor = ThreadPoolExecutor(max_workers=len(items))
            futures = [executor.submit(self._attempt_in_thread, operation, *item) for item in items]
            wait(futures, timeout=SEARCH_TIMEOUT)
            executor.shutdown(wait=False)
            outcomes = [future.result() if future.done() else None for future in futures]
            for (key, _geocoder), future in zip(items, futures):
                if not future.done():
                    logger.warning("Geocoder %s no ha respondido en %s s", key, SEARCH_TIMEOUT)
        else:
            outcomes = []
        return [(geocoder, outcome) for (_key, geocoder), outcome in zip(items, outcomes) if outcome]

    def _attempt(self, operation, key, geocoder):
        try:
            return operation(geocoder)
        except Exception:
            logger.exception("Geocoder %s failed", key)
            return None

    def _attempt_in_thread(self, operation, key, geocoder):
        try:
            return self._attempt(operation, key, geocoder)
        finally:
            connections.close_all()  # las de este hilo, si el proveedor ha usado el ORM

    def search_candidates(self, query):
        found = self.run(lambda geocoder: geocoder.geocode(query, exactly_one=False))
        return {
            "query": query,
            "suggestions": [suggestion for _geocoder, suggestions in found for suggestion in suggestions],
        }

    def find_candidate(self, address):
        """Detalle de una sugerencia; `address` es su JSON, con las claves «address[campo]» o sin ellas."""
        fields = read_address(address)
        geocoder = self.get(geocoder_key(fields.get('source') or 'new_cartociudad'))
        return {
            "address": geocoder.find(fields) if geocoder else {}
        }

    def get_location_address(self, query, type, temas=None):
        geocoder = self.get(type)
        return geocoder.reverse(query.split(',')[:2], temas=temas) if geocoder else {}

    # ---- GeoETL

    def geocoding_direct_from_etl(self, query, geocoder_type):
        self.add_provider(Provider.objects.get(type=geocoder_type))
        try:
            suggestions = self.get(geocoder_type).geocode(query, exactly_one=False)
        except Exception:
            logger.exception("Geocoder %s failed", geocoder_type)
            return {}
        # La primera de las más parecidas al texto buscado
        suggestion = min(suggestions, key=lambda s: self.damerau_levenshtein_distance(query, s['address'] or ''))
        return self.find_candidate(json.dumps(suggestion))

    def geocoding_reverse_from_etl(self, x, y, geocoder_type):
        self.add_provider(Provider.objects.get(type=geocoder_type))
        geocoder = self.get(geocoder_type)
        if geocoder_type in ('generic', 'ide_uy', 'uy_sudir', 'nominatim'):
            # Sin resultado, GeoETL deja vacía la dirección si hay una excepción; con reverse()
            # escribiría «Not found» en los datos
            found = geocoder.lookup(x, y)
            if not found:
                raise LookupError('%s: no address at %s, %s' % (geocoder_type, x, y))
            return found
        return geocoder.reverse([x, y])

    def damerau_levenshtein_distance(self, string1, string2):

        s1 = string1.lower()

        s2 = string2.lower()

        #Cálculo de la distancia
        d = {}
        lenstr1 = len(s1)
        lenstr2 = len(s2)
        for i in range(-1,lenstr1+1):
            d[(i,-1)] = i+1
        for j in range(-1,lenstr2+1):
            d[(-1,j)] = j+1

        for i in range(lenstr1):
            for j in range(lenstr2):
                if s1[i] == s2[j]:
                    cost = 0
                else:
                    cost = 1
                d[(i,j)] = min(
                    d[(i-1,j)] + 1,
                    d[(i,j-1)] + 1,
                    d[(i-1,j-1)] + cost,
                    )
                if i and j and s1[i]==s2[j-1] and s1[i-1] == s2[j]:
                    d[(i,j)] = min (d[(i,j)], d[i-2,j-2] + cost)

        dDL= d[lenstr1-1,lenstr2-1]

        return dDL
