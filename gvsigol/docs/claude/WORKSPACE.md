# gvSIG Online (gvsigonline_v2) — guía de equipo para Claude Code

> Fichero compartido por SVN (`gvsigol/docs/claude/WORKSPACE.md`). Cada desarrollador lo importa
> desde el `CLAUDE.md` de la raíz de su workspace (la raíz no está bajo control de versiones):
>
> ```markdown
> @gvsigol/docs/claude/WORKSPACE.md
> <!-- notas personales debajo -->
> ```
> Aquí solo van reglas y conocimiento general del proyecto. Nada de estado de trabajos personales,
> rutas de una máquina concreta ni secretos.

Idioma de trabajo: español. Entorno: Windows + WSL (abrir siempre en Remote WSL).

## Repositorios y límites de VCS
La raíz del workspace agrupa repos **independientes** que forman UNA aplicación.
Cada repo tiene su propio VCS: **nunca** ejecutar comandos de un VCS en otro repo ni en la raíz.

| Repo | VCS | Rol |
|---|---|---|
| `gvsigol/` | SVN | Backend Django (core, auth, services, symbology, filemanager, audit, statistics) |
| `app_<proyecto>/` | SVN | App Django de cada proyecto (`gvsigol_app_<proyecto>`); `app_dev` incluye `resources/print-apps` |
| `app_libra/` | SVN (repo *restricted*) | App Django del proyecto LIBRA |
| `plugin_*/` | SVN | Plugins Django `gvsigol_plugin_*` (un repo por plugin; algunos en el repo *restricted*) |
| `gvsigol-frontend/` | Git (gitlab.scolab.eu, `master`) | SPA de microfrontends (yarn workspaces + webpack) |
| `docker/` | Git (gitlab.scolab.eu, `master`) | Compose, Dockerfiles, k8s, scripts de build |
| `gvsigol-e2e/` | Git (gitlab.scolab.eu, `master`) | Tests E2E Playwright (TS): SPA + templates Django, login Keycloak |
| `gvsig_doc/` | Git (gitlab.scolab.eu, `master`) | Documentación (MkDocs Material) en docs.gvsig-services.com; manuales en `gvSIG/manuales.yml` |

- SVN: `svn --non-interactive status/diff/log/info`. Git: `git status/diff/log`.
- No usar TortoiseSVN ni Git de Windows sobre estos paths.

## Arquitectura
```
Navegador ─► Apache (contenedor frontend, 80/443)
              ├─ /spa          → SPA (gvsigol-frontend/dist, o yarn start :9000 en dev)
              ├─ /gvsigonline  → backend Django :8000
              ├─ /static /media /docs → backend
              ├─ /geoserver    → GeoServer     ├─ /print → MapFish Print
              └─ /geonetwork   → GeoNetwork
Backend Django ─► PostGIS, GeoServer (REST/geoserver-restconfig), Keycloak (OIDC), Celery (AMQP)
```
- **Backend**: Django 4.2 + PostGIS (`gvsigol/`). Apps y plugins se activan con `GVSIGOL_PLUGINS`
  (lista separada por comas) → `INSTALLED_APPS`; `gvsigol/urls.py` incluye `<paquete>.urls`
  (y `urls_fileserver` si existe) de cada `gvsigol_app_*` / `gvsigol_plugin_*`. Los plugins pueden aportar `routers` de BD.
- **Auth**: Keycloak/OIDC vía `plugin_oidc_mozilla` (`GVSIGOL_AUTH_BACKEND`); variante LDAP en `docker-compose-ldap.yml`.
- **Frontend**: microfrontends en `gvsigol-frontend/apps/*` (viewer, common, dashboard, …).
  `root-config/<proyecto>` define qué apps carga cada despliegue. Entrada local: `https://localhost/spa`.
- **Config por proyecto**: `app_<proyecto>` (backend) + `root-config/<proyecto>` (frontend) + `PROJECT` en los scripts de `docker/`.

## Dependencias entre repos
- `docker/` monta `gvsigol-frontend/dist`, `app_<proyecto>/resources/print-apps` y la raíz del workspace en
  `/opt/gvsigonline` del backend (el código se edita en local y se ve en el contenedor).
- `docker/gvsigol-back/build.sh` empaqueta fuentes de `/data/workspaces/$PROJECTDIR` (copia todas las carpetas `plugin_*`).
- `gvsigol` ↔ plugins/apps: acoplamiento por configuración (`GVSIGOL_PLUGINS`), no por import directo.
- **Añadir un plugin** = checkout SVN + añadirlo a `GVSIGOL_PLUGINS` en `docker/docker-compose.override.yml`
  + reiniciar backend. **Crear un plugin nuevo: seguir `gvsigol/docs/claude/GUIA_PLUGINS.md`.**

## Docker Compose (`docker/`)
Servicios: `postgres` (gvsigol-postgis), `geoserver`, `frontend`, `backend`, `keycloak`, `print`, `pg-fdw`.
Con `--profile`: `acl`, `elasticsearch`, `geonetwork` (+ `*-init`). Red `gvsigol-network` 172.16.0.0/24 (IPs fijas).
Puertos: 80/443 front, 8000 back, 6000 debugpy, 5432 PG, 8080/8443 Keycloak, 9080/9443 GeoServer, 10080 print.
`docker-compose.override.yml` es local de cada desarrollador. Hosts locales en `/etc/hosts` (`gvsigol-front`, `gvsigol-back`, …).
Depuración: `.vscode/launch.json` adjunta debugpy en el puerto 6000 (`/opt/gvsigonline` ↔ raíz del workspace).

## Comandos habituales (verificar antes de ejecutar)
```bash
# Frontend (Node 20 vía nvm, yarn)
cd gvsigol-frontend && cp root-config/<proyecto>/package.spa.dockerkeycloak.json package.json
yarn install && yarn build && yarn dist -r <proyecto> -e dockerkeycloak
yarn start                      # dev con hot reload (SPA en :9000)
cd apps/<app> && yarn test | yarn lint      # jest / eslint por workspace
# Imágenes
cd docker/<gvsigol-back|gvsigol-front|gvsigol-postgis|gvsigol-geoserver|gvsigol-print> && PROJECT=<proyecto> ./build.sh
# Arranque
cd docker && docker compose up [servicio...]   # o --profile acl|geonetwork
# E2E (requiere el compose levantado y .env con un usuario de Keycloak)
cd gvsigol-e2e && npm install && npx playwright install --with-deps chromium
npm test | npm run test:ui | npm run typecheck | npx playwright test --list
```

## SEGURIDAD: el backend vuelca secretos por la salida
Lo más importante de esta guía. Ya ha habido varias fugas de secretos de Keycloak/OIDC a la conversación.
- Con `DEBUG=True`, `gvsigol/settings.py` imprime **todo el entorno** (formato `CLAVE: valor`) en cada arranque:
  `manage.py` (también `dbshell`, mezclado con el resultado SQL), tests y cualquier script con `django.setup()`.
- `/opt/supervisord/pythonpath.sh` también imprime variables con secretos: redirigirlo siempre a `/dev/null`.
- **Prohibido** `env`, `export` sin argumentos, `declare -x`, `printenv` o volcar `/proc/<pid>/environ` entero.
  Un `export $(...)` que se quede vacío imprime todo el entorno.
- Scripts propios: que impriman sus líneas con un prefijo (`@@`) y filtrar **en positivo** (`| grep '^@@'`).
  Nunca filtros negativos ni `head` sobre la salida de `django.setup()`. Para SQL, script con
  `connection.cursor()` que escriba el resultado a un fichero y leer solo ese fichero.
- No leer ni copiar `.env`, `docker-compose.override.yml` ni secretos del compose.

## Backend en local (contenedor `gvsigol-back`)
`docker exec gvsigol-back python manage.py ...` a pelo falla (`No module named gvsigol_app_...`):
`PYTHONPATH` y `GVSIGOL_PLUGINS` solo existen en los procesos de supervisord.

**Todo script, test o `manage.py` se lanza como `www-data`**, aunque no parezca que escriba ficheros:
lanzado como root deja carpetas de root (`.gvsigol_uploads`, `restricted/...`) y luego las subidas o
exportaciones fallan con `PermissionError` (arreglo: `chown -R www-data:www-data <carpeta>`).

Receta (código del host montado en `/opt/gvsigonline`):
```bash
docker exec gvsigol-back bash -c '(
  source /opt/supervisord/pythonpath.sh >/dev/null 2>&1
  cd /opt/gvsigonline/gvsigol
  P=$(pgrep -f "manage.py runserver" | head -1)
  GP=$(tr "\0" "\n" < /proc/$P/environ | grep ^GVSIGOL_PLUGINS= | cut -d= -f2-)
  runuser -u www-data -- env DEBUG=False GVSIGOL_PLUGINS="$GP" PYTHONPATH="$PYTHONPATH" \
    DJANGO_SETTINGS_MODULE=gvsigol.settings python manage.py test gvsigol_plugin_<x>.tests --noinput
) 2>&1 | grep -v -E "SECRET|PASSWORD|TOKEN|KEY|^INFO"'
```
- `DEBUG=False` evita el volcado de `settings.py`; el `grep -v` es solo una segunda barrera.
- El PID de runserver cambia entre reinicios: usar siempre `pgrep`, no fijar `/proc/<n>`.
- Scripts ad hoc: `django.setup()` e importar `views` antes que `tasks` (import circular en algunos módulos).
  Si `docker exec -i ... python - < script.py` termina sin salida, copiarlo con `docker cp`,
  lanzarlo con `docker exec -d` escribiendo un fichero de fin y leer el resultado después.
- Tests Django existentes: `gvsigol_core/tests`, `gvsigol_services/tests` y `tests.py`/`tests/` de algunos plugins.
  Lanzar solo los módulos afectados, no suites enteras con bucles de espera.

**Autoreload de runserver**: puede perder un cambio que llega justo tras una recarga (montaje WSL).
En ficheros que sirve el backend en marcha, poner primero imports y definiciones y después los usos,
o hacerlo en una sola edición. Comprobar con `ps -o lstart` que el worker arrancó después del último
cambio; si no, `touch` del fichero.

**Apache en FATAL tras reiniciar el contenedor** (503 en `/media` con `/gvsigonline` en 200): el
`apache2.pid` conserva un PID que ahora ocupa otro proceso.
```bash
docker exec gvsigol-back bash -c 'pgrep apache2 || rm -f /var/run/apache2/apache2.pid; supervisorctl start apache'
```

**Traducciones (gettext)**: ni los contenedores ni WSL tienen `msgfmt`/`xgettext`/polib, así que
`makemessages`/`compilemessages` no funcionan. Añadir las entradas a mano al `.po` y compilar con
`python3 gvsigol/docs/claude/po_compile.py <fichero.po>` (`--check x.po x.mo` compara con el `.mo`
existente: no debe perder ni cambiar entradas). Ojo: la cabecera fuzzy se conserva (lleva el charset).
Usar `msgctxt` cuando un texto corto choque con una traducción del core.

## Compatibilidad del stack
- **Python 3.9 + Django 4.2**. Dependencias: `gvsigol/requirements-django4.txt` es el que instala la imagen
  (`GVSIGOL_REQUIREMENTS=django4` en `docker/gvsigol-back/Dockerfile`), no el `requirements.txt` de cada plugin.
  No usar intérpretes ni versiones nuevas; antes de añadir una dependencia, simular con `pip install --dry-run --report`.
- **psycopg2, nunca psycopg 3**: si `psycopg` (v3) es importable, Django 4.2 lo usa para todo el ORM.
  Comprobar `django.db.backends.postgresql.base.is_psycopg3` (debe ser `False`). Avisar si una dependencia lo arrastra.
- **LIBRA en PRO (GVA) usa Python 3.6 + Django 2.2** (DESA y PRE ya en Python 3.9). En `app_libra`,
  `plugin_vinya` y plugins `libra*`:
  - nada de sintaxis > 3.6 (comprobar con `ast.parse(src, feature_version=(3, 6))`);
  - nada de APIs de Django > 2.2: `id_field` del serializador GeoJSON, `models.JSONField`, `.alias()`, `.contains()`…
    (`bulk_update` sí existe). En local funciona todo, así que las pruebas locales no lo detectan.
  - Un 400 «Feature malformed» desde sistemas externos (Spring RestTemplate) suele ser `Transfer-Encoding: chunked`
    sin `Content-Length`; en local no se reproduce porque el Apache de Docker reagrupa.

## Frontend (`gvsigol-frontend`)
- **No se suben `yarn.lock` ni el `package.json` de la raíz** (es una copia local de
  `root-config/<proyecto>/package.spa.*.json`). Dependencias nuevas: en el `package.json` de la app y en
  los `package.spa*.json` del root-config que deba construirlas.
- **`trans.json`**: editar como texto, insertando junto a una clave vecina, y validar con `json.loads`.
  No cargar y re-serializar (formato irregular → diffs de miles de líneas). Revisar `git diff --stat`.
- **«No veo la app X en el visor»**: mirar primero qué root-config sirve `:9000`
  (`ss -ltnp | grep :9000` → `readlink /proc/<pid>/cwd`) y si su importmap/layout registra `@scolab/X`.
  Un «404» en `/spa/<ruta>` lo pinta la ruta `default` del layout: falta la `<route>`. En dev el layout
  se lee de `public/` (spalayout*.tpl): hay que tocar `public/` y `src/`.
- No compilar `common` con webpack mientras hay un `yarn start` activo (puede colgar WSL);
  para validar sintaxis basta `@babel/parser`.
- Convenciones: ES modules + React, Babel, eslint + prettier, jest; paquetes `@scolab/*`.

## Guía de estilo de la interfaz
**Antes de crear o retocar cualquier pantalla (administración Django o SPA), leer
`gvsigol/docs/claude/GUIA_ESTILO.md`.** Lo mínimo, aunque no se lea:
- Colores de interfaz del tema (`var(--gol-accent)` en Django, `var(--spa-accent)` y tema de `@scolab/common` en la SPA),
  nunca hex fijos. La marca del cliente solo en la administración: la SPA es neutra (acero) para todos.
- Formularios Django con `gol-pg`, listados con `pl-panel`; nada de `.box` de AdminLTE ni `btn btn-*` de Bootstrap en código nuevo.
- SPA: componentes de `@scolab/common` (`Window`…) y antd 4 (`Button`, `open=`); sin fuentes ni librerías de iconos nuevas.
- Textos en tipo frase y traducibles; `aria-label` en botones de solo icono; `data-testid="<app>-<elemento>"`.

## Plantillas y estilo de la administración (Django)
- Las `*_compress.html` (`gvsigol_core/templates/base_compress.html`, `viewer_compress.html`,
  `gvsigol_symbology/templates/base_symbology_compress.html`) y `js/dist/gvsigol-compress.js` **son lo que
  se despliega en producción** (proceso fuera del workspace). No son código muerto: todo cambio en una
  plantilla base o en un JS de `static/js/lib` se replica en su pareja `_compress`, y los JS nuevos se
  añaden a `gvsigol/build/compress-js.cfg`.
- Los acentos de la administración siguen el skin activo: `var(--gol-accent)` / `var(--gol-accent-dk)`
  (definidas en `gvsigol_core/static/css/gol-themes.css`), no azules fijos. En OpenLayers:
  `getComputedStyle(document.body).getPropertyValue('--gol-accent')`. Colores de datos y PDF, fijos.
- Comentarios y textos de UI en español, con i18n Django en `locale/`.

## Funciones del core útiles (publicar sin `request`)
- `gvsigol_services/layer_publish.py` → `publish_postgis_resource(user, datastore, layer_group, name, title,
  has_geometry, properties, read_roles, write_roles, manage_roles, is_public)`: comprueba permisos sobre
  datastore y grupo, publica, crea la fila `Layer`, permisos, estilo por defecto y miniatura.
  Errores `ValueError`/`PermissionError`.
- `gvsigol_services/utils.py` → `set_layer_permissions(layer, is_public, read, write, manage)` sincroniza el
  ACL de GeoServer (modifica las listas que recibe y se traga los errores).
- Capa vacía: `gs.normalizeTableFields` + `gs.createTableFromFields(...)` y luego publicar.
  **Bug conocido**: `create_table` compara con `'smallinit'` y descarta los campos `smallint`.

## Convenciones
- Paquetes Django: `gvsigol_plugin_<nombre>` / `gvsigol_app_<proyecto>`; el paquete cuelga de la raíz del repo.
- Configuración por variables de entorno (django-environ); plantilla en `gvsigol/.env.template`.

## Documentos de equipo (`gvsigol/docs/claude/`)
| Documento | Cuándo leerlo |
|---|---|
| `GUIA_ESTILO.md` | Antes de crear o retocar cualquier pantalla (administración o SPA) |
| `GUIA_PLUGINS.md` | Al crear un plugin o una app de la SPA, o al tocar cómo se integra uno |
| `CHECKLIST_ENTREGA.md` | **Al cerrar cualquier tarea**: recorrerla y terminar con el bloque «Estado de entrega» |

## Reglas para el agente
- **VCS**: nada de commit, update, revert, checkout, push ni `svn add` sin petición explícita.
- **Docker**: up/down/build/prune y reinicios de contenedores solo bajo petición.
- No modificar `node_modules`, `dist`, `build`, `__pycache__`, `.svn`, `.git` ni `.env`.
- **Impacto entre repos**: un cambio en un repo no debe asumir cambios en otro sin decirlo. Avisar siempre:
  API backend ↔ SPA, nuevo plugin ↔ `docker-compose.override.yml`/`GVSIGOL_PLUGINS`, `data-testid` en SPA o
  template ↔ `gvsigol-e2e` (y su `*_compress.html`).
- **E2E**: de solo lectura, salvo que creen y limpien sus propios datos; credenciales solo en `.env`.
- **Sin llamadas de pago a LLM** (benchmarks, pruebas de modelos con claves reales) sin preguntar antes.
- No instalar paquetes del sistema ni navegadores para capturas o herramientas auxiliares sin preguntar.
- Trabajos grandes: proponer un plan por fases con las decisiones explícitas, y esperar confirmación
  antes de implementar. Explicar los cambios en código que ya está en producción antes de hacerlos.

## Pendiente de confirmar
- Contrato API SPA ↔ backend (prefijos REST, autenticación de la SPA).
- Cobertura de tests de la SPA.
- Rol de `pg-fdw`, `indra-cc` y `k8s/` en el despliegue real.
- Versión/tag de release y política de ramas en SVN (`trunk` vs `tags/gvsigol_vX`).
- Versión de Django de LIBRA en DESA/PRE.
