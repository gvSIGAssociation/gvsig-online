# Simbología de gvSIG Online (`gvsigol_symbology`)

Estilos de las capas (SLD publicados en GeoServer), biblioteca de símbolos y rampas de color. Este documento describe
sobre todo la **simbología avanzada de puntos, líneas y polígonos**: tramas, guiones a medida, marcas a lo largo de
las líneas, flechas en los extremos, desplazamiento lateral, formas nuevas y símbolos predefinidos.

## Principio: lo existente no cambia

- Los simbolizadores `MarkSymbolizer`, `LineSymbolizer` y `PolygonSymbolizer` tienen un campo `options` (JSON en un
  `TextField`, compatible con Django 2). **`options = NULL` es un simbolizador clásico** y se genera exactamente como
  siempre, en el SLD y en el estilo del visor de teselas vectoriales (MVT).
- El editor solo envía opciones si el símbolo usa algo que el clásico no puede expresar. Abrir un símbolo antiguo y
  cambiarle el color lo deja clásico.
- Las columnas del modelo siguen siendo la fuente de los valores básicos (colores, opacidades, grosor, tamaño,
  rotación, `stroke_dash_array`). Las opciones solo añaden lo demás.
- Grosores, tamaño y opacidad de las marcas admiten decimales (`IntegralFloatField`): los valores enteros se siguen
  leyendo como enteros, así que el SLD, el JSON del editor y las exportaciones no cambian (`"1"`, nunca `"1.0"`).

Las etiquetas (`TextSymbolizer.options`) siguen el mismo principio: ver `label_options.py` y `label_sld.py`.

## Qué se puede hacer

| Tipo | Opciones | SLD (GeoServer) | Visor MVT |
|---|---|---|---|
| Punto | 22 formas (`symbol_options.SHAPES`) | `WellKnownName` (`shape://`, `extshape://`, `qgis://`) | icono SVG generado |
| Punto | sin relleno, desplazamiento X/Y, ángulo sumado desde un campo | `Displacement`, `Rotation` con `ogc:Add` | `icon-offset`, `icon-rotate` |
| Línea | extremos, esquinas, guiones a medida y su desfase | `stroke-linecap/linejoin/dasharray/dashoffset` | `line-cap/join/dasharray` + desfase en el SPA |
| Línea | desplazamiento lateral (+ izquierda) | `PerpendicularOffset` | SPA (`symbolExtras.js`) |
| Línea | marcas a lo largo (traviesas, puntos, flechas...) | `GraphicStroke` + guiones | SPA |
| Línea | marcas al inicio y al final | `startPoint`/`endPoint` + `startAngle`/`endAngle` | SPA |
| Polígono | sin relleno; trama (7 dibujos) con o sin fondo | `GraphicFill` con `shape://` o círculos | SPA (`CanvasPattern`) |

**No se ofrece**, por no funcionar en GeoServer 2.28 o en el visor MVT (validado en la fase 0):

- Relleno con imagen (`GraphicFill` + `ExternalGraphic`): GeoServer no pinta nada, sin aviso en el log.
- Trama con rotación libre (sale cortada), `shape://dot` como trama (no pinta), relleno aleatorio y fuentes `ttf://`.
- Formas `qgis://` no validadas: un nombre desconocido **tumba la capa entera** en GeoServer. No añadir nada a
  `SHAPES` sin probarlo antes con `GetMap`.

## Cómo está hecho

```
editor (JS)  --options-->  symbol_options.normalize  -->  BD (options)
                                                         |
                    sld_builder --(options)--> symbol_sld.build_symbolizer --> SLD --> GeoServer (WMS, impresión)
                    mapbox_style_converter --(options)--> mapbox_symbol_converter --> estilo Mapbox + metadata
                                                                                      "gvsigol:symbol" --> SPA
```

| Pieza | Fichero | Qué hace |
|---|---|---|
| Esquema | `symbol_options.py` | Esquema v1, normalización estricta (lista blanca de formas, límites, colores), forma clásica equivalente |
| SLD | `symbol_sld.py` | Un simbolizador nuevo puede dar varios SLD (fondo + trama; trazo + marcas + extremos). El primero lleva la `VendorOption` `gvsigol-symbol` |
| Importación | `services._sld_import_symbolizers`, `services_library.upload_library` | Recuperan las opciones solo si al regenerar el SLD sale **idéntico**; si no, se importa como siempre |
| Guardado | `symbolizer_factory.py` | Normaliza las opciones; en las marcas guarda en `well_known_name` la forma clásica equivalente |
| Vista previa | `symbol_preview.py`, vista `symbol_preview/` | El SLD que se publica, pintado por GeoServer con las capas `preview:preview_*` |
| Conversor MVT | `plugin_featureapi/.../mapbox_symbol_converter.py` | Lo nativo en Mapbox; lo demás en `metadata["gvsigol:symbol"]` |
| Visor MVT | `gvsigol-frontend/apps/common/src/project/symbolExtras.js` | Pinta tramas, desplazamiento, marcas y extremos (OpenLayers) |
| Editor | `static/js/lib/symbology/SymbolOptionsEditor.js` y `*Symbolizer.js` | Pestañas, selectores visuales, vista previa grande |
| Predefinidos | `static/js/lib/symbology/SymbolPresets.js` | 33 símbolos (8 de punto, 15 de línea, 10 de polígono) |

Detalles que conviene conocer:

- **Orden de dibujo.** El SLD se genera de mayor a menor `order` (el de `order` 0 se pinta encima, como la fila de
  arriba del editor). La importación de SLD numera igual.
- **Vista previa.** La leyenda (`GetLegendGraphic`) se pide con la sesión del usuario. Las líneas con decoraciones se
  pintan con un `GetMap` sobre una línea quebrada y con las credenciales de servicio del servidor: solo sobre las
  capas técnicas `preview:preview_*`, por POST (el `SLD_BODY` con las cabeceras de la sesión supera el límite de Tomcat
  en GET) y con el `NamedLayer` cualificado (si no, GeoServer pinta el estilo guardado sin avisar).
- **Exportación de bibliotecas.** Si una biblioteca tiene símbolos avanzados se avisa y se ofrece «Exportar para
  versiones anteriores» (`library_export/<id>/?compat=1`), que genera SLD clásicos: las versiones anteriores de gvSIG
  Online leen los parámetros por posición y no saben importar los avanzados.

## Despliegue

1. Antes de migrar, comprobar que ninguna vista SQL usa las tablas de simbolizadores (si la hubiera, la migración
   fallaría sin aplicar nada):

   ```sql
   SELECT DISTINCT v.relname FROM pg_depend d JOIN pg_rewrite r ON r.oid = d.objid
   JOIN pg_class v ON v.oid = r.ev_class JOIN pg_class t ON t.oid = d.refobjid
   WHERE t.relname IN ('gvsigol_symbology_marksymbolizer', 'gvsigol_symbology_linesymbolizer',
                       'gvsigol_symbology_polygonsymbolizer') AND v.oid <> t.oid;
   ```

2. `python manage.py migrate gvsigol_symbology 0013` (añade `options` y pasa cinco columnas de entero a decimal).
3. Regenerar `gvsigol-compress.js` con `build/compress-js.cfg` (incluye `SymbolOptionsEditor.js` y `SymbolPresets.js`).
4. Desplegar `plugin_featureapi` (conversor, `CONVERTER_VERSION = 7`: las cachés de estilos Mapbox de versiones
   anteriores se regeneran solas) y el frontend (`symbolExtras.js`).
5. Opcional: `python manage.py symbology_symbolizer_stats` (solo lectura) para ver qué se usa en la instalación.

Las capas de vista previa `preview:preview_point/line/polygon` deben existir en GeoServer (las tablas las crea
`docker/gvsigol-postgis/conf/init.sql`; ningún script publica las capas).

## Tests

- Django: `python manage.py test gvsigol_symbology gvsigol_plugin_featureapi`. Los ficheros de referencia están en
  `test_golden/`; para regenerarlos tras un cambio intencionado, `SYMBOLOGY_UPDATE_GOLDEN=1` (y
  `FEATUREAPI_UPDATE_GOLDEN=1`), revisando el diff antes de subirlos.
- `test_golden/symbol_editor_output.json` y `symbol_presets_output.json` son la salida real del editor JS; si cambian
  los editores o los predefinidos hay que volver a capturarla.
- Frontend: `symbolExtras.test.js` y `symbolExtras.olms.test.js` en `apps/common` (el fixture
  `__fixtures__/symbolExtras.layers.json` es una copia de `plugin_featureapi/test_golden/newsym_*.json`).
- E2E: suite `symbology` de `gvsigol-e2e` (solo lectura).

## Editor de simbología del visor

El visor (SPA) tiene su propio editor de estilos: la app `@scolab/symbology` de `gvsigol-frontend`,
que se abre con la acción «Editar simbología» del menú de cada capa. Usa una API JSON aditiva de este
módulo; las vistas de la administración no cambian y los estilos son los mismos en los dos sitios.

- **API** (`editor_api.py`, lógica en `editor_service.py`), bajo `/gvsigonline/symbology/api/v1/`, con
  la autenticación DRF de la SPA (Bearer de Keycloak, JWT o Basic):
    - `layers/<id>/styles/` (GET lista, POST crear), `styles/<sid>/` (GET, PUT con `fingerprint`,
      DELETE `?fingerprint=`), `styles/<sid>/default/`, `styles/<sid>/sld/`.
    - `layers/<id>/preview/` (POST crea o actualiza `<nombre>__tmp`; DELETE `?name=`), `editor-conf/?type=`,
      `unique-values/?field=`, `minmax/?field=`, `raster-stats/`, `sld-import/` (multipart).
    - `libraries/`, `libraries/<id>/symbols/`, `ramp-libraries/`, `ramp-libraries/<id>/` (solo lectura).
- **Permisos**: los de la administración (`can_edit_style`: staff y gestor de la capa; bibliotecas y
  rampas, staff). La configuración del proyecto (`plugin_projectapi`) trae `can_edit_style` por capa,
  calculado con los roles pedidos una sola vez por petición.
- **Mismo resultado que el editor clásico**: el visor envía el `style_data` de siempre y se llama a los
  mismos `services_<tipo>`; los tests de `tests_editor_api.py` comprueban que leer y guardar sin cambios
  deja el mismo SLD. Huella (`fingerprint`) para no pisar cambios ajenos (409).
- **Despliegue**: la app se activa poniendo `@scolab/symbology` en el importmap del `root-config` del
  proyecto (hoy `dev` y `test`) y su workspace en `package.spa*.json`. En Kubernetes, el configmap
  `importmap` sale de `root-config/<proyecto>/src/importmap.dockerkeycloak.json` (`install-gvsigonline.sh`);
  en una instalación existente hay que volver a crearlo. Sin la entrada en el importmap la acción no aparece.
- **Manual**: `gvsig_doc`, manual del visor, página «Editar la simbología» (`visor/editar-simbologia.md`).
- **Tests**: `tests_editor_api.py` (backend), jest de `apps/symbology` y `apps/common/src/project/refreshLayerStyle.test.js`,
  y E2E `tests/viewer/symbology-editor.spec.ts` de `gvsigol-e2e` (solo lectura; la vista previa se simula).

## Agrupación por áreas (tipo `AG`)

Estilo de una capa de **puntos** que, por rangos de escala (niveles), pinta los polígonos de otra capa
(regiones, municipios...) con el valor agregado de los puntos: recuento, suma, media, mínimo o máximo.
Requisito del proyecto de Tocantins («ver la información agrupada por área geográfica, región y municipio»).

- **Configuración**: `Style.options` (JSON, migración `0014`), validada en `area_aggregation.normalize`:
  operación y campo, clasificación (cuantiles, intervalos iguales o Jenks; 2-9 clases; colores; cortes
  `fixed` —con todos los datos, por defecto— o `dynamic` —con el filtro activo—) y niveles. Cada nivel:
  capa de zonas (PostGIS de polígonos en la **misma base de datos** que los puntos), su campo clave, la unión
  (por campo de los puntos, recomendada, o espacial `within`/`intersects`), campo de etiqueta y rango de
  escalas (`min_scale`/`max_scale`, como Min/MaxScaleDenominator; gana el primer nivel que encaja).
- **Puntos**: la parte de los puntos es un símbolo único normal (reglas como las de `services_unique_symbol`).
  El servidor fuerza en sus reglas `MaxScaleDenominator` = el menor `min_scale` de los niveles (incluido el
  de agrupación): los puntos solo se ven más cerca que cualquier nivel.
- **Nivel de agrupación de puntos** (`type: cluster`, opcional, uno como máximo; los demás son
  `type: zones`): círculos con el número de puntos cercanos, normalmente entre el nivel de zonas más cercano
  y los puntos sueltos. Lo pinta GeoServer con `gs:PointStacker` (como el tipo `CP`) en un segundo
  `FeatureTypeStyle` del mismo SLD (`sld_builder`, `cellSize` = `cell_size` del nivel). No puede solaparse
  con otro nivel y necesita `min_scale`. Reglas generadas (el editor no las enseña, se regeneran al guardar):
  `agcluster_single` (un punto: el símbolo de los puntos) y `agcluster_c<i>` (una por clase, con los
  **colores de la clasificación**). Los cortes (`breaks` del nivel) se calculan al guardar
  (`area_aggregation.cluster_breaks`): con el método y las clases de la clasificación, sobre el número de
  puntos de cada celda de `cell_size` píxeles a la escala media del nivel. El visor no pide coropletas en ese
  nivel y la API lo rechaza. La vista previa del editor (`update_preview` con `style=AG`, estilo
  `<nombre>__tmp`) enseña puntos y agrupación como los dibuja GeoServer.
- **Coropletas**: solo las pinta el visor (`gvsigol-frontend/apps/common/src/project/areaAggregation.js`) con
  `POST /gvsigonline/api/v1/layers/<id>/area-aggregation/` de `plugin_featureapi`
  (`api_area_aggregation.py`): aplica el filtro del visor (formato de la feature API) a los puntos y los
  permisos de lectura (con sus CQL) de las dos capas, devuelve las zonas en GeoJSON simplificadas para la
  resolución del mapa y los cortes. Caché: geometrías 10 min, valores 1 min. Timeout de consulta 30 s.
  **El WMS externo solo ve los puntos** (fuera de alcance).
- **Editor**: en la administración, «Agrupación por áreas» en `select_legend_type` (solo capas de puntos).
  Vistas `area_aggregation_add`/`area_aggregation_update`: la página de símbolo único (el símbolo de los
  puntos; bloque `unique_symbol_extra_sections`) más el panel `area_aggregation_editor_js.html` (niveles,
  valor, clasificación y vista previa de las coropletas del nivel de la escala actual con la misma API).
  La API JSON del editor del visor (`editor_service`) también admite `AG`, pero ese editor no está activo.
- **Descargar / importar SLD**: el SLD de GeoServer solo tiene los puntos y la agrupación de puntos, así que
  `sld_download` (y la API `styles/<id>/sld/`) añade la configuración en un comentario
  (`<!-- gvsigol:area-aggregation:v1 <JSON en base64> -->`, `area_aggregation.embed_in_sld`). `services.sld_import`
  lo reconoce: quita el `FeatureTypeStyle` con transformación (la importación clásica solo lee el primero),
  importa las reglas de los puntos y `services_area_aggregation.import_config` recrea el estilo `AG` (cortes de
  la agrupación recalculados). Si la configuración no vale en la instalación de destino (no existen las capas
  de zonas...), queda un estilo normal de los puntos visible a todas las escalas. Otros programas (QGIS...)
  ignoran el comentario y solo ven los puntos y la agrupación.
- **Paquetes de proyecto** (`AG` y `MS`): la exportación (`export_service._styles_payload`) mete la
  configuración en el SLD igual que «Descargar SLD», con `layer_ref` (`workspace:nombre`) en cada nivel que
  apunta a otra capa (`area_aggregation.with_layer_refs`). La importación aplaza estos estilos hasta que están
  todas las capas (`import_service._flush_aggregation_styles`), traduce los ids (capa del paquete →
  `id_map`; si no viene en el paquete, la del mismo `workspace:nombre`; si no, 0) y los crea con
  `sld_import`, como «Importar SLD». Si falta alguna capa queda el estilo de la propia capa y el informe
  lo indica (`style_aggregation_not_restored`). Paquetes antiguos sin la configuración: `AG` → símbolo único,
  `MS` → reglas de la propia capa.
- **Tests**: `python manage.py test gvsigol_symbology.tests_area_aggregation
  gvsigol_plugin_featureapi.test.test_area_aggregation` (sin BD).

## Coropletas multiescala (tipo `MS`)

Estilo de una capa de **polígonos** (p. ej. municipios) que pinta un mismo fenómeno, ya guardado en un
campo de cada capa, con un nivel administrativo distinto según la escala: de lejos los polígonos de otra
capa (regiones...) con su propio campo y, más cerca, los de la propia capa. No agrega nada (eso es la
agrupación por áreas, `AG`): cada nivel tiene su valor. Las **clases se calculan por nivel**, con los
mismos colores, porque los valores absolutos de una región y de un municipio no son comparables.

- **Configuración**: `Style.options` (`kind: multiscale`), validada en `multiscale.normalize`. Reutiliza la
  clasificación, los colores y el trazo de `area_aggregation`. Niveles: exactamente uno `type: self` (la
  propia capa) y otros `type: layer` (`layer_id`, cualquier capa PostGIS de polígonos que el usuario pueda
  leer, de cualquier base de datos), cada uno con `value_field` numérico, `label_field` y escalas. El de la
  propia capa no puede solaparse con los demás.
- **La propia capa** la pinta GeoServer: `services_multiscale` genera una regla por clase (cortes fijos
  calculados al guardar, `multiscale.self_breaks`; la primera clase se lleva también lo que quede por debajo
  y la última lo de arriba), otra para los polígonos sin valor y las etiquetas, en el rango de escalas del
  nivel.
- **Los otros niveles** los pinta el visor con la misma capa compañera que la agrupación por áreas
  (`areaAggregation.js`, `kind: multiscale`), con `POST /gvsigonline/api/v1/layers/<id>/multiscale/` de
  `plugin_featureapi` (`api_multiscale.py`): polígonos simplificados para la resolución, valor, etiqueta y
  cortes del nivel, con los permisos de lectura (CQL) de las dos capas. **No aplica el filtro del visor**: es
  de la capa del estilo y los niveles son otras capas. Caché de 10 min.
- **Editor**: «Coropletas multiescala» en `select_legend_type` (solo capas de polígonos), vistas
  `multiscale_add` / `multiscale_update` (`multiscale_add.html`). La vista previa enseña el nivel de la
  propia capa con el estilo temporal de GeoServer (`update_preview` con `style=MS`) y los demás con la API.
- **Descargar / importar SLD**: como `AG` (la configuración va en el comentario; la importación recrea el
  estilo o, si las capas de los otros niveles no existen, deja las clases de la propia capa). En los
  paquetes de proyecto se importa como estilo de expresiones (las clases de la propia capa).
- **Tests**: `python manage.py test gvsigol_symbology.tests_multiscale` (sin BD).
