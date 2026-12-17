# Lista de cierre de un cambio

Repasar antes de dar un trabajo por terminado (y antes de pedir commit). Solo aplica lo que toque:
si un punto no aplica, se salta; si aplica y no está hecho, se dice explícitamente en el resumen final.

Claude: al cerrar una tarea, recorre esta lista y termina con el bloque «Estado de entrega» (al final).

---

## 1. Control de versiones
- [ ] **Ficheros nuevos añadidos** en cada repo afectado: SVN `svn status` (los `?` son ficheros sin añadir),
      Git `git status`. Es el olvido más frecuente: el código funciona en local y falla en el despliegue.
- [ ] **Ficheros borrados o movidos** con `svn rm` / `svn mv` (no solo borrados del disco: salen como `!`).
- [ ] **Nada que no deba subirse**: `.env`, `docker-compose.override.yml`, `yarn.lock`, el `package.json`
      raíz de `gvsigol-frontend`, `__pycache__`, `dist`, `node_modules`, ficheros de pruebas o temporales.
- [ ] **Diff revisado**: solo el cambio pedido; sin cambios de formato masivos (p. ej. `trans.json` re-serializado,
      fin de línea, sangrías) ni restos de depuración (`print`, `console.log`, `debugger`).
- [ ] **Repos implicados identificados**. Un cambio típico toca varios: backend (SVN) + SPA (Git) + E2E (Git)
      + documentación (Git). Cada uno con su commit.

## 2. Backend Django
- [ ] **Migraciones** creadas si cambian modelos (`makemigrations <app>`), revisadas a mano y aplicadas en local.
      Numeración sin choques con las de otros compañeros (`svn update` antes de crearla).
- [ ] **Migraciones reversibles** o, si no lo son, avisado. Las de datos, idempotentes.
- [ ] **Plantillas base**: cambio en `base*.html` o en `static/js/lib` replicado en su `*_compress.html`;
      JS nuevo de `static/js/lib` añadido a `gvsigol/build/compress-js.cfg`.
- [ ] **Textos nuevos traducibles** (`{% trans %}`, `gettext`), con msgid en inglés y entradas añadidas a
      los `.po` de los idiomas del módulo; `.mo` compilados con `gvsigol/docs/claude/po_compile.py`
      (`--check` contra el `.mo` anterior: 0 entradas perdidas).
- [ ] **Dependencias nuevas** en `gvsigol/requirements-django4.txt` (es el que instala la imagen), con versión
      fija, compatibles con Python 3.9 y sin arrastrar `psycopg` v3 (`pip install --dry-run --report`).
- [ ] **Variables de entorno nuevas** con valor por defecto seguro en el `settings.py` del módulo y
      documentadas (README del plugin y, si son del core, `gvsigol/.env.template`).
- [ ] **Permisos**: vistas protegidas (`login_required`, staff/superuser o permisos del objeto); APIs sin
      datos de otros usuarios ni proyectos; nada de SQL concatenado con datos del usuario.
- [ ] **Tareas Celery**: nombre explícito y cola configurable; si se añade o cambia una tarea, anotar que hay
      que reiniciar los workers al desplegar.
- [ ] **Compatibilidad LIBRA** (si toca `app_libra`, `plugin_vinya` o plugins `libra*`): sintaxis Python 3.6
      (`ast.parse(src, feature_version=(3, 6))`) y sin APIs de Django > 2.2.

## 3. Frontend (SPA)
- [ ] `yarn lint` y `yarn test` de las apps tocadas (no compilar `common` con webpack si hay un `yarn start` activo).
- [ ] Traducciones añadidas en **todos** los idiomas de la app (`es`, `en`, `ca`, `ca-es-valencia`, `pt`),
      editando `trans.json` como texto; `git diff --stat` solo con las líneas añadidas.
- [ ] Dependencias en el `package.json` de la app y en los `root-config/<proyecto>/package.spa*.json` que la construyan.
- [ ] App nueva o renombrada: registrada en los importmap (`src/` y `public/`, cada entorno) y, si tiene ruta,
      en el layout (`src/` y `public/`) de cada root-config que deba cargarla.
- [ ] App de la SPA sin plugin de backend añadida a un cliente: su nombre en `spa_apps` del `docs.yml` de la
      app de proyecto de ese cliente, para que se vea su manual (`app: spa_<nombre>` en `manuales.yml`).
- [ ] Contrato con el backend: si cambia una API, la SPA y el backend se suben juntos o el cambio es compatible
      hacia atrás (despliegues con versiones distintas, p. ej. el `common` externo de LIBRA).

## 4. Interfaz
- [ ] Cumple `GUIA_ESTILO.md`: colores del tema, patrón `gol-pg`/`pl-panel` o componentes de common, tipo frase.
- [ ] `aria-label` en botones de solo icono y foco visible.
- [ ] Probado en el navegador **por la persona que hace el cambio** (Claude no lo da por probado): flujo
      principal, un error y, si aplica, el skin de otro proyecto y el ancho móvil (768 px).

## 5. Pruebas
- [ ] **Tests del módulo afectado** (no la suite entera) y su resultado en el resumen. Receta en `WORKSPACE.md`
      (como `www-data`, salida filtrada).
- [ ] Tests nuevos para la lógica nueva (permisos, cálculos, conversión de datos), sobre todo en lo que no se
      ve en el navegador.
- [ ] **E2E**: si cambian clases, ids, textos o `data-testid` que usan los tests, actualizar `gvsigol-e2e`;
      si se añade una pantalla o flujo importante, añadir su prueba (de solo lectura o que limpie sus datos).
      `npm run typecheck` como mínimo.

## 6. Documentación
- [ ] **Manual** (`gvsig_doc`): si la tarea cambia lo que ve o hace el usuario en una pantalla de la SPA
      o de la administración, buscar si el manual la documenta (por nombre de pantalla o ruta en
      `gvSIG/docs/es/...`) y actualizar el texto. Si no hay manual para ella, decirlo explícitamente.
- [ ] **Traducciones**: actualizar también esa sección del manual en todos los demás idiomas en que
      exista (las carpetas de idioma de `gvSIG/docs/`; los publicados están en `gvSIG/mkdocs.yml`),
      para que ningún idioma quede desfasado. Los nombres de botones y ventanas deben coincidir con
      las traducciones de la SPA en ese idioma.
- [ ] **Figuras del manual**: si la página usa figuras SVG generadas (`img/*.svg` creadas por
      `scripts/figuras`), ajustar el dibujo en `scripts/figuras/paginas/<módulo>.py`, regenerar con
      `generar.py` y revisar las previas PNG (`--previa`); no editar los SVG a mano. Para figuras
      nuevas, preferir el generador a las capturas de pantalla. Generarlas también en los demás
      idiomas: textos visibles con `_()`, `export_textos.py`, `generar.py --pendientes --idioma <xx>`
      hasta 0, traducciones en `scripts/figuras/textos/<módulo>.py` y `generar.py --idioma todos`
      (ver «Idiomas» en `scripts/figuras/README.md`). El español debe salir idéntico.
- [ ] **README del plugin** si cambian variables de entorno, comandos o requisitos.
- [ ] Decisión de arquitectura relevante → anotarla (registro de decisiones, cuando exista).

## 7. Despliegue
Dejar escrito qué hay que hacer al desplegar (en el commit o en el resumen):
- [ ] `python manage.py migrate` (qué migraciones).
- [ ] `python manage.py collectstatic` si cambian estáticos.
- [ ] Reiniciar Celery / workers si cambian tareas; reiniciar el backend si cambian settings o dependencias.
- [ ] Reconstruir la imagen si cambia `requirements-django4.txt` o algo de `docker/`.
- [ ] Variables nuevas en el `.env` de cada entorno; plugin nuevo en `GVSIGOL_PLUGINS`.
- [ ] Compilar y publicar la SPA (`yarn build` + `yarn dist -r <proyecto> -e <entorno>`) si cambia el frontend.
- [ ] Orden entre repos si importa (p. ej. backend antes que SPA cuando la SPA usa una API nueva).

## 8. Commits
- [ ] Un commit por repo, mensaje en castellano: qué cambia y por qué, en una línea + detalle si hace falta.
- [ ] **Referencias cruzadas** entre repos del mismo cambio (`r12481` en SVN ↔ `a22c4cd` en Git), en ambos sentidos
      cuando sea posible (el segundo commit cita al primero).
- [ ] Número de incidencia si existe (`#14177`).
- [ ] Pasos de despliegue del punto 7, si los hay.

---

## Estado de entrega (plantilla para el resumen final)
```
Estado de entrega
- Repos tocados: gvsigol (SVN), gvsigol-frontend (Git) …
- Pendiente de VCS: svn add <ficheros> | nada
- Tests: <módulo> OK (N tests) | no ejecutados (motivo)
- E2E: actualizados/no afectados/no ejecutados
- Navegador: pendiente de probar por <persona> | probado
- Docs: gvsig_doc <página> | no aplica
- Al desplegar: migrate <app> 00NN, collectstatic, reiniciar Celery …
- Riesgos / compatibilidad: LIBRA, API, datos existentes …
```
