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

# Quick-start development settings - unsuitable for production
# See https://docs.djangoproject.com/en/1.9/howto/deployment/checklist/

import os
import ldap
import django
import django.conf.locale
from django.conf import settings
from django_auth_ldap.config import LDAPSearch
from django.utils.translation import gettext_lazy as _
from django.core.files.storage import FileSystemStorage
import datetime
from gvsigol.utils import import_settings
import environ
import json
import sys

def _parse_octal_mode(value):
    """Parse a permission mode written as 640, 0640 or 0o640."""
    if isinstance(value, int):
        return value
    text = str(value).strip().lower()
    if text.startswith('0o'):
        text = text[2:]
    return int(text, 8)

def _parse_size(value):
    """Tamaño en bytes escrito como 53687091200, 500M, 50G o 1T (múltiplos de 1024). 0 = sin límite."""
    if isinstance(value, int):
        return value
    text = str(value).strip().upper().rstrip('B')
    units = {'K': 1024, 'M': 1024 ** 2, 'G': 1024 ** 3, 'T': 1024 ** 4}
    if text and text[-1] in units:
        return int(float(text[:-1]) * units[text[-1]])
    return int(text)

print ("INFO: Ejecutando settings.py !!...........................................")
GVSIGOL_VERSION = '4.5.0-dev'
print("INFO: gvSIG Online version: " + GVSIGOL_VERSION)
if os.environ.get("DEBUG")=='True':
    print ("INFO: Current environment:")
    for name, value in os.environ.items():
        print("{0}: {1}".format(name, value))

# Build paths inside the project like this: os.path.join(BASE_DIR, ...)
if '__file__' in globals():
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
else:
    BASE_DIR = os.path.join(os.path.abspath(os.getcwd()), "gvsigol")

if os.environ.get("UWSGI_ENABLED") and os.environ.get("UWSGI_ENABLED")=='True': 
    default_static_dir="/opt/gvsigonline/static"
    default_static_url="/static/"
else:
    default_static_dir=str(os.path.join(BASE_DIR, 'assets'))
    default_static_url="/gvsigonline/static/"

# not all supported languages will be enabled in LANGUAGES
_all_gvsigol_supported_languages = {
    'es': _('Spanish'),
    'ca-es-valencia': _('Valencian'),
    'ca': _('Catalan'),
    'en': _('English'),
    'pt': _('Portuguese'),
    'de': _('German'),
    'pt-br': _('Brazilian Portuguese'),
    'eu': _('Basque')
}

# Define default environment 
env = environ.Env(
    # set casting, default value
    DEBUG=(bool, False),    
    BASE_URL=(str,'https://localhost'),
    # Capas externas: bloquear también las redes privadas (10/8, 172.16/12, 192.168/16, fc00::/7,
    # 100.64/10) al descargar capacidades desde el servidor (gvsigol_services.url_safety).
    # Loopback, enlace local (metadatos de nube), multicast y reservadas se bloquean siempre.
    EXTERNAL_LAYERS_BLOCK_PRIVATE_NETWORKS=(bool, False),
    STATIC_ROOT=(str,default_static_dir),
    STATIC_URL=(str,default_static_url),
    MEDIA_ROOT=(str,'/opt/gvsigol_data/'),
    MEDIA_URL=(str,'/media/'),
    DOCS_URL=(str, '/docs/'),
    DOCS_PATH=(str, '/opt/gvsigonline/docs'),
    ALLOWED_HOST_NAMES=(list,['http://localhost:8000']),
    GVSIGOL_PLUGINS=(list),
    GVSIGOL_SKIN=(str,'skin-elegant'),
    DB_HOST=(str,'localhost'),
    DB_PORT=(str,'5432'),
    DB_USER=(str,'gvsigonline'),
    DB_PASS=(str,'gvsigonline'),
    DB_NAME=(str,'gvsigonline'),
    DB_JNDI_NAME=(str, ''),
    POSTGIS_VERSION=(tuple,(2,3,3)),
    LANGUAGES = (tuple, ('es','en')),
    EXTRA_MIDDLEWARE = (list,[]),
    GVSIGOL_CUSTOMER_NAME = (str,'gvsig'),
    VIEWER_DEFAULT_CRS=(str,'EPSG:4326'),
    FALLBACK_VIEWER_UI=(str,'bootstrap_ui'), # fallback for existing projects
    DEFAULT_VIEWER_UI=(str,'react_spa_ui'), # default for new projects
    VIEWER_UI_CHOICES=(list,['react_spa_ui', 'bootstrap_ui']), # available viewer UIs
    SUPPORTED_CRS =(list,["3857", "4326"]),
    SUPPORTED_FORMATS =(list,["image/png", "image/jpeg", "vector-tiles"]),
    # Auth
    DJANGO_AUTHENTICATION_BACKENDS=(tuple,()),
    GVSIGOL_AUTH_BACKEND=(str,'gvsigol_auth'), # deprecated, use GVSIGOL_AUTH_PROVIDER
    GVSIGOL_AUTH_PROVIDER=(str,None), # for the moment, default to GVSIGOL_AUTH_BACKEND
    GVSIGOL_ROLE_PROVIDER= (str,None), # for the moment, default to GVSIGOL_AUTH_BACKEND
    GVSIGOL_AUTH_MIDDLEWARE=(str,''),
    OIDC_VERIFY_SSL=(bool, True),
    # Setup support for proxy headers
    USE_X_FORWARDED_HOST=(bool,True),
    SECURE_PROXY_SSL_HEADER=(tuple,('HTTP_X_FORWARDED_PROTO', 'https')),
    AUTH_DASHBOARD_UI=(bool,True),
    # If false, the "Statistics" entry (gvsigol_statistics) is not shown in the dashboard menu.
    # Statistics are still recorded and the views keep working.
    STATISTICS_DASHBOARD_UI=(bool,True),
    # If true, user info cannot be edited from the dashboard, although setting roles, groups
    # or superuser or staff flags can be changed.
    AUTH_READONLY_USERS=(bool,False),
    # UI
    IFRAME_MODE_UI=(bool,False),
    MANAGE_PERMISSION_UI=(bool,True),
    #csrf
    CSRF_TRUSTED_ORIGINS = (list, ['http://localhost', 'http://localhost:9000', 'https://localhost']),
    CSRF_TRUSTED_ORIGINS_DJANGO2 = (list,None),
    #cors
    CORS_ALLOWED_ORIGINS = (list,['http://localhost:8000']),    
    CORS_ALLOW_CREDENTIALS = (bool,True),
    CORS_ORIGIN_ALLOW_ALL = (bool,False),
    CORS_REPLACE_HTTPS_REFERER = (bool,False),
    # frontend SPA
    USE_SPA_PROJECT_LINKS = (bool,False),
    FRONTEND_BASE_URL = (str,'/spa'),
    # TODO: revisar si es necesaria o podemos usar la anterior. 
    # Esta variable puede ser una url completa, no un path y se usa en el view.py de la app, ej. app_libra
    FRONTEND_REDIRECT_URL = (str,'/spa'),
    # Vacías: el login y el logout siguen en Django. Si se definen, login_user y
    # logout_user redirigen al front (auth básica, p. ej. libra hasta GVLOGIN).
    FRONTEND_LOGIN_URL = (str,''),
    FRONTEND_LOGOUT_URL = (str,''),
    #Log level
    LOG_LEVEL=(str,"DEBUG"),
    # LDAP
    LDAP_ENABLED=(bool,False),
    LDAP_HOST=(str,'localhost'),
    LDAP_PORT=(str,'389'),
    LDAP_ROOT_DN=(str,'dc=local,dc=gvsigonline,dc=com'),
    LDAP_BIND_USER=(str,'cn=admin,dc=local,dc=gvsigonline,dc=com'),
    LDAP_BIND_PASSWD=(str,'gvsigonline'),
    LDAP_AD_SUFFIX=(str,''),
    #CELERY
    #TODO: split string host, pass, etc
    CELERY_BROKER_URL=(str,'pyamqp://gvsigol:12345678@localhost:5672/gvsigol'),
    CELERY_TASK_ALWAYS_EAGER =(bool,False),
    CELERY_RESULT_EXPIRES=(int,259200),  # Resultados expiran en 3 días por defecto (259200 segundos)
    # Caché compartida de GeoCopilot (DatabaseCache): ver CACHES más abajo
    GEOCOPILOT_SHARED_CACHE=(bool,False),
    # Session
    SECRET_KEY=(str,'qz$rai5n3e1!13k&7ug1db72@-&g#r2o%bem68#-z+5um%etgk'),
    #Email    
    EMAIL_BACKEND_ACTIVE=(bool,True),
    EMAIL_USE_TLS=(bool,True),
    EMAIL_HOST=(str,'localhost'),
    EMAIL_HOST_USER=(str,''),
    EMAIL_HOST_PASSWORD=(str,''),
    EMAIL_PORT=(str,'587'),
    EMAIL_TIMEOUT=(str,'60'),
    DEFAULT_FROM_EMAIL=(str,'noreply@gvsigonline.com'),
    #Bing
    BING_KEY=(str,''),
    SENDFILE_BACKEND=(str,'django_sendfile.backends.simple'),
    DATA_UPLOAD_MAX_MEMORY_SIZE=(int, 26214400), # The default size 2621440 (2.5M) is too small and prevents adding external layers from servers having large getcapabilites document
    FILE_UPLOAD_DIRECTORY_PERMISSIONS=(int, 0o774),
    FILE_DEFAULT_PERMISSIONS=(_parse_octal_mode, 0o640),
    FOLDER_DEFAULT_PERMISSIONS=(_parse_octal_mode, 0o750),
    #DRF
    DRF_PAGE_SIZE=(int,100),
    DRF_DEFAULT_AUTHENTICATION_CLASSES=(list,[]),
    #Countries
    COUNTRIES_ONLY = (list, []),
    COUNTRIES_FIRST = (list, []),
    COUNTRIES_FIRST_BREAK = (str,"----"),
    GEOSERVER_USE_KEEPALIVE = (bool,True),
    # Añadir a GeoServer (2.24+) la regla de URL checks que permite los iconos de las
    # bibliotecas de símbolos (MEDIA_ROOT/symbol_libraries). Desactivado: no se toca GeoServer.
    GEOSERVER_ENSURE_SYMBOL_URLCHECK = (bool, False),

    UI_HIDEN_PROJECTS_PREFIX=(str,'_'),
    FILEMANAGER_NEW_UI=(bool, False),  # interfaz nueva del gestor de ficheros (explorador)
    DOCS_ROOT=(str, ''),  # documentación central (gvsig_doc/gvSIG); vacío = buscarla junto a gvsigol; off = no usarla
    DOCS_BUNDLE_URL=(str, 'https://docs.gvsig-services.com/paquete/{release}/manuales.tar.gz'),  # paquete que descarga docs_fetch; {release} = release de GVSIGOL_VERSION (4.4, 4.5… o dev)
    DOCS_PUBLIC_URL=(str, 'https://docs.gvsig-services.com'),  # web pública de la documentación: la abren los manuales externos (gvSIG Mapps)
    DOCS_FEEDBACK_EMAIL=(str, ''),  # dirección para comentarios sobre los manuales (botón en el lector); vacío = sin botón
    WHATS_NEW_ENABLED=(str, 'auto'),  # ventana de novedades de la versión: auto (sí, salvo en LIBRA) | true | false
    WHATS_NEW_HIDDEN=(list, []),  # ids de novedades.yml que no se muestran en este despliegue, separados por comas
    FILEMANAGER_NEW_POPUP=(bool, False),  # selector de ficheros (?popup=1) con la interfaz nueva
    FILEMANAGER_UPLOAD_MAX_SIZE=(_parse_size, 50 * 1024 ** 3),  # tamaño máximo por fichero en la subida por trozos
    GDALTOOLS_BASEPATH=(str,''),
    GDALTOOLS_CMD_PREFIX=(str,''),
    GDAL_LIBRARY_PATH=(str, ''),
    GDAL_LIBRARY_PATH_DJANGO4=(str, '')
)
ENVIRON_FILE = os.path.join(BASE_DIR, '.env')
environ.Env.read_env(ENVIRON_FILE)

# Eliminando warnings molestos  
import requests
from requests.packages.urllib3.exceptions import InsecureRequestWarning
requests.packages.urllib3.disable_warnings(InsecureRequestWarning)

# SECURITY WARNING: keep the secret key used inogc_fid production secret!
SECRET_KEY = env('SECRET_KEY')
if len(SECRET_KEY) == 14:
    # It has not been replaced by deployment scripts
    # Generate a random one
    SECRET_FILE = os.path.join(BASE_DIR, 'gvsigol', 'secret.txt')
    try:
        SECRET_KEY = open(SECRET_FILE).read().strip()
    except IOError:
        try:
            from django.core.management.utils import get_random_secret_key
            SECRET_KEY = get_random_secret_key()
            secret = open(SECRET_FILE, 'w')
            secret.write(SECRET_KEY)
            secret.close()
            os.chmod(SECRET_FILE, 0o400)
        except IOError:
            Exception('Please create a %s file with random characters to generate your secret key!' % SECRET_FILE)

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = env('DEBUG')

ALLOWED_HOSTS = ['*']
USE_X_FORWARDED_HOST = env('USE_X_FORWARDED_HOST')
SECURE_PROXY_SSL_HEADER = env('SECURE_PROXY_SSL_HEADER')

# Maintain int PKs consistent with existing installations; migrate explicitly if needed in the future
DEFAULT_AUTO_FIELD = 'django.db.models.AutoField'

# Suppress django_jsonfield_backport warning on Django >= 3.1 (it becomes a no-op alias there)
SILENCED_SYSTEM_CHECKS = ['django_jsonfield_backport.W001']

# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',    
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.gis',
    'django.contrib.sites',
    'rest_framework',
    ############# CORE ################
    'gvsigol_audit',  # Sistema de auditoría (debe ir antes de gvsigol_core)
    'gvsigol_statistics',
    'gvsigol_auth',
    'gvsigol_services',
    'gvsigol_symbology',
    'gvsigol_filemanager',
    'gvsigol_core',
    'actstream',
    #### DEPENDENCIES ######,
    'django_celery_beat',
    'django_celery_results',  # Para almacenar resultados de Celery en la DB
]

# environment
#from dotenv import load_dotenv
#load_dotenv()

# default environment

#Load plugins
#plugins = envos.getenv("GVSIGOL_PLUGINS").split(",")

GVSIGOL_PLUGINS= env('GVSIGOL_PLUGINS')
for i in GVSIGOL_PLUGINS:
    print("INFO: Loading plugin " + i)
    INSTALLED_APPS.append(i)


# corsheader
try:
    __import__('corsheaders')
    INSTALLED_APPS.append('corsheaders')
except ImportError:
    print('ERROR: No ha instalado la libreria corsheaders')
    
try:
    __import__('drf_yasg')
    INSTALLED_APPS.append('drf_yasg')
except ImportError:
    print('ERROR: No ha instalado la libreria drf_yasg')

# django_extensions
try:
    __import__('django_extensions')
    INSTALLED_APPS.append('django_extensions')
except ImportError:
    print('WARNING: No ha instalado la libreria django_extensions')

# oidc_mozilla
if 'gvsigol_plugin_oidc_mozilla' in INSTALLED_APPS:
    INSTALLED_APPS.append('mozilla_django_oidc')

ACTSTREAM_SETTINGS = {
    'FETCH_RELATIONS': True,
    'USE_JSONFIELD': True,
}


MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.locale.LocaleMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'gvsigol_core.db_session_user.DbSessionUserMiddleware',  # usuario de la petición en las conexiones a datastores
    'gvsigol_audit.audit_middleware.AuditMiddleware',  # Auditoría de APIs REST y vistas Django
    'django.contrib.auth.middleware.PersistentRemoteUserMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

"""
Variable EXTRA_MIDDLEWARE is a list of middleware classes to be added to the MIDDLEWARE list.
It's documented at https://devel.scolab.eu/issues/14791

The syntax is:
EXTRA_MIDDLEWARE=previous_middleware:middleware_class:next_middleware
or
EXTRA_MIDDLEWARE=previous_middleware1:middleware_class1:next_middleware1:previous_middleware2:middleware_class2:next_middleware2:...

If previous_middleware and next_middleware are not provided, the middleware_class is added to the end of the list.
If next_middleware is provided, the middleware_class is added before the next_middleware.
If previous_middleware is provided, the middleware_class is added after the previous_middleware.
If both previous_middleware and next_middleware are provided, the middleware_class is added before the next_middleware (previous middleware is ignored).
"""
try:
    _extra_middleware = [x.split(':') for x in env('EXTRA_MIDDLEWARE')]
    for _previous_middleware, _mdlwr, _next_middleware in _extra_middleware:
        if _next_middleware:
            _insert_at = MIDDLEWARE.index(_next_middleware)
            MIDDLEWARE.insert(_insert_at, _mdlwr)
        elif _previous_middleware:
            _insert_at = MIDDLEWARE.index(_previous_middleware) + 1
            MIDDLEWARE.insert(_insert_at, _mdlwr)
        else:
            MIDDLEWARE.append(_mdlwr)
except:
    print('ERROR: Incorrect syntax in EXTRA_MIDDLEWARE variable')

try:
    __import__('corsheaders')
    MIDDLEWARE.append('corsheaders.middleware.CorsMiddleware')
except ImportError:
    print('ERROR: No ha instalado la libreria corsheaders')

# try:
#     __import__('csp')
#     MIDDLEWARE.append('csp.middleware.CSPMiddleware')
# except ImportError:
#     print('ERROR: No ha instalado la libreria django-csp')

CORS_ORIGIN_ALLOW_ALL = env('CORS_ORIGIN_ALLOW_ALL')
CORS_ALLOWED_ORIGINS = env('CORS_ALLOWED_ORIGINS')
CORS_ALLOW_CREDENTIALS = env('CORS_ALLOW_CREDENTIALS')
if env('CORS_REPLACE_HTTPS_REFERER'):
    # django-cors-headers no longer provides CORS_REPLACE_HTTPS_REFERER and raises an error in last versions
    CORS_REPLACE_HTTPS_REFERER = env('CORS_REPLACE_HTTPS_REFERER')
CORS_EXPOSE_HEADERS = ('X-Cache-Task-Id', 'X-History-Txid')


if env('CSRF_TRUSTED_ORIGINS_DJANGO2') and django.VERSION[0] == 2:
    CSRF_TRUSTED_ORIGINS = env('CSRF_TRUSTED_ORIGINS_DJANGO2')
else:
    CSRF_TRUSTED_ORIGINS = env('CSRF_TRUSTED_ORIGINS')

CRONTAB_ACTIVE = True
ROOT_URLCONF = 'gvsigol.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [
            os.path.join(BASE_DIR, 'gvsigol_statistics/templates'),
            os.path.join(BASE_DIR, 'gvsigol_auth/templates'),
            os.path.join(BASE_DIR, 'gvsigol_core/templates'),
            os.path.join(BASE_DIR, 'gvsigol_services/templates'),
            os.path.join(BASE_DIR, 'gvsigol_symbology/templates'),
            os.path.join(BASE_DIR, 'gvsigol_filemanager/templates'),
        ],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [        
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'gvsigol_core.context_processors.global_settings',
                'django.contrib.messages.context_processors.messages',
                'django.template.context_processors.i18n',
                'django.template.context_processors.media',
            ],
        },
    },
]

WSGI_APPLICATION = 'gvsigol.wsgi.application'


# Database
# https://docs.djangoproject.com/en/1.9/ref/settings/#databases
DATABASES = {
    'default': {
        'ENGINE': 'django.contrib.gis.db.backends.postgis',
        #'ENGINE': 'django.db.backends.postgresql_psycopg2',
        'NAME': env('DB_NAME'),
        'USER': env('DB_USER'), # WARNING: Do not write any password here!!!! Store them in 'settings_passwords.py' for local development
        'PASSWORD': env('DB_PASS'), # WARNING: Do not write any password here!!!! Store them in 'settings_passwords.py' for local development
        'HOST': env('DB_HOST'),
        'PORT': env('DB_PORT'),
        'TEST': {
            'NAME': 'test',
        }, 
    }
}
POSTGIS_VERSION = env('POSTGIS_VERSION')

#DATABASE_ROUTERS = ['gvsigol.routers.DatabaseRouter']

DATABASE_ROUTERS = []

# Import routers from plugins
GVSIGOL_PLUGINS= env('GVSIGOL_PLUGINS')
for i in GVSIGOL_PLUGINS:    
    try:
        aux = i + '.routers'
        __import__(aux)
        #from aux import *
        print("INFO: Import database router " + i)
        DATABASE_ROUTERS.append(aux+'.Router')
    except Exception as e:
        pass 

AUTH_WITH_REMOTE_USER = False

# Password validation
# https://docs.djangoproject.com/en/1.9/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',},
]

GVSIGOL_LDAP = {
    'ENABLED': env('LDAP_ENABLED'),
    'HOST': env('LDAP_HOST'),
    'PORT': env('LDAP_PORT'),
    'DOMAIN': env('LDAP_ROOT_DN'),
    'USERNAME': env('LDAP_BIND_USER'),
    'PASSWORD': env('LDAP_BIND_PASSWD'),
    'AD': env('LDAP_AD_SUFFIX')
}    

AUTHENTICATION_BACKENDS = (
    #'django.contrib.auth.backends.RemoteUserBackend',
    'django.contrib.auth.backends.ModelBackend',
)

#Load auth backends
if env('LDAP_ENABLED'):
    AUTHENTICATION_BACKENDS = ('django_auth_ldap.backend.LDAPBackend', ) + AUTHENTICATION_BACKENDS
AUTHENTICATION_BACKENDS = AUTHENTICATION_BACKENDS + env('DJANGO_AUTHENTICATION_BACKENDS')
print ("INFO: Additional AUTHENTICATION_BACKENDS = " + str(env('DJANGO_AUTHENTICATION_BACKENDS')))

LOGIN_URL = 'gvsigol_authenticate_user'
GVSIGOL_AUTH_BACKEND = env('GVSIGOL_AUTH_BACKEND')
"""
GVSIGOL_AUTH_BACKEND is deprecated, use GVSIGOL_AUTH_PROVIDER and GVSIGOL_ROLE_PROVIDER instead
"""
"""
GVSIGOL_AUTH_PROVIDER: authentication only (login URLs and views, DRF authentication, middleware).

GVSIGOL_ROLE_PROVIDER: despite its name, it selects the implementation of the whole
gvsigol_auth.auth_backend API, i.e. user, group and role management (add_user, update_user,
delete_user, get_users_details, set_roles, get_roles, has_role...), not only roles.
Valid values:
  - 'gvsigol_auth': Django tables (with LDAP sync if LDAP is enabled).
  - The name of a plugin that defines backend_implementation (e.g. 'gvsigol_plugin_oidc_mozilla'
    for Keycloak).
Supported combinations (AUTH_PROVIDER / ROLE_PROVIDER):
  - gvsigol_auth / gvsigol_auth: Django users and roles, optionally with LDAP.
  - gvsigol_plugin_oidc_mozilla / gvsigol_plugin_oidc_mozilla: OIDC login, Keycloak manages users and roles.
  - gvsigol_plugin_oidc_mozilla / gvsigol_auth: OIDC login (e.g. GVLOGIN), users and roles
    in the Django tables (e.g. LIBRA, synchronized by GVCLAU). Users created from the admin UI
    are local Django users.
If the configured provider can't be loaded, startup fails with ImproperlyConfigured.
"""
GVSIGOL_AUTH_PROVIDER = env('GVSIGOL_AUTH_PROVIDER', default=GVSIGOL_AUTH_BACKEND)
GVSIGOL_ROLE_PROVIDER = env('GVSIGOL_ROLE_PROVIDER', default=GVSIGOL_AUTH_BACKEND)
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "index"
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
if GVSIGOL_AUTH_PROVIDER != 'gvsigol_auth':
    import_settings(GVSIGOL_AUTH_PROVIDER+".settings", globals())
GVSIGOL_AUTH_MIDDLEWARE = env('GVSIGOL_AUTH_MIDDLEWARE')
AUTH_LDAP_SERVER_URI = "ldap://" + env('LDAP_HOST') + ":" + env('LDAP_PORT')
AUTH_LDAP_ROOT_DN = env('LDAP_ROOT_DN')
AUTH_LDAP_USER_SEARCH = LDAPSearch(env('LDAP_ROOT_DN'), ldap.SCOPE_SUBTREE, "(uid=%(user)s)")
AUTH_LDAP_CONNECTION_OPTIONS = {
    ldap.OPT_REFERRALS: 0,
    ldap.OPT_PROTOCOL_VERSION: ldap.VERSION3,
    ldap.OPT_NETWORK_TIMEOUT: 10.0,
    ldap.OPT_TIMEOUT: 30.0,
}
AUTH_DASHBOARD_UI = env('AUTH_DASHBOARD_UI')
STATISTICS_DASHBOARD_UI = env('STATISTICS_DASHBOARD_UI')
AUTH_READONLY_USERS = env('AUTH_READONLY_USERS')
OIDC_VERIFY_SSL = env('OIDC_VERIFY_SSL')

if GVSIGOL_AUTH_PROVIDER == 'gvsigol_plugin_oidc_mozilla' :
    _insert_at = MIDDLEWARE.index('django.contrib.auth.middleware.AuthenticationMiddleware') + 1
    MIDDLEWARE.insert(_insert_at, 'gvsigol_plugin_oidc_mozilla.middleware.GvsigolSessionRefresh')

# Internationalization
LANGUAGE_CODE = 'es'
#TIME_ZONE = 'UTC'
TIME_ZONE = 'Europe/Madrid'
USE_I18N = True
USE_L10N = True
USE_TZ = True


EXTRA_LANG_INFO = {
    'ca-es-valencia': {
        'bidi': False,
        'code': 'ca-es-valencia',
        'name': 'Valencian',
        'name_local': 'Valencià'
    },
}

# Add custom languages not provided by Django
LANG_INFO = dict(list(django.conf.locale.LANG_INFO.items()) + list(EXTRA_LANG_INFO.items()))
django.conf.locale.LANG_INFO = LANG_INFO

lang_list = [ (lang_code, _all_gvsigol_supported_languages.get(lang_code)) for lang_code in env('LANGUAGES') ]
LANGUAGES = lang_list

LOCALE_PATHS =  [
    os.path.join(BASE_DIR, 'gvsigol/locale'),
    os.path.join(BASE_DIR, 'gvsigol_core/locale'),
    os.path.join(BASE_DIR, 'gvsigol_auth/locale'),
    os.path.join(BASE_DIR, 'gvsigol_services/locale'),
    os.path.join(BASE_DIR, 'gvsigol_statistics/locale'),
    os.path.join(BASE_DIR, 'gvsigol_symbology/locale'),
    os.path.join(BASE_DIR, 'gvsigol_filemanager/locale')
]
for app in INSTALLED_APPS:
    if app.startswith('gvsigol_app_') or app.startswith('gvsigol_plugin_'):
        for p in sorted(set(sys.path)): # may be located out of BASEDIR if PYTHONPATH is used to add apps
            if os.path.isdir(os.path.join(p, app)):
                LOCALE_PATHS.insert(0, os.path.join(p, app, 'locale'))

# Email settings
EMAIL_BACKEND_ACTIVE = env('EMAIL_BACKEND_ACTIVE')
EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_USE_TLS = env('EMAIL_USE_TLS')
EMAIL_HOST = env('EMAIL_HOST')
EMAIL_HOST_USER = env('EMAIL_HOST_USER')
EMAIL_HOST_PASSWORD = env('EMAIL_HOST_PASSWORD')
EMAIL_PORT = int(env('EMAIL_PORT'))
EMAIL_TIMEOUT = int(env('EMAIL_TIMEOUT'))
DEFAULT_FROM_EMAIL = env('DEFAULT_FROM_EMAIL')
SITE_ID=1

# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/1.9/howto/static-files/
#BASE_URL = 'https://localhost'
#MEDIA_ROOT = '/usr/local/var/www/media/'
#MEDIA_URL = 'https://localhost/media/'
BASE_URL = env('BASE_URL') 
EXTERNAL_LAYERS_BLOCK_PRIVATE_NETWORKS = env('EXTERNAL_LAYERS_BLOCK_PRIVATE_NETWORKS')
MEDIA_ROOT = env('MEDIA_ROOT')
MEDIA_URL = env('MEDIA_URL')
STATIC_ROOT = env('STATIC_ROOT')
STATIC_URL = env('STATIC_URL')
DOCS_URL = env('DOCS_URL')
DOCS_PATH = env('DOCS_PATH')

#STATICFILES_DIRS = (
#    os.path.join(BASE_DIR, 'gvsigol_core/static'),
#    os.path.join(BASE_DIR, 'gvsigol_auth/static'),
#    os.path.join(BASE_DIR, 'gvsigol_services/static'),
#    os.path.join(BASE_DIR, 'gvsigol_symbology/static'),
#    os.path.join(BASE_DIR, 'gvsigol_filemanager/static'),
#    os.path.join(BASE_DIR, 'gvsigol_statistics/static'),
#    os.path.join(BASE_DIR, 'gvsigol_app_librapicassa/static'),
#    os.path.join(BASE_DIR, 'gvsigol_plugin_picassa/static'),
#)
STATICFILES_FINDERS = (
    'django.contrib.staticfiles.finders.FileSystemFinder',
    'django.contrib.staticfiles.finders.AppDirectoriesFinder',
    #'compressor.finders.CompressorFinder',
)

GVSIGOL_USERS_CARTODB = {
    'dbhost': env('DB_HOST'),
    'dbport': env('DB_PORT'),
    'dbname': env('DB_NAME'),
    'dbuser': env('DB_USER'), 
    'dbpassword': env('DB_PASS'),
    'jndiname': env('DB_JNDI_NAME')
}
GEOSERVER_USE_KEEPALIVE = env('GEOSERVER_USE_KEEPALIVE')
GEOSERVER_ENSURE_SYMBOL_URLCHECK = env('GEOSERVER_ENSURE_SYMBOL_URLCHECK')

MOSAIC_DB = {
    'host': env('DB_HOST'),
    'port': env('DB_PORT'),
    'database': env('DB_NAME'),
    'schema': 'imagemosaic',
    'user': env('DB_USER'), 
    'passwd': env('DB_PASS')
}

GDALTOOLS_BASEPATH = env('GDALTOOLS_BASEPATH')
GDALTOOLS_CMD_PREFIX = env('GDALTOOLS_CMD_PREFIX')
if env('GDAL_LIBRARY_PATH_DJANGO4') and django.VERSION[0] == 4:
    GDAL_LIBRARY_PATH = env('GDAL_LIBRARY_PATH_DJANGO4')
elif env('GDAL_LIBRARY_PATH'):
    GDAL_LIBRARY_PATH = env('GDAL_LIBRARY_PATH')
    #GEOS_LIBRARY_PATH = 'C:\\Python27\\Lib\\site-packages\\osgeo\\geos_c.dll'
    #GDAL_LIBRARY_PATH = '/usr/local/lib/libgdal.so'

TILE_SIZE = 256
MAX_ZOOM_LEVEL = 20 

# Must be a valid iconv encoding name. Use iconv --list on Linux to see valid names 
SUPPORTED_ENCODINGS = [ "LATIN1", "UTF-8", "ISO-8859-15", "WINDOWS-1252"]
USE_DEFAULT_SUPPORTED_CRS = True

SUPPORTED_CRS = {}
path_crs_definitions_json = os.path.join(os.path.dirname(__file__), 'crs_definitions.json')
with open(path_crs_definitions_json, 'r', encoding='utf-8') as file:
    crs_definitions_json = json.load(file)
if '3857' not in env('SUPPORTED_CRS'):
    SUPPORTED_CRS['3857'] = crs_definitions_json['3857']
if '4326' not in env('SUPPORTED_CRS'):
    SUPPORTED_CRS['4326'] = crs_definitions_json['4326']
for i in env('SUPPORTED_CRS'):
    SUPPORTED_CRS[i] = crs_definitions_json[i]

SUPPORTED_FORMATS = env('SUPPORTED_FORMATS')
SUPPORTED_FORMATS_LABELS = {
    'image/png': 'image/png',
    'image/jpeg': 'image/jpeg',
    'vector-tiles': 'vector tiles (MVT)',
}
SUPPORTED_FORMATS_CHOICES = tuple(
    (f, SUPPORTED_FORMATS_LABELS.get(f, f)) for f in SUPPORTED_FORMATS
)

GVSIGOL_TOOLS = {
    'get_feature_info_control': {
        'private_fields_prefix': '_'
    },
    'attribute_table': {
        'private_fields_prefix': '_',
        'show_search': True
    }
}

GVSIGOL_ENABLE_ENUMERATIONS = True

GVSIGOL_BASE_LAYERS = {
    'bing': {
        'active': False,
        'key': env('BING_KEY')
    }
}


GVSIGOL_SKIN = env('GVSIGOL_SKIN')

GVSIGOL_PATH = 'gvsigonline'
# Nombre de la plataforma en títulos, cabecera, login y documentación. Cada despliegue puede
# cambiarlo (p. ej. GVSIGOL_NAME=LIBRA y GVSIGOL_SURNAME vacío); sin variables, el de siempre.
GVSIGOL_NAME = env.str('GVSIGOL_NAME', default='gvsig')
GVSIGOL_SURNAME = env.str('GVSIGOL_SURNAME', default='OL')
GVSIGOL_NAME_SHORT = env.str('GVSIGOL_NAME_SHORT', default='g')
GVSIGOL_SURNAME_SHORT = env.str('GVSIGOL_SURNAME_SHORT', default='OL')
GVSIGOL_CUSTOMER_NAME = env('GVSIGOL_CUSTOMER_NAME')

FILE_DEFAULT_PERMISSIONS = env('FILE_DEFAULT_PERMISSIONS')
FOLDER_DEFAULT_PERMISSIONS = env('FOLDER_DEFAULT_PERMISSIONS')

FILEMANAGER_DIRECTORY = os.path.join(MEDIA_ROOT, 'data')
FILEMANAGER_MEDIA_ROOT = os.path.join(MEDIA_ROOT, FILEMANAGER_DIRECTORY)
FILEMANAGER_MEDIA_URL = os.path.join(MEDIA_URL, FILEMANAGER_DIRECTORY)
# Interfaz nueva del gestor de ficheros. Con False se ve la clásica. Solo se elige aquí: no se puede
# cambiar en tiempo de ejecución.
FILEMANAGER_NEW_UI = env('FILEMANAGER_NEW_UI')
DOCS_ROOT = env('DOCS_ROOT')
DOCS_BUNDLE_URL = env('DOCS_BUNDLE_URL')
DOCS_PUBLIC_URL = env('DOCS_PUBLIC_URL').strip().rstrip('/')
DOCS_FEEDBACK_EMAIL = env('DOCS_FEEDBACK_EMAIL').strip()
WHATS_NEW_ENABLED = env('WHATS_NEW_ENABLED').strip().lower()
WHATS_NEW_HIDDEN = [i.strip() for i in env('WHATS_NEW_HIDDEN') if i.strip()]
# Lo mismo para el selector que abren otras pantallas (?popup=1); se activa por separado.
FILEMANAGER_NEW_POPUP = env('FILEMANAGER_NEW_POPUP')
# Tamaño máximo de cada fichero subido (la subida por trozos de la nueva y la subida clásica).
FILEMANAGER_UPLOAD_MAX_SIZE = env('FILEMANAGER_UPLOAD_MAX_SIZE')
FILEMANAGER_STORAGE = FileSystemStorage(
    location=FILEMANAGER_MEDIA_ROOT,
    base_url=FILEMANAGER_MEDIA_URL,
    file_permissions_mode=FILE_DEFAULT_PERMISSIONS,
    directory_permissions_mode=FOLDER_DEFAULT_PERMISSIONS,
)

CONTROL_FIELDS = [{
                'name': 'modified_by',
                'type': 'character_varying'
                },{
                'name': 'last_modification',
                'type': 'date'
                }]
VERSION_FIELD = 'feat_version_gvol'
DATE_FIELD = 'feat_date_gvol'
if 'gvsigol_plugin_restapi' in INSTALLED_APPS or 'gvsigol_plugin_featureapi' in INSTALLED_APPS:
    CONTROL_FIELDS.extend([{
        'name': DATE_FIELD,
        'type': 'timestamp_with_time_zone',
        'visible': False,
        'infovisible': False,
        'visibleactive': False,
        'infovisibleactive': False,
        'nullable': False,
        'default':  'now()'
        },{
        'name': VERSION_FIELD,
        'type': 'integer',
        'visible': False,
        'infovisible': False,
        'visibleactive': False,
        'infovisibleactive': False,
        'nullable': False,
        'default':  '1'
        }])

EXTERNAL_LAYER_SUPPORTED_TYPES = ['WMS', 'WMTS', 'XYZ', 'Bing', 'OSM', 'MVT']

# Catálogo de mapas base libres del formulario de capa externa (gvsigol_services.basemap_catalog).
# Todo opcional: sin estas variables se ofrece el catálogo por defecto.
BASEMAP_CATALOG_ENABLED = env.bool('BASEMAP_CATALOG_ENABLED', default=True)
BASEMAP_CATALOG_DISABLED = env.list('BASEMAP_CATALOG_DISABLED', default=[])
BASEMAP_CATALOG_ENABLE = env.list('BASEMAP_CATALOG_ENABLE', default=[])
BASEMAP_CATALOG_EXTRA_FILE = env.str('BASEMAP_CATALOG_EXTRA_FILE', default='')

# Plugins que no aportan herramientas al visor (APIs, autenticación, procesos, apps de proyecto):
# no se ofrecen en la pestaña «Herramientas» del proyecto y se consideran siempre activos.
# GVSIGOL_HIDDEN_PROJECT_TOOLS (separada por comas) ajusta la lista en cada despliegue:
# «gvsigol_plugin_x» oculta uno más y «-gvsigol_plugin_x» vuelve a mostrar uno de la lista por defecto.
# Un plugin también puede ocultarse declarando project_tool = False en su AppConfig.
DEFAULT_HIDDEN_PROJECT_TOOLS = [
    'gvsigol_plugin_oidc_mozilla',
    'gvsigol_plugin_baseapi',
    'gvsigol_plugin_featureapi',
    'gvsigol_plugin_projectapi',
    'gvsigol_plugin_geoetl',
    'gvsigol_plugin_vinya',
    'gvsigol_plugin_ree',
    'gvsigol_plugin_viveros',
]
_hidden_project_tools_env = env.list('GVSIGOL_HIDDEN_PROJECT_TOOLS', default=[])
_shown_project_tools = {t[1:].strip() for t in _hidden_project_tools_env if t.strip().startswith('-')}
HIDDEN_PROJECT_TOOLS = [
    t for t in DEFAULT_HIDDEN_PROJECT_TOOLS + [
        t.strip() for t in _hidden_project_tools_env if t.strip() and not t.strip().startswith('-')
    ] if t not in _shown_project_tools
]

WMTS_MAX_VERSION = '1.0.0'
WMS_MAX_VERSION = '1.3.0'
BING_LAYERS = ['Road','Aerial','AerialWithLabels']

DRF_DEFAULT_AUTHENTICATION_CLASSES = env('DRF_DEFAULT_AUTHENTICATION_CLASSES')
if len(DRF_DEFAULT_AUTHENTICATION_CLASSES) == 0:
    # REST framework
    default_auth_classes_list = [
        'rest_framework_jwt.authentication.JSONWebTokenAuthentication',
        'rest_framework.authentication.BasicAuthentication'
    ]

    if GVSIGOL_AUTH_PROVIDER == 'gvsigol_plugin_oidc_mozilla' :
        default_auth_classes_list.insert(0,'mozilla_django_oidc.contrib.drf.OIDCAuthentication')
else:
    default_auth_classes_list = DRF_DEFAULT_AUTHENTICATION_CLASSES

DRF_PAGE_SIZE = env('DRF_PAGE_SIZE')
REST_FRAMEWORK = {
    'DEFAULT_PERMISSION_CLASSES': (
        'rest_framework.permissions.IsAuthenticated',
    ),
    'DEFAULT_AUTHENTICATION_CLASSES': tuple (default_auth_classes_list),
    # Límite de peticiones sin sesión por IP en toda la API (con sesión no se
    # aplica): gvsigol_core/public_api. Los endpoints que generan datos o
    # calculan declaran su propio límite, más estricto.
    'DEFAULT_THROTTLE_CLASSES': (
        'gvsigol_core.public_api.throttling.PublicApiThrottle',
    ),
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': DRF_PAGE_SIZE
}


SWAGGER_SETTINGS = {
    "api_key": '',
    "is_authenticated": False, 
    "is_superuser": False,  
    'SECURITY_DEFINITIONS': {
        'api_key': {
            'type': 'apiKey',
            'in': 'header',
            'name': 'Authorization'
        }
    },
    'USE_SESSION_AUTH': False
}

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'gvsigol.format': {
            'format' : '[%(asctime)s]%(levelname)s:%(name)s: %(message)s',
            'datefmt' : '%Y/%m/%d %H:%M:%S'
        }
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'gvsigol.format',
        },
    },
    'loggers': {
        'django': {
            'handlers': ['console'],
            'level': os.getenv('DJANGO_LOG_LEVEL', 'INFO'),
            'propagate': False
        },
        'gvsigol': {
            'handlers': ['console'],
            'level': env('LOG_LEVEL'),
            'propagate': False
        },
    },
}

TEMPORAL_ADVANCED_PARAMETERS = False

#TODO: set environment variables
LEGACY_GVSIGOL_SERVICES = {
    'ENGINE':'geoserver',
    'URL': 'https://localhost/geoserver',
    'USER': 'admin',
    'PASSWORD': 'geoserver'
}


CELERY_BROKER_URL = env('CELERY_BROKER_URL')
CELERY_RESULT_BACKEND = 'django-db'  # Usar la base de datos Django para almacenar resultados
CELERY_RESULT_EXPIRES = env('CELERY_RESULT_EXPIRES')  # Los resultados expiran en 3 días por defecto
CELERY_TASK_ACKS_LATE = True
CELERYBEAT_SCHEDULER = 'django_celery_beat.schedulers:DatabaseScheduler'
CELERY_TASK_ALWAYS_EAGER = env('CELERY_TASK_ALWAYS_EAGER')

# Caché compartida de GeoCopilot (plugin_geocopilot, utils/shared_cache).
# La cancelación de consultas, el dueño de cada una y los límites por usuario
# tienen que verse desde todos los procesos de uWSGI y desde los workers de
# Celery, y la caché por defecto es local a cada proceso. Con
# GEOCOPILOT_SHARED_CACHE=True se añade el alias 'geocopilot' sobre la tabla
# geocopilot_cache (la crea una migración del plugin). La caché por defecto
# sigue siendo la de siempre (LocMemCache): el núcleo guarda en ella
# respuestas HTTP completas y no deben ir a la base de datos.
# Caché compartida de los endpoints públicos (límites de peticiones por IP del
# cálculo temporal y de la conversión de sus resultados). Tabla public_api_cache,
# creada por la migración 0060 de gvsigol_core. Siempre activa: con varios
# procesos de uWSGI, una caché local a cada uno multiplicaría los límites.
CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
    },
    'public_api': {
        'BACKEND': 'django.core.cache.backends.db.DatabaseCache',
        'LOCATION': 'public_api_cache',
        'OPTIONS': {'MAX_ENTRIES': 20000},
    },
}
if env('GEOCOPILOT_SHARED_CACHE'):
    CACHES = {
        **CACHES,
        'geocopilot': {
            'BACKEND': 'django.core.cache.backends.db.DatabaseCache',
            'LOCATION': 'geocopilot_cache',
            # Por defecto son 300 entradas y, al superarlas, DatabaseCache
            # borra un tercio por orden de clave (no por antigüedad): podría
            # llevarse el dueño de una consulta en curso. Cada consulta deja
            # 2-3 entradas que caducan en 10 minutos como mucho.
            'OPTIONS': {'MAX_ENTRIES': 10000},
        },
    }

CACHE_OPTIONS = {
    'GRID_SUBSETS': [f'EPSG:{code}' for code in SUPPORTED_CRS],
    'FORMATS': list(SUPPORTED_FORMATS),
    'OPERATION_MODE': 'ONLY_MASTER'
}

PROXIES = {
    "http"  : None,
    "https" : None,
    "ftp"   : None
}

# use development backend if not using Apache/xsendfile
#SENDFILE_BACKEND = 'django_sendfile.backends.development'
#SENDFILE_BACKEND = 'django_sendfile.backends.xsendfile'
SENDFILE_BACKEND = env('SENDFILE_BACKEND')
SENDFILE_ROOT = '/'
SHARED_VIEW_EXPIRATION_TIME = 1

VERSION_FIELD = 'feat_version_gvol'
DATE_FIELD = 'feat_date_gvol'

PUSH_NOTIFICATIONS_SETTINGS = {
    "FCM_API_KEY": "[your api key]",
    "GCM_API_KEY": "[your api key]",
    "APNS_CERTIFICATE": "/path/to/your/certificate.pem",
    "APNS_TOPIC": "com.example.push_test",
    "WNS_PACKAGE_SECURITY_ID": "[your package security id, e.g: 'ms-app://e-3-4-6234...']",
    "WNS_SECRET_KEY": "[your app secret key, e.g.: 'KDiejnLKDUWodsjmewuSZkk']",
    "WP_PRIVATE_KEY": "/path/to/your/private.pem",
    "WP_CLAIMS": {'sub': "mailto: development@example.com"}
}

RELOAD_NODES_DELAY = 5 #EN SEGUNDOS

LAYERS_ROOT = 'layer_downloads'
#ALLOWED_HOST_NAMES = ['http://localhost']


ALLOWED_HOST_NAMES = [env('BASE_URL')]
for i in env('ALLOWED_HOST_NAMES'):
    print("INFO: Adding allowed host name: " + i)
    ALLOWED_HOST_NAMES.append(i)
print ("INFO: ALLOWED_HOST_NAMES = " + str(ALLOWED_HOST_NAMES))

JWT_AUTH = {
    #'JWT_EXPIRATION_DELTA': datetime.timedelta(seconds=5),
    'JWT_EXPIRATION_DELTA': datetime.timedelta(days=2),
    'JWT_ALLOW_REFRESH': True,
    'JWT_REFRESH_EXPIRATION_DELTA': datetime.timedelta(days=7),
    'JWT_AUTH_HEADER_PREFIX': 'JWT',  # drf-jwt fork defaults to 'Bearer'; keep 'JWT' for client compatibility
}

CHECK_TILELOAD_ERROR = False

GRAPH_MODELS = {
    'all_applications': False,
    'group_models': True,
    'app_labels': ['gvsigol_app_tocantins','gvsigol_plugin_print','gvsigol_plugin_edition','gvsigol_plugin_catalog','gvsigol_plugin_importvector','gvsigol_plugin_importfromservice','gvsigol_plugin_draw','gvsigol_plugin_geocoding','gvsigol_plugin_charts','gvsigol_plugin_panels']
    }

GEOETL_DB = {
    'host': env('DB_HOST'),
    'port': env('DB_PORT'),
    'database': env('DB_NAME'),
    'user': env('DB_USER'),
    'password': env('DB_PASS'),
    'schema': 'ds_plugin_geoetl'
}

PRJ_LABELS = ['mobile', 'field_work', 'generic', 'main', 'citizen_app', 'public', 'viewer', 'management', 'government' , 'admin', 'infrastructures', 'data_collection', 'info', 'pois']
DATA_UPLOAD_MAX_NUMBER_FIELDS = 4096
DATA_UPLOAD_MAX_MEMORY_SIZE = env('DATA_UPLOAD_MAX_MEMORY_SIZE')
FILE_UPLOAD_DIRECTORY_PERMISSIONS = env('FILE_UPLOAD_DIRECTORY_PERMISSIONS')

# Frontend SPA
USE_SPA_PROJECT_LINKS = env('USE_SPA_PROJECT_LINKS')
FRONTEND_BASE_URL = env('FRONTEND_BASE_URL')
FRONTEND_REDIRECT_URL = env('FRONTEND_REDIRECT_URL')
FRONTEND_LOGIN_URL = env('FRONTEND_LOGIN_URL')
FRONTEND_LOGOUT_URL = env('FRONTEND_LOGOUT_URL')

# prueba para el gtfseditor y el problema con POST
#APPEND_SLASH=True

# UI iframe mode 
IFRAME_MODE_UI=env('IFRAME_MODE_UI')

# Allow users to manage permissions 
MANAGE_PERMISSION_UI=env('MANAGE_PERMISSION_UI')

VIEWER_DEFAULT_CRS=env('VIEWER_DEFAULT_CRS')
FALLBACK_VIEWER_UI=env('FALLBACK_VIEWER_UI')
DEFAULT_VIEWER_UI=env('DEFAULT_VIEWER_UI')
VIEWER_UI_CHOICES=env('VIEWER_UI_CHOICES')


#CSP_DEFAULT_SRC = ("'self'", '*')
#CSP_DEFAULT_SRC = ("'self'", 'https://localhost/*','https://gvsigol-keycloak:8443/*','http://localhost:3000/*')
#CSP_SCRIPT_SRC = ("'unsafe-inline'", 'https://localhost/*','https://gvsigol-keycloak:8443/*','http://localhost:3000/*')
#CSP_FRAME_ANCESTORS = ("'self'", 'https://localhost/*','https://gvsigol-keycloak:8443/*','http://localhost:3000/*')

#CSP_DEFAULT_SRC = ("'none'", '*')
#CSP_SCRIPT_SRC = ("'none'", '*')
#CSP_FRAME_ANCESTORS = ("'none'", '*')

#CSP_DEFAULT_SRC = ("'self'", "'unsafe-inline'", 'https://localhost/*','https://gvsigol-keycloak:8443/*','http://localhost:3000/*')
#CSP_SCRIPT_SRC = ("'self'","'unsafe-inline'", 'https://localhost/*','https://gvsigol-keycloak:8443/*','http://localhost:3000/*')
#CSP_FRAME_ANCESTORS = ("'self'", 'https://localhost/','https://gvsigol-keycloak:8443/','http://localhost:3000/')
#CSP_FRAME_ANCESTORS = ('*')||||||| .r8141



# django-countries
COUNTRIES_ONLY = env("COUNTRIES_ONLY")
COUNTRIES_FIRST = env("COUNTRIES_FIRST")
COUNTRIES_FIRST_BREAK = env("COUNTRIES_FIRST_BREAK")

UI_HIDEN_PROJECTS_PREFIX = env("UI_HIDEN_PROJECTS_PREFIX")