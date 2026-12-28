/* =================================================================
   gvSIG Online — Catálogo de mapas base del formulario de capa externa

   Pinta las bases del catálogo (gvsigol_services.basemap_catalog) y, al
   elegir una, llama a opts.onPick(entry): es la plantilla la que rellena
   sus propios campos (tipo, URL, capa...), igual que si se hiciera a mano.
   Aquí solo se guarda el id en el campo oculto catalog_id y se vacía en
   cuanto el usuario cambia a mano un campo del servicio (opts.watch).

   Los datos del catálogo se tratan como texto (textContent), nunca HTML.
   ================================================================= */
(function (window) {
	'use strict';

	function el(tag, cls, text) {
		var node = document.createElement(tag);
		if (cls) { node.className = cls; }
		if (text !== undefined && text !== null) { node.textContent = String(text); }
		return node;
	}

	function init(opts) {
		var root = opts.root;
		if (!root || !opts.data || !opts.data.entries || !opts.data.entries.length) { return null; }
		// Textos traducidos en data-i18n-* (el navegador ya los decodifica; nada de HTML).
		var t = {};
		Object.keys(root.dataset).forEach(function (k) {
			if (k.indexOf('i18n') === 0 && k.length > 4) {
				t[k.charAt(4).toLowerCase() + k.slice(5)] = root.dataset[k];
			}
		});
		var entries = opts.data.entries;
		var categories = opts.data.categories || [];
		var catLabel = {};
		categories.forEach(function (c) { catLabel[c.id] = c.label; });

		var input = root.querySelector('input[name="catalog_id"]');
		var body = root.querySelector('.gol-bm__body');
		var filters = root.querySelector('.gol-bm__filters');
		var grid = root.querySelector('.gol-bm__grid');
		var toggle = root.querySelector('.gol-bm__toggle');
		var selBox = root.querySelector('.gol-bm__selected');
		var current = 'all';
		var selectedId = '';
		var applying = false;

		function renderFilters() {
			filters.textContent = '';
			var all = [{ id: 'all', label: t.all || 'All' }].concat(categories);
			all.forEach(function (c) {
				var b = el('button', 'gol-bm__chip', c.label);
				b.type = 'button';
				b.setAttribute('aria-pressed', c.id === current ? 'true' : 'false');
				b.addEventListener('click', function () { current = c.id; renderFilters(); renderGrid(); });
				filters.appendChild(b);
			});
		}

		function renderGrid() {
			grid.textContent = '';
			entries.forEach(function (e) {
				if (current !== 'all' && e.category !== current) { return; }
				var card = el('button', 'gol-bm__card');
				card.type = 'button';
				card.setAttribute('aria-pressed', e.id === selectedId ? 'true' : 'false');
				card.setAttribute('data-catalog-id', e.id);
				var img = el('img', 'gol-bm__thumb');
				img.alt = '';
				img.loading = 'lazy';
				if (e.thumbnail) { img.src = e.thumbnail; }
				card.appendChild(img);
				var meta = el('span', 'gol-bm__meta');
				meta.appendChild(el('span', 'gol-bm__name', e.name));
				meta.appendChild(el('span', 'gol-bm__provider', e.provider || ''));
				if (e.role === 'overlay') {
					meta.appendChild(el('span', 'gol-bm__badge gol-bm__badge--overlay', t.overlay || 'Overlay'));
				} else if (catLabel[e.category]) {
					meta.appendChild(el('span', 'gol-bm__badge', catLabel[e.category]));
				}
				card.appendChild(meta);
				card.addEventListener('click', function () { pick(e); });
				grid.appendChild(card);
			});
		}

		function renderSelected(entry, status, isError) {
			if (!entry) { selBox.hidden = true; selBox.textContent = ''; return; }
			selBox.textContent = '';
			var img = el('img', 'gol-bm__selected-thumb');
			img.alt = '';
			if (entry.thumbnail) { img.src = entry.thumbnail; }
			selBox.appendChild(img);
			var b = el('div', 'gol-bm__selected-body');
			b.appendChild(el('p', 'gol-bm__selected-name', entry.name));
			var line = [entry.provider, entry.license, entry.type].filter(Boolean).join(' · ');
			b.appendChild(el('p', 'gol-bm__selected-muted', line));
			if (entry.attribution) {
				b.appendChild(el('p', 'gol-bm__selected-muted', (t.attribution || 'Attribution') + ': ' + entry.attribution));
			}
			if (entry.max_zoom !== undefined && entry.max_zoom !== null) {
				b.appendChild(el('p', 'gol-bm__selected-muted', (t.maxZoom || 'Max zoom') + ': ' + entry.max_zoom));
			}
			if (entry.terms_url) {
				// Proveedor con condiciones de uso propias (Esri, CARTO): aviso con enlace
				var terms = el('p', 'gol-bm__terms', (t.terms || '') + ' ');
				var a = el('a', '', t.termsLink || 'Terms');
				a.href = entry.terms_url;
				a.target = '_blank';
				a.rel = 'noopener noreferrer';
				terms.appendChild(a);
				b.appendChild(terms);
			}
			var note = el('p', 'gol-bm__note', entry.role === 'overlay' ? (t.overlayHint || '') : '');
			note.hidden = entry.role !== 'overlay';
			b.appendChild(note);
			if (status) {
				var s = el('p', 'gol-bm__status' + (isError ? ' is-error' : ''), status);
				s.setAttribute('role', isError ? 'alert' : 'status');
				b.appendChild(s);
			}
			selBox.appendChild(b);
			var clear = el('button', 'gol-bm__clear', t.clear || 'Clear');
			clear.type = 'button';
			clear.addEventListener('click', function () { clearSelection(); });
			selBox.appendChild(clear);
			selBox.hidden = false;
		}

		function setSelected(id) {
			selectedId = id || '';
			if (input) { input.value = selectedId; }
			Array.prototype.forEach.call(grid.querySelectorAll('.gol-bm__card'), function (c) {
				c.setAttribute('aria-pressed', c.getAttribute('data-catalog-id') === selectedId ? 'true' : 'false');
			});
		}

		function clearSelection() {
			setSelected('');
			renderSelected(null);
			if (typeof opts.onClear === 'function') { opts.onClear(); }
		}

		var busy = false;

		function pick(entry) {
			if (busy) { return; }
			busy = true;
			// Respuesta inmediata: la conexión al servicio es síncrona (como el botón Conectar)
			// y mientras dura el navegador no repinta; se deja pintar primero el «Conectando...».
			setSelected(entry.id);
			renderSelected(entry, t.connecting || '', false);
			document.body.style.cursor = 'progress';
			window.setTimeout(function () {
				var result;
				applying = true;
				try {
					result = opts.onPick(entry, t) || { ok: true };
				} catch (err) {
					if (window.console) { window.console.error(err); }
					result = { ok: false, message: t.error || '' };
				} finally {
					applying = false;
					busy = false;
					document.body.style.cursor = '';
				}
				if (result.ok) {
					setSelected(entry.id);
					renderSelected(entry, result.message || '', false);
				} else {
					setSelected('');
					renderSelected(entry, result.message || t.error || '', true);
				}
			}, 50);
		}

		// Un cambio a mano en los campos del servicio deja de ser «la base del catálogo».
		// Delegado en document: el formulario hace unbind('change') sobre algunos campos.
		// jQuery se carga al final de la página (base.html): se resuelve aquí, no al cargar el fichero.
		var $ = window.jQuery;
		(opts.watch || []).forEach(function (sel) {
			$(document).on('change input', sel, function () {
				if (!applying && selectedId) {
					setSelected('');
					renderSelected(null);
				}
			});
		});

		if (toggle && body) {
			toggle.addEventListener('click', function () {
				var open = body.hidden;
				body.hidden = !open;
				toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
				toggle.textContent = open ? (t.hide || 'Hide') : (t.show || 'Show');
			});
		}

		renderFilters();
		renderGrid();

		// Formulario devuelto con un error: se mantiene la base que se había elegido.
		var initial = input && input.value;
		if (initial) {
			var found = entries.filter(function (e) { return e.id === initial; })[0];
			if (found) {
				setSelected(found.id);
				renderSelected(found, '', false);
			} else {
				setSelected('');
			}
		}
		return { clear: clearSelection };
	}

	window.golBasemapCatalog = { init: init };
})(window);
