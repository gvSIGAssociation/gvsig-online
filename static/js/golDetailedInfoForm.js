/*
 * gvSIG Online — Información detallada de una capa (layer_detailed_info_fields.html), en
 * layer_add, layer_create y layer_update.
 *
 * Contrato con las vistas (gvsigol_services.detailed_info.from_post): el campo oculto
 * detailed_info lleva la ficha en JSON ({mode, description, source, license, updated, frequency,
 * contact, url, fields: [{name, description, show}]}). Con modo «guided» la vista genera el HTML
 * a partir de la ficha; con «html» guarda el del editor (limpio). Si este script no se ejecuta,
 * detailed_info va vacío y la vista se comporta como antes.
 *
 * La vista previa imita detailed_info.render_html (mismo marcado y mismas reglas).
 * El asistente de IA (opcional, lo aporta un plugin: gvsigol_core.ai_assist.LAYER_DESCRIPTION) solo
 * rellena la descripción y los campos: no guarda nada hasta que el usuario pulsa Guardar.
 */
(function () {
	'use strict';

	var URL_RE = /(https?:\/\/[^\s<>"']+)/g;
	var EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
	var DANGEROUS_RE = /<\s*(script|object|embed|base|meta)\b|\son[a-z]+\s*=|javascript:|vbscript:|data:text\/html|srcdoc\s*=/i;

	function esc(value) {
		return String(value == null ? '' : value)
			.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
			.replace(/"/g, '&quot;').replace(/'/g, '&#x27;');
	}

	function linkify(escaped) {
		return escaped.replace(URL_RE, function (url) {
			var trail = '';
			var m = url.match(/[.,;:!?)]+$/);
			if (m) {
				trail = m[0];
				url = url.slice(0, -trail.length);
			}
			return '<a href="' + url + '" target="_blank" rel="noopener noreferrer">' + url + '</a>' + trail;
		});
	}

	function descriptionHtml(text) {
		text = String(text || '').replace(/\r\n?/g, '\n').trim();
		if (!text) {
			return '';
		}
		return text.split(/\n\s*\n/).map(function (p) {
			return '<p>' + linkify(esc(p.trim())).replace(/\n/g, '<br>') + '</p>';
		}).join('\n');
	}

	function formatDate(value) {
		var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || '');
		if (!m) {
			return '';
		}
		try {
			return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
				.toLocaleDateString(document.documentElement.lang || undefined);
		} catch (e) {
			return value;
		}
	}

	/* HTML sin scripts para la vista previa del modo HTML (DOMParser no ejecuta nada) */
	function safePreviewHtml(html) {
		var doc = new DOMParser().parseFromString('<div>' + (html || '') + '</div>', 'text/html');
		var root = doc.body.firstChild;
		if (!root) {
			return '';
		}
		var bad = root.querySelectorAll('script,object,embed,base,meta,iframe,link,style,form');
		for (var i = 0; i < bad.length; i++) {
			bad[i].parentNode.removeChild(bad[i]);
		}
		var all = root.querySelectorAll('*');
		for (var j = 0; j < all.length; j++) {
			var attrs = all[j].attributes;
			for (var k = attrs.length - 1; k >= 0; k--) {
				var name = attrs[k].name.toLowerCase();
				var val = String(attrs[k].value || '').replace(/\s+/g, '').toLowerCase();
				if (name.indexOf('on') === 0 || name === 'srcdoc' ||
					((name === 'href' || name === 'src' || name === 'action' || name === 'xlink:href') &&
					 (val.indexOf('javascript:') === 0 || val.indexOf('vbscript:') === 0 || val.indexOf('data:text/html') === 0))) {
					all[j].removeAttribute(attrs[k].name);
				}
			}
		}
		return root.innerHTML;
	}

	function init() {
		var root = document.getElementById('detailed-info-form');
		if (!root) {
			return;
		}
		var form = root.closest('form');
		var hidden = document.getElementById('detailed_info');
		var enabled = document.getElementById('detailed_info_enabled');
		var preview = document.getElementById('detailed-info-preview');
		var tbody = document.getElementById('detailed-info-fields');
		var htmlArea = document.getElementById('detailed_info_html');
		var i18n = {};
		var initial = {};
		try {
			i18n = JSON.parse(document.getElementById('detailed-info-i18n').textContent);
		} catch (e) { /* textos en inglés por defecto */ }
		try {
			initial = JSON.parse(document.getElementById('detailed-info-initial').textContent) || {};
		} catch (e) {
			return; // sin datos iniciales, el formulario funciona como antes (solo HTML)
		}

		var inputs = {
			description: document.getElementById('detailed-info-description'),
			source: document.getElementById('detailed-info-source'),
			license: document.getElementById('detailed-info-license'),
			updated: document.getElementById('detailed-info-updated'),
			frequency: document.getElementById('detailed-info-frequency'),
			contact: document.getElementById('detailed-info-contact'),
			url: document.getElementById('detailed-info-url')
		};
		var mode = initial.mode === 'html' ? 'html' : 'guided';
		var fields = (initial.fields || []).map(function (f) {
			return { name: f.name, title: f.title || f.name, description: f.description || '', show: f.show !== false };
		});

		// Editor HTML (CodeMirror, como antes)
		var editor = null;
		if (window.CodeMirror && htmlArea) {
			editor = window.CodeMirror.fromTextArea(htmlArea, {
				mode: 'text/html',
				extraKeys: { 'Ctrl-Space': 'autocomplete' },
				autoRefresh: true,
				theme: 'xq-dark',
				lineNumbers: true
			});
			window.detailedInfoCodeMirror = editor;
			editor.on('change', function () { update(); });
		} else if (htmlArea) {
			htmlArea.addEventListener('input', function () { update(); });
		}

		function htmlValue() {
			return editor ? editor.getValue() : (htmlArea ? htmlArea.value : '');
		}

		function readInputs() {
			var data = { v: 1, mode: mode, fields: [] };
			Object.keys(inputs).forEach(function (key) {
				data[key] = inputs[key] ? String(inputs[key].value || '').trim() : '';
			});
			data.fields = fields.map(function (f) {
				return { name: f.name, description: f.description.trim(), show: f.show };
			});
			return data;
		}

		function writeInputs(data) {
			Object.keys(inputs).forEach(function (key) {
				if (inputs[key]) {
					inputs[key].value = data[key] || '';
				}
			});
		}

		function guidedHasContent(data) {
			if (data.description || data.source || data.license || data.updated || data.frequency || data.contact || data.url) {
				return true;
			}
			// Igual que detailed_info.guided_has_content: un campo solo cuenta si tiene descripción
			return fields.some(function (f) { return f.show && f.description.trim(); });
		}

		function renderGuided(data) {
			var parts = ['<div class="gol-detailed-info">'];
			var desc = descriptionHtml(data.description);
			if (desc) {
				parts.push(desc);
			}
			var rows = [];
			if (data.source) { rows.push([i18n.source || 'Source', esc(data.source)]); }
			if (data.license) { rows.push([i18n.license || 'License', esc(data.license)]); }
			var freq = '';
			if (data.frequency && inputs.frequency) {
				var opt = inputs.frequency.options[inputs.frequency.selectedIndex];
				freq = opt ? opt.text : '';
			}
			var upd = [formatDate(data.updated), freq].filter(Boolean).map(esc).join(' · ');
			if (upd) { rows.push([i18n.updated || 'Updated', upd]); }
			if (data.contact) {
				rows.push([i18n.contact || 'Contact', EMAIL_RE.test(data.contact)
					? '<a href="mailto:' + esc(data.contact) + '">' + esc(data.contact) + '</a>' : esc(data.contact)]);
			}
			if (/^https?:\/\/\S+$/i.test(data.url)) {
				rows.push([i18n.more || 'More information',
					'<a href="' + esc(data.url) + '" target="_blank" rel="noopener noreferrer">' + esc(data.url) + '</a>']);
			}
			if (rows.length) {
				parts.push('<dl class="gol-detailed-info__meta">');
				rows.forEach(function (r) { parts.push('<dt>' + esc(r[0]) + '</dt><dd>' + r[1] + '</dd>'); });
				parts.push('</dl>');
			}
			var shown = fields.filter(function (f) { return f.show; });
			if (shown.length) {
				parts.push('<h3>' + esc(i18n.fields || 'Fields') + '</h3>');
				parts.push('<dl class="gol-detailed-info__fields">');
				shown.forEach(function (f) {
					parts.push('<dt>' + esc(f.title) + '</dt>');
					if (f.description.trim()) {
						parts.push('<dd>' + esc(f.description.trim()) + '</dd>');
					}
				});
				parts.push('</dl>');
			}
			parts.push('</div>');
			return parts.join('\n');
		}

		function note(text) {
			return '<p class="gol-di__note">' + esc(text) + '</p>';
		}

		function update() {
			var data = readInputs();
			if (hidden) {
				hidden.value = JSON.stringify(data);
			}
			if (!preview) {
				return;
			}
			var body;
			if (mode === 'guided') {
				body = guidedHasContent(data) ? renderGuided(data) : note(i18n.empty || '');
			} else {
				var html = htmlValue();
				body = html.trim() ? safePreviewHtml(html) : note(i18n.empty || '');
				if (DANGEROUS_RE.test(html)) {
					body = note(i18n.html_preview || '') + body;
				}
			}
			if (enabled && !enabled.checked) {
				body = note(i18n.disabled || '') + '<div class="gol-di__dim">' + body + '</div>';
			}
			preview.innerHTML = body;
		}

		function setMode(next) {
			mode = next === 'html' ? 'html' : 'guided';
			root.setAttribute('data-mode', mode);
			var buttons = root.querySelectorAll('.gol-di__mode');
			for (var i = 0; i < buttons.length; i++) {
				var active = buttons[i].getAttribute('data-mode') === mode;
				buttons[i].classList.toggle('is-active', active);
				buttons[i].setAttribute('aria-pressed', active ? 'true' : 'false');
			}
			if (mode === 'html' && editor) {
				setTimeout(function () { editor.refresh(); }, 0);
			}
			update();
		}

		// Textos propuestos por la IA: se marcan hasta que el usuario los cambia
		function mark(input) {
			input.classList.add('is-suggested');
			input.title = i18n.ai_suggested || '';
		}
		function unmark(input) {
			input.classList.remove('is-suggested');
			input.removeAttribute('title');
		}

		function renderFields() {
			if (!tbody) {
				return;
			}
			tbody.innerHTML = '';
			fields.forEach(function (f, idx) {
				var tr = document.createElement('tr');
				tr.innerHTML =
					'<td class="gol-di__fname"><code>' + esc(f.name) + '</code></td>' +
					'<td>' + esc(f.title) + '</td>' +
					'<td><input type="text" class="form-control input-sm" maxlength="500" data-idx="' + idx + '" data-role="description"' +
					' aria-label="' + esc((i18n.field_description || '%s').replace('%s', f.title)) + '" value="' + esc(f.description) + '"></td>' +
					'<td class="gol-di__show"><input type="checkbox" data-idx="' + idx + '" data-role="show"' +
					' aria-label="' + esc((i18n.show_field || '%s').replace('%s', f.title)) + '"' + (f.show ? ' checked' : '') + '></td>';
				if (f.suggested) {
					mark(tr.querySelector('[data-role="description"]'));
				}
				tbody.appendChild(tr);
			});
		}

		if (tbody) {
			tbody.addEventListener('input', function (e) {
				var idx = e.target.getAttribute('data-idx');
				if (idx !== null && e.target.getAttribute('data-role') === 'description') {
					fields[Number(idx)].description = e.target.value;
					fields[Number(idx)].suggested = false;
					unmark(e.target);
					update();
				}
			});
			tbody.addEventListener('change', function (e) {
				var idx = e.target.getAttribute('data-idx');
				if (idx !== null && e.target.getAttribute('data-role') === 'show') {
					fields[Number(idx)].show = e.target.checked;
					update();
				}
			});
		}

		Object.keys(inputs).forEach(function (key) {
			if (inputs[key]) {
				inputs[key].addEventListener('input', update);
				inputs[key].addEventListener('change', update);
			}
		});
		if (enabled) {
			enabled.addEventListener('change', update);
		}
		root.querySelectorAll('.gol-di__mode').forEach(function (btn) {
			btn.addEventListener('click', function () { setMode(btn.getAttribute('data-mode')); });
		});

		var copy = document.getElementById('detailed-info-copy-abstract');
		if (copy) {
			copy.addEventListener('click', function () {
				// El resumen del formulario (si está) manda sobre el guardado
				var field = form ? form.querySelector('[name="md-abstract"]') : null;
				var text = String((field && field.value) || copy.getAttribute('data-abstract') || '').trim();
				if (!text) {
					return;
				}
				var current = inputs.description.value.trim();
				inputs.description.value = current ? current + '\n\n' + text : text;
				inputs.description.focus();
				update();
			});
		}

		// Las pestañas ocultas no dejan que CodeMirror mida: refrescar al mostrarlas
		if (window.jQuery) {
			window.jQuery('a[data-toggle="tab"]').on('shown.bs.tab', function () {
				if (editor) { editor.refresh(); }
			});
			// Los formularios se envían con jQuery .submit(): enganchar también así
			if (form) {
				window.jQuery(form).on('submit', update);
			}
		}
		if (form) {
			form.addEventListener('submit', update);
		}

		writeInputs(initial);
		renderFields();
		setMode(mode);

		initAi();

		function initAi() {
			var bar = document.getElementById('detailed-info-ai');
			var $ = window.jQuery;
			if (!bar || !$) {
				return;
			}
			var btn = document.getElementById('detailed-info-ai-btn');
			var overwrite = document.getElementById('detailed-info-ai-overwrite');
			var status = document.getElementById('detailed-info-ai-status');
			var idle = btn.innerHTML;

			function setStatus(text, isError) {
				status.textContent = text || '';
				status.classList.toggle('is-error', !!isError);
			}
			inputs.description.addEventListener('input', function () { unmark(inputs.description); });

			btn.addEventListener('click', function () {
				var replace = overwrite.checked;
				var draft = inputs.description.value.trim();
				var wantDescription = replace || !draft;
				var wanted = fields.filter(function (f) { return f.show && (replace || !f.description.trim()); })
					.map(function (f) { return f.name; });
				if (!wantDescription && !wanted.length) {
					setStatus(i18n.ai_full);
					return;
				}
				// Lo que el usuario escriba mientras espera no se pisa, aunque haya pedido reemplazar
				var before = {};
				fields.forEach(function (f) { before[f.name] = f.description; });
				var token = form ? form.querySelector('[name="csrfmiddlewaretoken"]') : null;
				btn.disabled = true;
				btn.innerHTML = '<i class="fa fa-spinner fa-spin" aria-hidden="true"></i> <span>' + esc(i18n.ai_busy) + '</span>';
				setStatus('');
				$.ajax({
					type: 'POST',
					url: bar.getAttribute('data-url'),
					contentType: 'application/json',
					data: JSON.stringify({ description: wantDescription, fields: wanted, draft: draft }),
					dataType: 'json',
					timeout: 120000,
					headers: { 'X-CSRFToken': token ? token.value : '' }
				}).done(function (response) {
					var texts = (response && response.fields) || {};
					var count = 0;
					if (wantDescription && response && response.description &&
						inputs.description.value.trim() === draft && response.description !== draft) {
						inputs.description.value = response.description;
						mark(inputs.description);
						count++;
					}
					fields.forEach(function (f) {
						var text = wanted.indexOf(f.name) >= 0 && Object.prototype.hasOwnProperty.call(texts, f.name)
							? String(texts[f.name] || '') : '';
						if (text && f.description === before[f.name] && text !== f.description) {
							f.description = text;
							f.suggested = true;
							count++;
						}
					});
					renderFields();
					update();
					setStatus(count ? String(i18n.ai_done || '').replace('{count}', count) : i18n.ai_none);
				}).fail(function (xhr, textStatus) {
					var text = i18n.ai_error;
					if (textStatus !== 'timeout' && xhr.responseJSON && xhr.responseJSON.error) {
						text = xhr.responseJSON.error;
					} else if (xhr.status === 401 || xhr.status === 403) {
						text = i18n.ai_session;
					}
					setStatus(text, true);
				}).always(function () {
					btn.disabled = false;
					btn.innerHTML = idle;
				});
			});
		}
	}

	if (document.readyState === 'loading') {
		document.addEventListener('DOMContentLoaded', init);
	} else {
		init();
	}
})();
