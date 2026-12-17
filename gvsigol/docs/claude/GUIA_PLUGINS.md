# Anatomía de un plugin de gvSIG Online

Cómo se crea y se integra un plugin Django (`gvsigol_plugin_<nombre>`) y, si la tiene, su app en la SPA.
Las apps de proyecto (`gvsigol_app_<proyecto>`) siguen las mismas reglas salvo donde se indica.

**Modelos a imitar**
- `plugin_weather`: plugin pequeño y limpio (API pública + `settings.py` + comando de carga + README).
- `plugin_chatreports`: plugin completo (administración `gol-pg`, API para la SPA, Celery, permisos,
  tests extensos, app `@scolab/chatreports`). Ojo: sus textos de interfaz tienen msgids en castellano;
  en plugins nuevos, msgid en inglés (ver `GUIA_ESTILO.md` §5).

---

## 1. Repositorio y estructura
Cada plugin es **un repo SVN propio** (`plugin_<nombre>/`), con el paquete colgando de la raíz:

```
plugin_<nombre>/
├── README.md                       ← qué hace, puesta en marcha, variables, comandos
├── requirements.txt                ← solo informativo (ver §6)
└── gvsigol_plugin_<nombre>/
    ├── __init__.py
    ├── apps.py                     ← AppConfig (name, label, verbose_name)
    ├── settings.py                 ← variables de entorno del plugin (django-environ)
    ├── urls.py                     ← obligatorio (el core lo incluye siempre)
    ├── urls_fileserver.py          ← opcional, rutas bajo /fileserver/
    ├── models.py  migrations/
    ├── views.py | views_*.py       ← administración (plantillas)
    ├── api.py                      ← API JSON para la SPA
    ├── tasks.py                    ← tareas Celery (opcional)
    ├── routers.py                  ← router de BD (opcional, clase Router)
    ├── management/commands/        ← comandos manage.py (opcional)
    ├── templatetags/               ← opcional
    ├── templates/
    │   ├── dashboard_<nombre>_menu.html   ← entrada de menú de la administración
    │   ├── load_css_<nombre>.html         ← CSS que se carga en todas las páginas (opcional)
    │   ├── load_js_<nombre>.html          ← JS que se carga en todas las páginas (opcional)
    │   └── gvsigol_plugin_<nombre>/       ← resto de plantillas, con espacio de nombres
    ├── static/gvsigol_plugin_<nombre>/{css,js,img}/   ← estáticos con espacio de nombres
    ├── locale/<idioma>/LC_MESSAGES/django.{po,mo}
    └── tests/ (o tests.py)
```

- Nombres: repo `plugin_<nombre>`, paquete `gvsigol_plugin_<nombre>`, `label` igual al paquete.
- Plantillas y estáticos **siempre bajo su carpeta con el nombre del paquete** (evita choques entre plugins).
  Las únicas plantillas en la raíz de `templates/` son los ganchos que busca el core (`dashboard_*_menu`,
  `load_css_*`, `load_js_*`).

## 2. Cómo lo integra el core (sin imports directos)
Todo se activa por estar en `GVSIGOL_PLUGINS` (→ `INSTALLED_APPS`, `gvsigol/settings.py`):

| Gancho | Qué hace el core | Dónde |
|---|---|---|
| `urls.py` | Se incluye en la **raíz** de `/<GVSIGOL_PATH>/` (sin prefijo) | `gvsigol/urls.py` |
| `urls_fileserver.py` | Se incluye bajo `/<GVSIGOL_PATH>/fileserver/` con namespace del plugin | `gvsigol/urls.py` |
| `routers.py` | Su `Router` se añade a `DATABASE_ROUTERS` | `gvsigol/settings.py` |
| `locale/` | Se añade a `LOCALE_PATHS` | `gvsigol/settings.py` |
| `dashboard_<nombre>_menu.html` | Se incluye en el menú lateral de la administración | `gvsigol_core/templates/base.html` |
| `load_css_<nombre>.html` / `load_js_<nombre>.html` | Se incluyen en las bases (`include_if_exists`) | `base.html` y parejas `_compress` |
| `settings.py` | Sus variables llegan a las plantillas como `plugins_config.gvsigol_plugin_<nombre>.<VAR>` | `gvsigol_core/utils.py` `get_plugins_config` |
| `AppConfig.verbose_name` | Aparece como herramienta activable en cada proyecto | `gvsigol_core/utils.py` `get_plugin_tools` |
| `tasks.py` | Celery lo descubre solo (`autodiscover_tasks`) | `gvsigol/celery.py` |

Consecuencias:
- **Las rutas del plugin llevan su propio prefijo**: `path('<nombre>/admin/…')`, `path('api/v1/<nombre>/…')`.
  Sin prefijo chocaría con el core u otros plugins.
- **Nombres de URL con prefijo** (`name='<nombre>_home'`) y siempre `{% url %}` / `reverse()`;
  nada de `/gvsigonline/…` escrito a mano (el `GVSIGOL_PATH` puede cambiar).
- Los ganchos `load_css/js` se cargan **en todas las páginas**: meter ahí solo lo imprescindible; el CSS/JS
  de una pantalla concreta va en su plantilla (`{% block extra-scripts %}` o equivalente).
- `plugins_config` está en el contexto de plantillas: **no volcarlo entero a JS** y no poner secretos en
  variables que alguna plantilla imprima.
- Las herramientas por proyecto: el plugin decide si actúa en un proyecto con
  `core_utils.get_enabled_plugins(project)`. Si solo debe verse en proyectos que lo activen, comprobarlo.

## 3. Configuración (`settings.py`)
Patrón (ver `plugin_weather/gvsigol_plugin_weather/settings.py`):
```python
import environ

env_plugin_<nombre> = environ.Env(
    # Comentario: qué hace y unidades.
    <NOMBRE>_ALGO=(int, 40),
)
<NOMBRE>_ALGO = env_plugin_<nombre>('<NOMBRE>_ALGO')
```
- Variables con **prefijo del plugin** en mayúsculas y **valor por defecto seguro** (el plugin arranca sin `.env`).
- Uso en el código: `from . import settings as plugin_settings` (no `django.conf.settings` para lo propio).
- Secretos (tokens, claves): sin valor por defecto real, nunca en logs (ver el filtro de tokens de
  `plugin_chatreports/apps.py`) y preferiblemente cifrados si se guardan en BD.
- Documentar todas las variables en el README (tabla nombre · defecto · descripción).

## 4. Administración (si tiene)
- Vistas protegidas con `login_required` y los decoradores de `gvsigol_auth.utils` (`staff_required`,
  `superuser_required`) o comprobaciones de permisos del objeto (`services_utils.can_manage_layer`…).
- Plantillas que extienden la base y siguen `GUIA_ESTILO.md`: formularios `gol-pg`, listados `pl-panel`, migas.
- **Menú** (`dashboard_<nombre>_menu.html`), dos opciones:
  - Bajo el desplegable común **«Plugins»** (`#menu-manage-plugins`): crearlo si no existe y añadir el
    `<li id="submenu-<nombre>">` (patrón en `plugin_geocoding/.../dashboard_geocoding_menu.html`).
  - Dentro de una sección del core cuando encaja (p. ej. «Servicios»: `plugin_chatreports`).
  - Comprobar el permiso en la plantilla (`{% if user.is_superuser %}` / `is_staff`), URLs con `{% url %}` y
    textos con `{% filter escapejs %}{% trans … %}{% endfilter %}` dentro del JS. No volver a cargar jQuery.
- Iconos: Font Awesome 4.4.0 (solo los que existen en esa versión).

## 5. API para la SPA
- Prefijo `api/v1/<nombre>/`; DRF (`APIView`) o vistas JSON, siguiendo lo que ya use el plugin.
- Autenticación de sesión de gvSIG; comprobar permisos de proyecto y capa en cada vista (no fiarse de la SPA).
- Límites para APIs públicas (throttling, como `WEATHER_THROTTLE_RATE`).
- Si la SPA consulta a menudo (polling), excluir la ruta de la auditoría como hace `plugin_chatreports/apps.py`.
- Cambios incompatibles: nueva versión de ruta o compatibilidad hacia atrás (hay despliegues con SPA y
  backend de versiones distintas).

## 6. Dependencias
- **Lo que manda es `gvsigol/requirements-django4.txt`** (lo instala la imagen). El `requirements.txt` del plugin
  es informativo: toda dependencia nueva se añade **también** al del core, con versión fija.
- Python 3.9 y versiones compatibles con Django 4.2; nunca `psycopg` v3 (ver `WORKSPACE.md`).
- Plugins que vayan a LIBRA: Python 3.6 / Django 2.2 en PRO.

## 7. Modelos, migraciones y datos
- `default_auto_field` explícito en el `AppConfig` o `DEFAULT_AUTO_FIELD` coherente con el core
  (`django.db.models.AutoField`) para no generar migraciones espurias.
- Migraciones pequeñas y revisadas; datos iniciales con migración de datos o con un comando
  (`management/commands/load_*`). Si se cargan solos tras `migrate` (`post_migrate`), que un fallo
  avise y no detenga la migración (patrón `plugin_weather/autoload.py`).
- Tablas en el esquema de Django; si el plugin escribe en capas de usuario, usar las funciones del core
  (publicar, permisos: ver `WORKSPACE.md` «Funciones del core útiles»).

## 8. Tareas en segundo plano (Celery)
- `tasks.py` con `@celery_app.task(name='gvsigol_plugin_<nombre>.<tarea>', queue=plugin_settings.<NOMBRE>_QUEUE)`:
  nombre explícito y **cola configurable** (patrón `plugin_h3`, `plugin_viewer3d`).
- Tareas idempotentes (el core usa `task_acks_late`: una tarea puede repetirse tras un corte).
- Estado de los trabajos en un modelo propio si el usuario debe verlo (no depender solo del resultado de Celery,
  que caduca a los 3 días).
- Al desplegar cambios en tareas: reiniciar los workers.

## 9. Traducciones
- msgid en inglés, `{% trans "…" context "<nombre>" %}` si choca con el core.
- `locale/` con los idiomas del core que apliquen (mínimo `es`, `en`, `ca`, `ca_ES-valencia`, `pt`, `pt_BR`
  como `plugin_chatreports`); compilar con `gvsigol/docs/claude/po_compile.py` (no hay gettext).

## 10. Tests
- `tests/` (paquete con `test_*.py`) o `tests.py`; sin dependencias de red (simular el proveedor externo).
- Cubrir al menos: permisos de las vistas, lógica de negocio, API (formato y errores).
- Ejecutar con la receta de `WORKSPACE.md` (como `www-data`, salida filtrada): `manage.py test gvsigol_plugin_<nombre>.tests`.

## 11. App en la SPA (si la tiene)
- Workspace nuevo en `gvsigol-frontend/apps/<nombre>` con paquete `@scolab/<nombre>`; tomar como base
  una app reciente (`apps/chatreports`).
- Añadirla a los `workspaces` del `package.json` que se use y a `root-config/<proyecto>/package.spa*.json`
  de cada proyecto que la construya.
- Registrarla en los importmap de cada root-config (`src/importmap*.json` **y** `public/importmap*.json`,
  todos los entornos) y, si tiene ruta propia, en el layout (`src/` y `public/`).
- Componentes de `@scolab/common` y estilo según `GUIA_ESTILO.md`; traducciones en los cinco idiomas.
- En el `init` de i18next, siempre `lowerCaseLng: true` y
  `fallbackLng: { 'ca-es-valencia': ['ca', 'es'], 'pt-br': ['pt', 'es'], default: ['es'] }`.
  Sin `lowerCaseLng`, i18next busca `ca-ES-valencia`, no encuentra el paquete `ca-es-valencia` y muestra
  el catalán; sin `fallbackLng`, lo que falta en un idioma sale como clave y no en español.
  El valenciano se registra con la clave `ca-es-valencia`. Si una app lo tiene como `va`, registra el
  mismo paquete también como `ca-es-valencia` (i18next prueba `ca-es-valencia` > `ca-es` > `ca` antes
  que `fallbackLng`, así que poner `va` en la reserva lo dejaría detrás del catalán).
- Si el plugin solo debe verse en proyectos que lo activen, la SPA debe respetar `enabled_plugins`.
- App de la SPA **sin plugin de backend** (p. ej. `@scolab/download`): su manual central lleva
  `app: spa_<nombre>` en `gvSIG/manuales.yml` de `gvsig_doc`, y en cada cliente que la cargue hay que
  añadir `<nombre>` a `spa_apps` en el `docs.yml` de su app de proyecto
  (`app_<cliente>/gvsigol_app_<cliente>/docs/docs.yml`, p. ej. `spa_apps: [download]`). El backend no ve
  los root-config: sin esa línea, el manual no aparece en ese despliegue.

## 12. Alta en un despliegue
1. Checkout SVN del plugin junto a los demás (`/data/workspaces/<proyecto>/plugin_<nombre>`).
2. Añadir `gvsigol_plugin_<nombre>` a `GVSIGOL_PLUGINS` (local: `docker/docker-compose.override.yml`;
   otros entornos: su `.env` o configuración de despliegue).
3. `docker/gvsigol-back/build.sh` copia todas las carpetas `plugin_*` automáticamente: no hay que tocarlo.
4. Dependencias nuevas → reconstruir la imagen del backend.
5. Reiniciar el backend (aplica migraciones al arrancar en local) y, si hay tareas, los workers.
6. `collectstatic` en entornos que lo necesiten.
7. Activar el plugin en las herramientas de los proyectos que lo usen.
8. Manual en `gvsig_doc` (y su entrada en `gvSIG/manuales.yml`).

## 13. README del plugin (mínimo)
- Qué hace y dónde está el frontend (si lo hay).
- Puesta en marcha (pasos de §12 específicos del plugin).
- Configuración: tabla de variables.
- Comandos de `manage.py`.
- Dependencias externas (servicios, APIs, límites de uso, licencias de datos).
