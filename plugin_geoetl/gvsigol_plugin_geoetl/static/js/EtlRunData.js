/* global draw2d, gettext, Cookies, etlIsNodeFigure, etlFigureRoot, etlFigureIdOfPort, etlPortOnFigure */

/*
 * Datos de la ejecución en el canvas:
 *
 * - EtlRowCounts: número de filas en cada conexión. Sale de ETLstatus.node_counts, que el panel de
 *   estado ya consulta: se actualiza mientras se ejecuta (los nodos que escriben por lotes van
 *   sumando; el resto da el número de golpe al acabar) y se queda tras la ejecución.
 * - EtlPreview: clic derecho sobre un nodo → «Vista previa de datos». Ejecuta hasta ese nodo con las
 *   primeras filas de cada entrada (como el play: panel de estado, Detener y números en las
 *   conexiones) y abre lo que sale en el ETL Visualizer, sin escribir nada.
 *
 * Los textos vienen de window.ETL_RUN_DATA_TXT (etl.html), ya traducidos.
 */
(function () {
	var TXT = window.ETL_RUN_DATA_TXT || {};

	function t(key, fallback) {
		return TXT[key] || fallback || key;
	}

	function view() {
		return window.etlApp && window.etlApp.view;
	}

	var numberFormat = (window.Intl && Intl.NumberFormat)
		? new Intl.NumberFormat(document.documentElement.lang || undefined)
		: null;

	function fmtNumber(n) {
		return numberFormat ? numberFormat.format(n) : String(n);
	}

	function nodeIdOfPort(port) {
		var id = (typeof etlFigureIdOfPort === 'function') ? etlFigureIdOfPort(port) : null;
		if (id) {
			return id;
		}
		var parent = port && port.getParent ? port.getParent() : null;
		var root = (parent && typeof etlFigureRoot === 'function') ? etlFigureRoot(parent) : parent;
		return root && root.getId ? root.getId() : null;
	}

	// ---------------------------------------------------------------- recuento en las conexiones

	var EtlRowCounts = (function () {
		var lastKey = null;

		function locator() {
			var L = draw2d.layout.locator;
			if (L.PolylineMidpointLocator) {
				return new L.PolylineMidpointLocator();
			}
			return new L.ManhattanMidpointLocator();
		}

		function removeLabel(line) {
			if (line._etlCountLabel) {
				try {
					line.remove(line._etlCountLabel);
				} catch (e) {
					// la conexión ya no está en el canvas
				}
				line._etlCountLabel = null;
			}
		}

		function setLabel(line, text, live, tooltip) {
			var label = line._etlCountLabel;
			if (!label) {
				label = new draw2d.shape.basic.Label({
					text: text,
					fontSize: 10,
					bold: true,
					fontColor: '#2e3a45',
					bgColor: '#ffffff',
					color: '#b8c6d1',
					stroke: 1,
					radius: 8,
					padding: {top: 1, right: 6, bottom: 1, left: 6}
				});
				if (label.setSelectable) {
					label.setSelectable(false);
				}
				if (label.setDraggable) {
					label.setDraggable(false);
				}
				line.add(label, locator());
				line._etlCountLabel = label;
			}
			if (label.getText() !== text) {
				label.setText(text);
			}
			label.setFontColor(live ? '#2d5f80' : '#2e3a45');
			label.setColor(live ? '#4a7fa5' : '#b8c6d1');
			if (label.shape && label.shape.node) {
				label.shape.node.setAttribute('data-etl-rows', text);
				var title = label.shape.node.querySelector('title');
				if (!title) {
					title = document.createElementNS('http://www.w3.org/2000/svg', 'title');
					label.shape.node.appendChild(title);
				}
				title.textContent = tooltip || '';
			}
		}

		function eachLine(fn) {
			var canvas = view();
			if (!canvas || !canvas.getLines) {
				return;
			}
			canvas.getLines().each(function (i, line) {
				if (line instanceof draw2d.Connection) {
					fn(line);
				}
			});
		}

		function clear() {
			lastKey = null;
			eachLine(removeLabel);
		}

		function update(nodeCounts) {
			var key = JSON.stringify(nodeCounts || null);
			if (key === lastKey) {
				return;
			}
			lastKey = key;
			var nodes = (nodeCounts && nodeCounts.nodes) || {};
			eachLine(function (line) {
				var source = line.getSource && line.getSource();
				var info = source ? nodes[nodeIdOfPort(source)] : null;
				var portName = source && source.getName ? source.getName() : null;
				if (!info || !info.ports || info.ports[portName] == null) {
					removeLabel(line);
					return;
				}
				var rows = info.ports[portName];
				var estimated = (info.estimated || []).indexOf(portName) !== -1;
				var text = (estimated ? '~' : '') + fmtNumber(rows) + (info.live ? ' …' : '');
				var tooltip = info.live ? t('rowsSoFar', 'Rows so far')
					: (estimated ? t('rowsEstimated', 'Estimated rows (the table was too big to count in time)')
						: t('rows', 'Rows'));
				setLabel(line, text, info.live, tooltip);
			});
		}

		/** Una conexión nueva que sale de un puerto con recuento también lo enseña. */
		function refresh() {
			var key = lastKey;
			lastKey = null;
			update(key ? JSON.parse(key) : null);
		}

		return {update: update, clear: clear, refresh: refresh};
	})();

	// ---------------------------------------------------------------- vista previa de un nodo

	var EtlPreview = (function () {
		var menu = null;
		// Vista previa lanzada desde esta página: {taskId, win, done}
		var pending = null;

		function nodeAt(clientX, clientY) {
			var canvas = view();
			if (!canvas) {
				return null;
			}
			var p = canvas.fromDocumentToCanvasCoordinate(clientX, clientY);
			var figure = canvas.getBestFigure(p.x, p.y);
			if (!figure || figure instanceof draw2d.Connection) {
				return null;
			}
			var root = (typeof etlFigureRoot === 'function') ? etlFigureRoot(figure) : figure;
			return (root && typeof etlIsNodeFigure === 'function' && etlIsNodeFigure(root)) ? root : null;
		}

		function hideMenu() {
			if (menu) {
				menu.remove();
				menu = null;
			}
		}

		function showMenu(figure, pageX, pageY) {
			hideMenu();
			menu = $('<ul class="etl-node-menu" role="menu"></ul>');
			var item = $('<li role="menuitem" tabindex="0"></li>')
				.append('<i class="fa fa-table" aria-hidden="true"></i>')
				.append($('<span></span>')
					.append($('<strong></strong>').text(t('previewMenu', 'Preview data')))
					.append($('<small></small>').text(t('previewMenuHint', 'Run up to here with the first rows'))));
			item.on('click keydown', function (e) {
				if (e.type === 'keydown' && e.key !== 'Enter' && e.key !== ' ') {
					return;
				}
				e.preventDefault();
				hideMenu();
				run(figure);
			});
			menu.append(item);
			$('body').append(menu);
			var w = menu.outerWidth(), h = menu.outerHeight();
			var x = Math.min(pageX, $(window).scrollLeft() + $(window).width() - w - 8);
			var y = Math.min(pageY, $(window).scrollTop() + $(window).height() - h - 8);
			menu.css({left: x, top: y});
			item.trigger('focus');
		}

		/** Pestaña que se abre ya (si se abre al acabar, el navegador la bloquea) y espera al Visualizer. */
		function openWaitingTab() {
			var win = null;
			try {
				win = window.open('', '_blank');
			} catch (e) {
				win = null;
			}
			if (win && win.document) {
				var doc = win.document;
				doc.open();
				doc.write('<!DOCTYPE html><html><head><meta charset="utf-8"><title></title></head>' +
					'<body style="font-family:sans-serif;color:#5b6b78;display:flex;align-items:center;' +
					'justify-content:center;height:90vh;margin:0"><p id="m"></p></body></html>');
				doc.close();
				doc.title = t('title', 'Preview');
				doc.getElementById('m').textContent = t('waiting', 'Running the preview…');
			}
			return win;
		}

		function closeTab() {
			if (pending && pending.win && !pending.win.closed) {
				pending.win.close();
			}
		}

		function run(figure) {
			var canvas = view();
			if (!canvas || !figure) {
				return;
			}
			closeTab();
			pending = {taskId: null, win: openWaitingTab(), done: false};
			var mine = pending;

			// Igual que el play: los números de las conexiones y el panel de estado son de esta ejecución
			EtlRowCounts.clear();
			if (typeof window.setEtlRunStatusDock === 'function') {
				window.setEtlRunStatusDock({status: 'Running', message: t('running', 'Running…'), progress: 5});
			}

			var writer = new draw2d.io.json.Writer();
			writer.marshal(canvas, function (json) {
				var data = new FormData();
				data.append('jsonCanvas', JSON.stringify(json));
				data.append('username', window.username || '');
				data.append('preview_node', figure.getId());
				var etlId = ($('#etl_id').val() || '').trim();
				if (etlId) {
					data.append('id_ws', etlId);
				}
				$.ajax({
					type: 'POST',
					url: '/gvsigonline/etl/etl_read_canvas/',
					data: data,
					cache: false,
					contentType: false,
					processData: false,
					beforeSend: function (xhr) {
						xhr.setRequestHeader('X-CSRFToken', Cookies.get('csrftoken'));
					},
					success: function (resp) {
						if (mine === pending) {
							mine.taskId = (resp && resp.task_id) || null;
						}
						if (typeof getCurrentCanvasStatus === 'function') {
							getCurrentCanvasStatus();
						}
					},
					error: function () {
						if (mine === pending) {
							closeTab();
							pending = null;
						}
						if (typeof getCurrentCanvasStatus === 'function') {
							getCurrentCanvasStatus();
						}
					}
				});
			});
		}

		/** Lo llama el panel de estado en cada consulta: al acabar la vista previa abre el Visualizer. */
		function onStatus(data) {
			if (!pending || !pending.taskId || !data || data.task_id !== pending.taskId) {
				return;
			}
			if (data.status === 'Running' || data.status === 'Stopping') {
				return;
			}
			var win = pending.win;
			pending = null;
			if (data.status === 'Success' && data.visualizer_session_id) {
				var url = (window.ETL_VISUALIZER_BASE || '/etl-visualizer/') + data.visualizer_session_id + '/';
				if (win && !win.closed) {
					win.location.href = url;
				} else {
					window.open(url, '_blank');
				}
			} else if (win && !win.closed) {
				// Error, parada o nada que enseñar: el motivo está en el panel de estado
				win.close();
			}
		}

		function install() {
			var parent = $('#canvas-parent');
			if (!parent.length) {
				return;
			}
			parent.on('contextmenu', function (e) {
				var figure = nodeAt(e.clientX, e.clientY);
				if (!figure) {
					hideMenu();
					return;
				}
				e.preventDefault();
				showMenu(figure, e.pageX, e.pageY);
			});
			$(document).on('mousedown', function (e) {
				if (menu && !$(e.target).closest('.etl-node-menu').length) {
					hideMenu();
				}
			});
			$(document).on('keydown', function (e) {
				if (e.key === 'Escape') {
					hideMenu();
				}
			});
			parent.on('scroll', hideMenu);
			$(window).on('resize blur', hideMenu);
		}

		return {install: install, run: run, onStatus: onStatus};
	})();

	window.EtlRowCounts = EtlRowCounts;
	window.EtlPreview = EtlPreview;

	// Después de SchemaCanvas.js, que crea window.etlApp en DOMContentLoaded
	document.addEventListener('DOMContentLoaded', function () {
		EtlPreview.install();
		var canvas = view();
		if (canvas && canvas.on) {
			// Al conectar o soltar una conexión, se vuelven a poner los números
			canvas.on('figure:add', function (emitter, event) {
				if (event && event.figure instanceof draw2d.Connection) {
					setTimeout(EtlRowCounts.refresh, 0);
				}
			});
		}
	});
})();
