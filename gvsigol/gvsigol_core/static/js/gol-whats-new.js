/*
 * Novedades de la versión en la administración (ver gvsigol_core/whats_new.py).
 *
 * Al cargar una página pregunta a la API (side=admin) y, si hay novedades destacadas sin ver, abre la
 * ventana (_gol_whats_new.html). Al cerrarla, de cualquier forma, las novedades de la administración
 * cuentan como vistas. El enlace «Novedades» del pie (#gol-wn-open) la vuelve a abrir con todas.
 * Una vez comprobado en la sesión del navegador, no se vuelve a preguntar en cada página.
 */
(function () {
	'use strict';

	var root = document.getElementById('gol-wn');
	if (!root || !window.fetch || !window.jQuery) { return; }
	var $root = window.jQuery(root);
	var d = root.dataset;
	var CHECKED_KEY = 'gol.whatsnew.checked:' + (d.version || '');

	function q(role) { return root.querySelector('[data-role="' + role + '"]'); }

	function csrfToken() {
		var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
		return match ? decodeURIComponent(match[1]) : '';
	}

	function remember() {
		try { sessionStorage.setItem(CHECKED_KEY, '1'); } catch (e) { /* modo privado */ }
	}

	function alreadyChecked() {
		try { return sessionStorage.getItem(CHECKED_KEY) === '1'; } catch (e) { return false; }
	}

	function load() {
		var lang = document.documentElement.getAttribute('lang') || '';
		return fetch(d.api + '?side=admin' + (lang ? '&lang=' + encodeURIComponent(lang) : ''), {
			credentials: 'same-origin',
			headers: { 'Accept': 'application/json' }
		}).then(function (r) { return r.ok ? r.json() : null; });
	}

	function markSeen(ids) {
		if (!ids.length) { return; }
		fetch(d.seen, {
			method: 'POST',
			credentials: 'same-origin',
			headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
			body: JSON.stringify({ ids: ids })
		}).catch(function () { /* se volverá a ofrecer en otra sesión */ });
	}

	var state = { items: [], index: 0, toMark: [] };

	function show(i) {
		var items = state.items;
		state.index = Math.max(0, Math.min(i, items.length - 1));
		var item = items[state.index];
		var last = state.index === items.length - 1;

		q('count').textContent = items.length > 1 ?
			d.countTpl.replace('{n}', state.index + 1).replace('{total}', items.length) : '';
		q('count').hidden = items.length < 2;

		var figure = q('figure'), img = q('image');
		if (item.image_url) {
			img.src = item.image_url;
			figure.hidden = false;
		} else {
			img.removeAttribute('src');
			figure.hidden = true;
		}
		q('item-title').textContent = item.title;
		// Entrada suave de cada novedad: se reinicia la animación quitando y poniendo la clase
		var slide = q('slide');
		slide.classList.remove('gol-wn__slide--in');
		void slide.offsetWidth;
		slide.classList.add('gol-wn__slide--in');
		q('text').innerHTML = item.html;            // HTML saneado en el servidor (nh3)
		var manual = q('manual');
		manual.hidden = !item.manual_url;
		if (item.manual_url) { manual.href = item.manual_url; }

		var buttons = q('index-list').querySelectorAll('button');
		for (var b = 0; b < buttons.length; b++) {
			buttons[b].setAttribute('aria-current', b === state.index ? 'true' : 'false');
		}
		q('prev').disabled = state.index === 0;
		q('prev').hidden = items.length < 2;
		q('next').textContent = last ? d.done : d.next;
	}

	function buildIndex() {
		var list = q('index-list');
		list.innerHTML = '';
		state.items.forEach(function (item, i) {
			var btn = document.createElement('button');
			btn.type = 'button';
			btn.className = 'gol-wn__index-btn';
			btn.textContent = item.title;
			btn.setAttribute('data-testid', 'whatsnew-index-item');
			btn.addEventListener('click', function () { show(i); });
			list.appendChild(btn);
		});
		q('index').hidden = state.items.length < 2;
	}

	// all=false: solo las destacadas sin ver (al entrar). all=true: todas las destacadas (enlace del pie)
	function open(data, all) {
		if (!data || !data.enabled) { return false; }
		var items = data.items.filter(function (i) { return i.featured && (all || !i.seen); });
		if (!items.length) { return false; }
		state.items = items;
		state.toMark = data.items.filter(function (i) { return !i.seen; }).map(function (i) { return i.id; });
		root.querySelector('#gol-wn-title').textContent = d.titleTpl.replace('{release}', data.release);
		q('release').textContent = data.release;
		var history = q('history');
		history.hidden = !data.history_url;
		if (data.history_url) { history.href = data.history_url; }
		buildIndex();
		show(0);
		$root.modal('show');
		return true;
	}

	q('prev').addEventListener('click', function () { show(state.index - 1); });
	q('next').addEventListener('click', function () {
		if (state.index >= state.items.length - 1) { $root.modal('hide'); } else { show(state.index + 1); }
	});
	root.addEventListener('keydown', function (e) {
		if (e.target && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) { return; }
		if (e.key === 'ArrowRight') { show(state.index + 1); } else if (e.key === 'ArrowLeft') { show(state.index - 1); }
	});
	$root.on('shown.bs.modal', function () { q('next').focus(); });
	$root.on('hidden.bs.modal', function () {
		markSeen(state.toMark);
		state.toMark = [];
		remember();
	});

	var opener = document.getElementById('gol-wn-open');
	if (opener) {
		opener.addEventListener('click', function (e) {
			e.preventDefault();
			load().then(function (data) {
				if (!open(data, true) && data && data.history_url) { window.location.href = data.history_url; }
			}).catch(function () {});
		});
	}

	if (!alreadyChecked()) {
		load().then(function (data) {
			if (!open(data, false)) { remember(); }
		}).catch(function () { /* sin novedades si la API no responde */ });
	}
})();
