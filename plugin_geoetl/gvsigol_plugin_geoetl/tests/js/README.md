# Tests JS de los nodos predictivos

Cargan el JS **real** del editor (`TableShape.js` cabecera, `SchemaPropagator.js` y
`PredictiveShapes.js`) en jsdom con jQuery real. Solo draw2d y el backend están simulados, así que
comprueban los diálogos (rellenar, validar, guardar, reabrir), los esquemas y el veto de conexiones
entre puertos de distinto tipo. No comprueban el dibujo en el canvas.

Las dependencias no están en el repositorio. Se instalan fuera del árbol:

```bash
mkdir -p /tmp/etl-js && cd /tmp/etl-js && npm init -y && npm install jsdom@22 jquery@3.6.0
cd <repo>/plugin_geoetl/gvsigol_plugin_geoetl/tests/js
NODE_PATH=/tmp/etl-js/node_modules node run.js
```

## Tarjeta de error de ejecución

`run_error.js` carga el `EtlRunError.js` real: nodo legible, copiar, cerrar, errores de otro flujo y sin repintar en cada consulta.

```bash
NODE_PATH=/tmp/etl-js/node_modules node run_error.js
```

## Relleno del formulario

`fill_form.js` carga el `DrawNodes.js` real: valores sin opción en el desplegable, selección múltiple y opciones sin duplicar.

```bash
NODE_PATH=/tmp/etl-js/node_modules node fill_form.js
```

## Chat del asistente

`assistant.js` carga el `Assistant.js` real (con `marked` y `DOMPurify` reales) y simula el canvas y el
backend. Cubre el arranque de un workspace nuevo, lo que se envía al servidor, los ids clicables, Detener,
↑/↓, el contador, copiar, editar y reenviar, regenerar, el historial con el estado de las propuestas y la
exportación a Markdown.

```bash
NODE_PATH=/tmp/etl-js/node_modules node assistant.js
```

## Nuevo proceso desde plantilla

`templates.js` carga el `etl_templates.js` real con el marcado del menú «Nuevo» y del modal sacado de
`dashboard_geoetl_workspaces_list.html`, y simula el backend (probar, crear, destinos) y el modal de
Bootstrap. Cubre la apertura y la carga de almacenes y grupos, las tablas propuestas desde el nombre, el
resultado de probar la fuente (identificador numérico primero, campos reservados desactivados), que cambiar
la URL obligue a volver a probar, las validaciones, lo que se envía al crear, la apertura del editor y los
errores del servidor. También la apertura desde el asistente (`?template=realtime&name=…&url=…&id_field=…`):
modal relleno, prueba automática, identificador sugerido, sin crear nada y sin volver a abrirse al recargar.

```bash
NODE_PATH=/tmp/etl-js/node_modules node templates.js
```

## Nodo ArcGIS

`arcgis.js` carga el `TableShape.js` y el `DrawNodes.js` reales: ver capas, elegir capa y campos, aceptar, restaurar un flujo guardado, errores y respuestas atrasadas.

```bash
NODE_PATH=/tmp/etl-js/node_modules node arcgis.js
```
