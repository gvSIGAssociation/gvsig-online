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
@author: Javier Rodrigo <jrodrigo@scolab.es>
'''
from django.utils.translation import gettext_noop as _
import environ

STATISTICS=[{
    'id': 'gvsigol_auth',
    'count': 1,
    'operation': 'login',
    'reverse_petition': True,
    'title': _('Login requests'),
    'target_title': _('User'),
    'target_field': 'username'
}]


env = environ.Env(
    # set casting, default value
    USE_USER_CACHE=(bool, True),
    USER_CACHE_UPDATE_INTERVAL=(int, 600),
    GEOSERVER_LEGACY_ROLE_NAME_FORMAT=(bool, True),
    GVSIGOL_SUPERUSER_ROLE=(str, 'admin'),
    GVSIGOL_STAFF_ROLE=(str, 'staff'),
)

USE_USER_CACHE = env('USE_USER_CACHE')
USER_CACHE_UPDATE_INTERVAL = env('USER_CACHE_UPDATE_INTERVAL')
GEOSERVER_LEGACY_ROLE_NAME_FORMAT = env('GEOSERVER_LEGACY_ROLE_NAME_FORMAT')
GVSIGOL_SUPERUSER_ROLE = env('GVSIGOL_SUPERUSER_ROLE')
GVSIGOL_STAFF_ROLE = env('GVSIGOL_STAFF_ROLE')