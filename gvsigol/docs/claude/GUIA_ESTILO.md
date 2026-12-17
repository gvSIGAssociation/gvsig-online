# Guía de estilo de la interfaz de gvSIG Online

Aplica a la administración Django (core y plugins) y a la SPA (`gvsigol-frontend`, todas las apps).
Objetivo: que una pantalla nueva o retocada se vea igual venga del módulo que venga.

**Cómo usarla**
- Código nuevo: cumplir la guía.
- Código existente: no se reescribe por la guía. Al tocar una pantalla antigua, migrar lo que se toca
  (no la pantalla entera salvo que sea el encargo).
- Lo marcado como **[objetivo]** aún no existe en el código: es el destino acordado. Hasta que exista,
  seguir el patrón actual que se indica.
- Las referencias a ficheros son relativas a la raíz del workspace.

---

## 1. Reglas que no se saltan
1. **Los colores de interfaz salen del tema**, nunca de un hex fijo:
   administración `var(--gol-accent)` / `--gol-accent-dk` / `--gol-accent-lt`; SPA, `var(--spa-accent)` y el tema
   de `@scolab/common`.
   **La marca del cliente solo en la administración**: la SPA (visor 2D/3D, móvil, paneles, inicio de sesión y
   publicaciones insertables) es neutra e igual para todos los clientes, en acero. Si no, cada cliente pediría
   sus colores. Del cliente, en la SPA, solo el logotipo y el nombre.
2. **No cambiar la paleta** de los skins ni los colores de datos (leyendas, estados de negocio, simbología).
3. **Los PDF no se tocan** (plantilla de los manuales en `gvsig_doc/gvSIG/pdf/`, plantillas `@page` de plugins,
   impresión MapFish): colores y fuentes fijos a propósito.
4. **Textos de interfaz siempre traducibles** (Django `{% trans %}`, SPA `t()`), en tipo frase.
5. **No renombrar clases, ids, `data-testid` ni textos que usan los E2E** (`gvsigol-e2e`) sin actualizar los tests.
6. **Plantillas base**: todo cambio en `base*.html` o en `static/js/lib` se replica en su pareja `*_compress.html`
   (ver `WORKSPACE.md`).

---

## 2. Fundamentos (tokens)

### 2.1 Color
**Administración** — fuente única: `gvsigol_core/static/css/gol-tokens.css` (valores por defecto) y
`gol-themes.css` (cada `.skin-*` redefine el acento; el skin va en `<body class="{{GVSIGOL_SKIN}}">`).

| Token | Uso |
|---|---|
| `--gol-accent`, `--gol-accent-dk` | Botón principal, enlaces, pestaña activa, foco; `-dk` para hover/pulsado |
| `--gol-accent-lt` | Fondos suaves de selección (acento al 6 %) |
| `--gol-text` #2e3a45, `--gol-muted` #7b8a96 | Texto principal y secundario |
| `--gol-border` #e8ecef, `--gol-bg` #f4f6f8, `--gol-white` | Bordes, fondo de página, fondo de tarjeta |

- Tintes y variantes: `color-mix(in srgb, var(--gol-accent) 12%, transparent)`, no hex nuevos.
- En JS (p. ej. OpenLayers en la administración): `getComputedStyle(document.body).getPropertyValue('--gol-accent')`.
- Los alias `--pf-*`, `--pl-*`, `--h-*` existen por compatibilidad: en código nuevo usar `--gol-*`.
- Valor de reserva en `var()`: si hace falta, `var(--gol-accent, #4a7fa5)` (el valor por defecto real),
  **no** `#285A8C`.
- No crear `:root { --xx-* }` propios con colores del tema copiados a mano (p. ej. `--st-*`, `v3d-`, `cr-`):
  derivar de `--gol-*`. Un prefijo propio sí vale para tokens que solo tienen sentido en ese módulo.

**Colores de estado** — **[objetivo]** añadir a `gol-tokens.css` y usarlos en todos los módulos:

| Token | Valor propuesto | Uso |
|---|---|---|
| `--gol-success` | #28a064 (= `--gol-green` actual) | Correcto, completado, activo |
| `--gol-danger` | #c0392b | Error, borrar, fallido |
| `--gol-warning` | #d08b00 (texto sobre fondo claro: #9a6800) | Aviso, pendiente |
| `--gol-info` | #3d7ab5 (= `--gol-blue` actual) | Información neutra |

Fondos de estado: el mismo color con `color-mix` al 10-12 %. Hasta que existan, usar esos hex
(no inventar otros verdes/rojos).

**SPA** — neutra, igual para todos los clientes (ver regla 1). Fuente única: el tema por defecto de
`@scolab/common` (`apps/common/src/theme/themes.js`, accesible con `ThemeContext`), con acento acero `#54718c`.
- `ThemeProvider` publica el tema como variables CSS en `<html>` (tabla en `apps/common/src/theme/cssVars.js`):

  | Variable | Uso | Valor del tema |
  |---|---|---|
  | `--spa-accent`, `-dk`, `-lt` | Acento (botón principal, enlaces, selección); `-dk` hover y pulsado, `-lt` fondos suaves | `actionButtonColor` |
  | `--spa-text`, `--spa-muted` | Texto principal y secundario | `uiTextColor`, `uiMutedColor` |
  | `--spa-border`, `--spa-bg`, `--spa-surface` | Bordes, fondo, tarjetas | `uiBorderColor`, `uiBackgroundColor`, `uiSurfaceColor` |
  | `--spa-success`, `--spa-danger`, `--spa-warning` | Estados | `successColor`, `dangerColor`, `warningColor` |

  Valores neutros = los de `--gol-*` de la administración. Se llaman `--spa-*` y no `--gol-*` a propósito: la SPA no
  sigue el skin de Django.
- **Cómo usarlas**: en CSS y styled-components, `var(--spa-accent, #54718c)` y tintes con
  `color-mix(in srgb, var(--spa-accent, #54718c) 12%, transparent)`; en estilos en línea de JS, la misma cadena;
  donde no hay variables CSS (canvas de OpenLayers, ECharts), `spaColor("accent")` de `@scolab/common`.
- **Colores de datos en el mapa** (resultados de análisis, resaltados, capas generadas): en
  `apps/common/src/theme/mapColors.js` (`mapColors` de `@scolab/common`), no sueltos. No siguen el acento ni
  `brand_colors`.
- **Colores de cliente (`brand_colors`), apagado salvo decisión expresa**: `ThemeProvider` solo aplica los
  `theme_overrides` del `root-config` si este exporta `brand_colors = true`; entonces el tema y las `--spa-*` salen
  de ellos (la tabla de arriba dice qué clave cambia cada variable). Ningún proyecto lo tiene activado. Los
  `theme-overrides.js` existentes (alovera, almendralejo, castillalamancha, manises, picanya) se conservan sin
  efecto en el visor y el inicio de sesión; la portada `goldefault`, que se va a retirar, aún los aplica.
- Las publicaciones insertables (`apps/embed`) van dentro de webs de terceros: también neutras.
- Para un color que no está en la tabla, añadir la clave al tema por defecto (`themes.js`) y su fila en
  `cssVars.js`, no un hex suelto.
- No fijar a mano el azul de un skin concreto (#285a8c, #4682b4, #3b6383…) en CSS nuevo; el acero `#54718c`
  solo como valor de reserva de `var(--spa-accent, #54718c)`.
- Ni `#1890ff` (azul por defecto de antd) ni colores de antd sin pasar por el tema.
- **antd sigue el acento**: `ThemeProvider` pasa `actionButtonColor` a antd como color primario e informativo
  (`ConfigProvider.config`) y fija en `<html>` sus tonos claros (`antdLightShades` en `cssVars.js`: mezcla con
  blanco, porque la escala que genera antd para el acero sale gris oscuro). Requiere que el `root-config` cargue
  `antd.variable.min.css` en su `src/index.ejs` (los 39 actuales lo hacen; uno nuevo también debe hacerlo). Con
  `antd.min.css` antd se queda en azul. Éxito, aviso y error: los de antd. No forzar el color de `Button`,
  `Checkbox`, `Switch`, `Tabs`… con CSS propio: ya sale del tema.

### 2.2 Tipografía
- **Administración**: Source Sans Pro (la carga la base). Título de página 22px/700; texto 13-14px;
  etiquetas de formulario 12px/600; textos auxiliares 12px en `--gol-muted`.
- **SPA**: la fuente heredada de antd/sistema (`font-family: inherit`). En el móvil, la system stack de
  `buildMobileTheme`.
- **No añadir fuentes nuevas** (Inter, Google Sans, Roboto…) en código nuevo.
- Escala de tamaños: 11 · 12 · 13 · 14 · 15 · 16 · 20 · 22px. Nada de 12.5/13.5/14.5.

### 2.3 Forma y espacio
- **Radios**: 6px (controles pequeños), 8px (inputs, botones, tarjetas pequeñas), 12px (tarjetas, paneles,
  ventanas), 999px (pastillas/chips). En la administración `--gol-radius` (10px) es el radio de tarjeta existente.
- **Espaciado**: múltiplos de 4px (4, 8, 12, 16, 24, 32).
- **Sombras**: administración `--gol-shadow` (reposo) y `--gol-shadow-hv` (hover). SPA: la escala de
  `--mobile-shadow*` como referencia. No usar sombras duras grises (`#757575`).
- **Transiciones**: `--gol-transition` (0.2s). Respetar `prefers-reduced-motion: reduce`.

### 2.4 Capas (z-index) en la SPA
No hay escala de escritorio; hoy conviven valores de 0 a 999999.
- Modales, mensajes y popovers: los de antd (no forzar z-index sobre ellos).
- Visor móvil: escala de `buildMobileTheme.js` (controles 900, barra 1000, hoja 1100, overlay 1200).
- **[objetivo]** escala de escritorio en `common` con nombres. Mientras tanto, no introducir valores
  nuevos por encima de 2000 sin justificarlo en un comentario.

### 2.5 Puntos de corte
- **768px** es el corte móvil en administración (`max-width: 767px`) y en el visor (`deviceDetection.js`).
- Otros cortes solo dentro de un componente, y preferiblemente con `@container`.

### 2.6 Iconos
- **Administración**: Font Awesome **4.4.0**. Solo iconos que existan en esa versión
  (`fa-id-card`, `fa-microchip`, `fa-stop-circle`, `fa-address-card` NO existen: no se ven).
- **SPA**: `@ant-design/icons` 4.x. No añadir otras librerías de iconos.

---

## 3. Administración Django

### 3.1 Estructura de página
| Tipo | Patrón oficial | Referencia |
|---|---|---|
| Formulario | `gol-pg` | `gvsigol/gvsigol_auth/templates/role_add.html` |
| Listado | `pl-panel` + `golListTable()` | `gvsigol/gvsigol_auth/templates/role_list.html` |
| Simbología | `gol-sym-*` (solo dentro de simbología) | `gvsigol_symbology/templates/library_add.html` |

**Prohibido en pantallas nuevas**: las cajas de AdminLTE (`.box`, `box-header`, `box-body`).
Pantallas antiguas que aún las usan (migrar cuando se toquen): `toc_update`, `ogc_services`, `layer_config`,
`group_cache_config`, `geoserver/layer_upload_*`, `statistics_list`, administración de viewer3d y geoetl.

**Formulario `gol-pg`**
```html
<div class="gol-pg-page">
  <div class="gol-pg-header">
    <ol class="gol-pg-crumbs">…</ol>
    <h1 class="gol-pg-title"><span class="gol-pg-icon"><i class="fa fa-…"></i></span>{% trans "Add role" %}</h1>
    <p class="gol-pg-lead">{% trans "Short description of the screen" %}</p>
  </div>
  <div class="gol-pg-grid">
    <div class="gol-pg-card">
      <div class="gol-pg-body">
        <h2 class="gol-pg-card-title">…</h2>
        <!-- secciones: gol-pg-section / gol-pg-section-title -->
      </div>
      <div class="gol-pg-footer gol-pg-footer--sticky">…botones…</div>
    </div>
    <aside class="gol-pg-aside">
      <div class="gol-pg-aside-title"><i class="fa fa-lightbulb-o"></i> {% trans "Help" %}</div>
      <ul class="gol-pg-aside-list">…</ul>
    </aside>
  </div>
</div>
```
- Modificadores de tarjeta: `--wide`, `--full`, `--grow`, `--keep-fields` (formularios antiguos de services).
- Campos: obligatorio `gol-pg-required`, opcional `gol-pg-optional`, ayuda `gol-pg-hint`,
  error `gol-pg-alert` / `gol-pg-errors` (no `pf-error-msg` en código nuevo), validación
  `gol-pg-input-valid|invalid`.

**Listado `pl-panel`**: `pl-panel__header` (`__title`, `__actions`), `pl-search-form`, `table.pl-table`,
`pl-panel__foot`; estado vacío `pl-empty`. Tablas con `golListTable()`, no `.DataTable(` directo.

### 3.2 Migas de pan
- Se generan solas desde el menú lateral (`_gol_crumbs_slot.html` + `golBreadcrumbs.js`), siempre con «Inicio» primero.
- La vista puede pasar `menu`, `parent_label`, `parent_url` o `title` si la deducción no basta.
- Migas escritas a mano solo con `ol.gol-pg-crumbs`.

### 3.3 Botones
| Uso | Formulario | Listado |
|---|---|---|
| Acción principal (guardar, crear) | `btn-pf-save` | `btn-pl-add` |
| Secundaria | `btn-pf-secondary` | `btn-pl-outline` |
| Volver / cancelar | `btn-pf-back` | — |
| Terciaria | — | `btn-pl-ghost` |
| Probar conexión | `btn-pf-test` | — |
| Destructiva | **[objetivo]** `btn-pf-danger` / `btn-pl-danger` | en filas: `pl-row-btn pl-row-btn--danger` |
| Acción de una fila | — | `pl-row-btn` (solo icono) |

- **Prohibido en código nuevo**: `btn btn-default`, `btn btn-primary`, `btn btn-danger` sueltos de Bootstrap.
  Los listados antiguos los usan en las filas de `pl-table`, reestilados en `gol-list-page.css`: se ven igual que
  `pl-row-btn` y no hace falta cambiarlos.
- **Botones de fila**: no definir estilos propios en cada plugin. Todos en una celda, en este orden: los propios
  de la pantalla, editar y borrar.
  ```html
  <td><div class="pl-row-actions">
    <a class="pl-row-btn" href="…" title="{% trans "Edit" %}" aria-label="{% trans "Edit" %}"><i class="fa fa-edit" aria-hidden="true"></i></a>
    <form method="post" action="…">{% csrf_token %}<button type="submit" class="pl-row-btn pl-row-btn--danger" title="{% trans "Delete" %}" aria-label="{% trans "Delete" %}"><i class="fa fa-times" aria-hidden="true"></i></button></form>
  </div></td>
  ```
  | Acción en la fila | Icono |
  |---|---|
  | Editar | `fa-edit` (no `fa-pencil`) |
  | Borrar, quitar | `fa-times` en rojo (no `fa-trash`) |
  | Configurar | `fa-cogs` |
  | Recalcular, actualizar | `fa-refresh` |
  | Detener un proceso | `fa-stop` |
  | Descargar | `fa-download` |

  `fa-times` en una fila significa siempre borrar o quitar: para cancelar, descartar o revocar, otro icono.
- Una sola acción principal por pantalla o diálogo. Orden en el pie: secundaria(s) a la izquierda de la principal.

### 3.4 Otros componentes
- **Pestañas**: `.nav-tabs` (reestiladas en `gol-form-page.css`) con `i.tab-icon`.
- **Diálogos**: Bootstrap `modal` estilado por `gol-form-modal.css`, botón principal `btn-modal-accept`.
  Errores puntuales: `messageBox.show("error", …)`.
- **Avisos en página**: estilos de `gol-alerts.css`.
- **Chips y estados**: `gol-pg-chip` con los colores de estado (§2.1). No crear otro prefijo de chip por plugin.
- **Vacío**: `pl-empty` (listados) o `gol-pg-empty` (formularios).
- **Carga**: overlay existente (`.overlay(`) o `fa-spinner fa-spin`.
- **Estilos**: en un `.css` del módulo (`static/css/gol-<módulo>.css`), cargado por su `load_css_*.html`.
  Evitar `<style>` en plantillas y `style="…"` en línea salvo valores dinámicos.

### 3.5 Móvil
- Por debajo de 768px la administración muestra el aviso de pantalla grande (`_gol_mobile_notice.html`);
  no añadir excepciones por pantalla.

---

## 4. SPA (`gvsigol-frontend`)

### 4.1 Librerías
- **antd 4.23** (todas las apps del workspace) y `@ant-design/icons` 4.x. **antd-mobile 5.34** solo en el visor móvil.
- `styled-components` permitido; también CSS plano con un prefijo por app (BEM: `.app-bloque__elemento--mod`).
- API de antd: `open=`, no `visible=` (obsoleto en 4.23).

### 4.2 Componentes
| Necesidad | Usar |
|---|---|
| Ventana flotante (mover, redimensionar, minimizar) | `Window` de `@scolab/common` |
| Panel lateral / pestaña del cajón | Drawer y `ToggleDrawerBar` de common |
| Botón | `Button` de antd (no `<button>` nativo con CSS propio) |
| Aviso breve | `message` de antd |
| Aviso persistente / proceso largo | `notification` de antd |
| Confirmar acción en una fila o elemento | `Popconfirm` |
| Confirmar acción global o irreversible | `Modal.confirm` |
| Vacío / carga | `Empty` / `Spin` de antd |
| Formulario | `Form` de antd en `Window`; modelo: `ImportVector` y `PrintForm` |
| Tarjeta de entidad | modelo `common/src/components/PopupInfo/CardStyled.js` (radio 12-16, una paleta) |

- No hacer una tarjeta, ventana o barra nueva si la de common sirve; si no sirve, ampliarla en common.
- Evitar `style={{…}}` salvo valores calculados; evitar `!important` y selectores `&&&&` para ganar a antd.

### 4.3 Referencias
- **Buenas**: visor móvil (`apps/viewer/src/mobile`, `buildMobileTheme.js`), `PopupInfo/CardStyled.js`,
  `panels/src/styles/tokens.css`, `dashboard/src/styles/tokens.css`, foco y accesibilidad de geoinsights/geoagents.
- **No copiar**: `common/.../DraggableWindow` (código muerto), `Drawer/Styled.js`, `Miscellaneous/Styled.js`
  (grises fijos), apps de cliente `libra*` como modelo visual.

---

## 5. Textos
- **Tipo frase** en todo (títulos, botones, menús): «Añadir capa», «Add layer». Nada de Title Case ni MAYÚSCULAS.
- **Django**: msgid en **inglés**, traducido en `locale/`; `{% trans "…" context "<módulo>" %}` (`msgctxt`)
  cuando el texto choque con otro del core. Los msgids en castellano que ya existen se dejan.
- **SPA**: claves en `src/translations/<idioma>/trans.json` (editar como texto, ver `WORKSPACE.md`),
  claves en snake_case agrupadas por componente (`popup_info.no_features`). Idiomas: es, en, ca,
  ca-es-valencia, pt.
- Tono: directo y breve, de usted implícito (infinitivo/impersonal): «Guardar cambios», «No hay capas».
- Errores: qué ha pasado y qué puede hacer el usuario; sin trazas técnicas en la interfaz.
- Confirmaciones destructivas: nombrar el objeto («¿Borrar la capa «Parcelas»?») y el botón con el verbo («Borrar»).

---

## 6. Accesibilidad mínima
- `aria-label` en todo botón que solo tenga icono (también `<Button icon={…}/>` de antd).
- Nunca `outline: none` sin un `:focus-visible` equivalente. Anillo de foco con el acento del tema.
- Contraste de texto AA (4.5:1); no usar `--gol-muted` para texto importante sobre `--gol-bg`.
- Zonas táctiles de 44px en el móvil (`--mobile-touch`).
- Respetar `prefers-reduced-motion`.

---

## 7. Pruebas E2E y selectores
- Todo elemento interactivo nuevo lleva `data-testid="<app>-<elemento>"` en kebab-case
  (`symbology-new-style`, `geoinsights-launcher`). En plantillas Django, igual y en su `*_compress.html`.
- Los tests también dependen de ids (`#ol-map`, `#toc`), clases propias (`.layer-tree-container`,
  `.gol-mobile-*`, `.v3d-feature--bim`…) y textos en castellano: buscarlos en `gvsigol-e2e/tests` antes de renombrar.

---

## 8. Deuda conocida (pendiente, arreglar aparte)
- Iconos FA inexistentes en 4.4.0: `fa-id-card` (project_add/update/clone), `fa-microchip`, `fa-stop-circle`,
  `fa-address-card` (geocopilot_project_config, attributions_form, geoetl `etl.html`).
- Anillo de foco de formularios fijo en el azul de skin-blue (`rgba(74,127,165,0.12)`): no sigue el skin.
- 21 `var(--gol-accent, #285A8C)` con un valor de reserva que no es el por defecto.
- `statistics_list.html` define `--st-*` fijos que no siguen el skin.
- SPA: seis sistemas de variables por app (`--mobile-*`, `--gc-*`, `--pn-*`, `--dash-*`, `--gi-*`, `--ga-*`)
  sin fuente común (ver §2.1 [objetivo]); `#54718c` fijo en `panels` (`tokens.css` y `MapWidget.js`): pasar a
  `var(--spa-accent, #54718c)`.
- SPA: `common`, `viewer` y `routing` ya no tienen azules de interfaz sueltos (solo colores de datos y el chat
  de GeoCopilot, `--gc-*`, pendiente aparte). Quedan en otras apps (simbología, dashboard…): pasarlos a
  `var(--spa-accent, #54718c)` al tocarlos.
- Tokens de estado y botón destructivo propio aún no creados (§2.1, §3.3).
