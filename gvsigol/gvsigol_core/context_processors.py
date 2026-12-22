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

import gvsigol.settings
from gvsigol_auth import auth_backend

def global_settings(request):
    # The dashboard menu is only populated for staff, so for the rest of users
    # the sidebar is hidden instead of shown empty
    user = getattr(request, 'user', None)
    hide_dashboard_sidebar = not (user is not None and (user.is_staff or user.is_superuser))
    # Ventana de novedades de la versión: import diferido (whats_new carga docs_center)
    try:
        from gvsigol_core import whats_new
        # Solo con novedades de la versión instalada: sin documentación central (o sin novedades.yml)
        # el enlace del pie no abriría nada
        whats_new_on = whats_new.enabled() and whats_new.installed_release() is not None
    except Exception:
        whats_new_on = False
    # return any necessary values
    return {
        'GVSIGOL_VERSION': gvsigol.settings.GVSIGOL_VERSION,
        'INSTALLED_APPS': gvsigol.settings.INSTALLED_APPS,
        'GVSIGOL_TOOLS': gvsigol.settings.GVSIGOL_TOOLS,
        'GVSIGOL_ENABLE_ENUMERATIONS': gvsigol.settings.GVSIGOL_ENABLE_ENUMERATIONS,
        'GVSIGOL_SKIN': gvsigol.settings.GVSIGOL_SKIN,
        'GVSIGOL_NAME': gvsigol.settings.GVSIGOL_NAME,
        'GVSIGOL_SURNAME': gvsigol.settings.GVSIGOL_SURNAME,
        'GVSIGOL_NAME_SHORT': gvsigol.settings.GVSIGOL_NAME_SHORT,
        'GVSIGOL_SURNAME_SHORT': gvsigol.settings.GVSIGOL_SURNAME_SHORT,
        'TEMPORAL_ADVANCED_PARAMETERS': gvsigol.settings.TEMPORAL_ADVANCED_PARAMETERS,
        'AUTH_GROUPS': auth_backend.check_group_support(),
        'AUTH_DASHBOARD_UI': gvsigol.settings.AUTH_DASHBOARD_UI,
        # getattr: settings.py generated before this option existed keep showing the menu
        'STATISTICS_DASHBOARD_UI': getattr(gvsigol.settings, 'STATISTICS_DASHBOARD_UI', True),
        'IFRAME_MODE_UI':  gvsigol.settings.IFRAME_MODE_UI,
        'MANAGE_PERMISSION_UI': gvsigol.settings.MANAGE_PERMISSION_UI,
        'GVSIGOL_CUSTOMER_NAME': gvsigol.settings.GVSIGOL_CUSTOMER_NAME,
        'HIDE_DASHBOARD_SIDEBAR': hide_dashboard_sidebar,
        'MEDIA_ROOT': gvsigol.settings.MEDIA_ROOT,
        'WHATS_NEW_ON': whats_new_on,
    }
