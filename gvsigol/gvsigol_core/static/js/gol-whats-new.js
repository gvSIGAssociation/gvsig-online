/*
 * Novedades de la versión en la administración (ver gvsigol_core/whats_new.py).
 *
 * Al cargar una página pregunta a la API (side=admin) y, si hay novedades destacadas sin ver, abre la
 * ventana (_gol_whats_new.html): las destacadas de una en una y, como último paso, la lista de las no
 * destacadas de la versión («Y además en la 4.5»). Al cerrarla, de cualquier forma, las novedades de la administración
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

	var state = { items: [], others: [], release: '', index: 0, toMark: [] };

	// Pasos: cada destacada y, si hay no destacadas, uno más con la lista
	function steps() { return state.items.length + (state.others.length ? 1 : 0); }

	function el(tag, cls, text) {
		var node = document.createElement(tag);
		if (cls) { node.className = cls; }
		if (text) { node.textContent = text; }
		return node;
	}

	function buildOthers() {
		var list = q('others');
		list.innerHTML = '';
		state.others.forEach(function (item) {
			var li = el('li', 'gol-wn__other');
			li.setAttribute('data-id', item.id);
			li.appendChild(el('h4', 'gol-wn__other-title', item.title));
			var text = el('div', 'gol-wn__other-text');
			text.innerHTML = item.html || '';          // HTML saneado en el servidor (nh3)
			li.appendChild(text);
			if (item.manual_url) {
				var a = el('a', 'gol-wn__other-manual', list.getAttribute('data-manual'));
				a.href = item.manual_url;
				a.target = '_blank';
				a.rel = 'noopener';
				li.appendChild(a);
			}
			list.appendChild(li);
		});
	}

	function show(i) {
		var items = state.items, total = steps();
		state.index = Math.max(0, Math.min(i, total - 1));
		var onOthers = state.index === items.length;
		var item = onOthers ? null : items[state.index];
		var last = state.index === total - 1;

		q('count').textContent = total > 1 ?
			d.countTpl.replace('{n}', state.index + 1).replace('{total}', total) : '';
		q('count').hidden = total < 2;

		var slide = q('slide');
		slide.setAttribute('data-id', onOthers ? 'others' : item.id);
		q('others').hidden = !onOthers;
		q('text').hidden = onOthers;
		var figure = q('figure'), img = q('image');
		if (onOthers) {
			img.removeAttribute('src');
			figure.hidden = true;
			q('item-title').textContent = d.othersTpl.replace('{release}', state.release);
			q('manual').hidden = true;
			q('others').scrollTop = 0;
		} else if (item.image_url) {
			img.src = item.image_url;
			figure.hidden = false;
		} else {
			img.removeAttribute('src');
			figure.hidden = true;
		}
		if (!onOthers) {
			q('item-title').textContent = item.title;
			q('text').innerHTML = item.html;            // HTML saneado en el servidor (nh3)
			var manual = q('manual');
			manual.hidden = !item.manual_url;
			if (item.manual_url) { manual.href = item.manual_url; }
		}
		// Entrada suave de cada paso: se reinicia la animación quitando y poniendo la clase
		slide.classList.remove('gol-wn__slide--in');
		void slide.offsetWidth;
		slide.classList.add('gol-wn__slide--in');

		var buttons = q('index-list').querySelectorAll('button');
		for (var b = 0; b < buttons.length; b++) {
			buttons[b].setAttribute('aria-current', b === state.index ? 'true' : 'false');
		}
		q('prev').disabled = state.index === 0;
		q('prev').hidden = total < 2;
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
		if (state.others.length) {
			var more = document.createElement('button');
			more.type = 'button';
			more.className = 'gol-wn__index-btn gol-wn__index-btn--others';
			more.textContent = d.othersIndex + ' (' + state.others.length + ')';
			more.setAttribute('data-testid', 'whatsnew-index-others');
			more.addEventListener('click', function () { show(state.items.length); });
			list.appendChild(more);
		}
		q('index').hidden = steps() < 2;
	}

	// all=false: solo las destacadas sin ver (al entrar). all=true: todas las destacadas (enlace del pie)
	function open(data, all) {
		if (!data || !data.enabled) { return false; }
		var items = data.items.filter(function (i) { return i.featured && (all || !i.seen); });
		if (!items.length) { return false; }
		state.items = items;
		state.others = data.items.filter(function (i) { return !i.featured; });
		state.release = data.release;
		state.toMark = data.items.filter(function (i) { return !i.seen; }).map(function (i) { return i.id; });
		root.querySelector('#gol-wn-title').textContent = d.titleTpl.replace('{release}', data.release);
		q('release').textContent = data.release;
		var history = q('history');
		history.hidden = !data.history_url;
		if (data.history_url) { history.href = data.history_url; }
		buildIndex();
		buildOthers();
		show(0);
		$root.modal('show');
		return true;
	}

	q('prev').addEventListener('click', function () { show(state.index - 1); });
	q('next').addEventListener('click', function () {
		if (state.index >= steps() - 1) { $root.modal('hide'); } else { show(state.index + 1); }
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
