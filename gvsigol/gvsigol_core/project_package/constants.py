# 1.1.0: solo añade contenido (un servidor con lector 1.0 lo importa sin lo nuevo).
# Subir a 2.0 solo si cambia la estructura y un lector 1.x pudiera leerla mal.
PACKAGE_FORMAT_VERSION = '1.1.0'
PACKAGE_FORMAT_VERSION_MIN = (1, 0, 0)
PACKAGE_FORMAT_VERSION_MAX = (2, 0, 0)

MANIFEST_PATH = 'META-INF/manifest.json'
PROJECT_JSON = 'project/project.json'
REPORTS_EXPORT_LOG = 'reports/export_log.jsonl'

# Contenido que escribe este exportador (manifest['features']). Los paquetes 1.0
# no llevan la lista: se consideran sin ninguno de estos.
PACKAGE_FEATURES = (
    'no_db_passwords',       # sin contraseñas de BD ni credenciales en URL
    'preserved_fids',        # FID, tipos, valores por defecto e índices de las tablas
    'library_zip',           # bibliotecas de símbolos completas
    'style_scales',          # escalas y orden de los estilos
    'datastore_role_flags',  # roles de almacén con permisos de usar y gestionar
    'layer_extras',          # topología, recorte de descargas, campos calculados, disparadores
    'project_extras',        # filtros compartidos, atribuciones, vistas compartidas remapeadas
    'plugin_data',           # datos de plugins (hooks.py)
)
