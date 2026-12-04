/**
 * gvSIG Online.
 * Copyright (C) 2010-2017 SCOLAB.
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as
 * published by the Free Software Foundation, either version 3 of the
 * License, or (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU Affero General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with this program.  If not, see <http://www.gnu.org/licenses/>.
 */

/**
 * Símbolos predefinidos (carretera, ferrocarril, río, límite, zona inundable...).
 *
 * - El catálogo lo define el servidor (gvsigol_symbology/symbol_presets.py) y llega incrustado en
 *   la página como JSON (<script id="gol-symbol-presets">, etiqueta {% symbol_presets_json %}), ya
 *   traducido. Es el mismo que usa el editor del visor por la API (/symbology/api/v1/presets/).
 * - Cada predefinido es {id, category, name, symbolizers}; los simbolizadores vienen en el formato de
 *   las bibliotecas: ordenados por order, con order 0 = el de encima (como las filas del editor).
 *   Al aplicarlo sustituyen a los simbolizadores de la regla (la etiqueta se conserva) y se pueden
 *   editar como cualquier otro.
 * - Las miniaturas las genera el servidor (SymbolOptions.previewUrl) con el SLD que se publica.
 * - Si la página no trae el catálogo, forType devuelve [] y el botón «Predefinidos» no se muestra.
 */

var SymbolPresets = {};

SymbolPresets._data = undefined;

/** Catálogo completo {feature_type: {categories: [...], presets: [...]}} (o {} si no hay). */
SymbolPresets.data = function() {
	if (SymbolPresets._data === undefined) {
		SymbolPresets._data = {};
		var node = document.getElementById('gol-symbol-presets');
		if (node) {
			try {
				SymbolPresets._data = JSON.parse(node.textContent) || {};
			} catch (e) {
				console.warn('Symbol presets: invalid catalog', e);
			}
		}
	}
	return SymbolPresets._data;
};

SymbolPresets.forType = function(featureType) {
	var entry = SymbolPresets.data()[featureType];
	return (entry && entry.presets) || [];
};

SymbolPresets.categories = function(featureType) {
	var entry = SymbolPresets.data()[featureType];
	return (entry && entry.categories) || [];
};

SymbolPresets.find = function(featureType, id) {
	var list = SymbolPresets.forType(featureType);
	for (var i = 0; i < list.length; i++) {
		if (list[i].id === id) {
			return list[i];
		}
	}
	return null;
};

/**
 * Opciones de los simbolizadores de un predefinido, ordenadas por order (0 = el de encima, como las
 * filas del editor), con las opciones como texto (como llegan del servidor al cargar un estilo).
 */
SymbolPresets.definitions = function(preset) {
	var result = [];
	for (var i = 0; i < preset.symbolizers.length; i++) {
		var def = $.extend(true, {}, preset.symbolizers[i]);
		delete def.type;
		def.options = def.options ? JSON.stringify(def.options) : null;
		result.push(def);
	}
	result.sort(function(a, b) {
		return a.order - b.order;
	});
	return result;
};

/** Simbolizadores del editor de un predefinido, en orden de dibujo (para la miniatura). */
SymbolPresets.build = function(rule, featureType, preset) {
	var ctor = {PointSymbolizer: MarkSymbolizer, LineSymbolizer: LineSymbolizer, PolygonSymbolizer: PolygonSymbolizer}[featureType];
	return $.map(SymbolPresets.definitions(preset).reverse(), function(def) { return [new ctor(rule, def, rule.utils)]; });
};

function presetNormalize(text) {
	var s = String(text || '').toLowerCase();
	return s.normalize ? s.normalize('NFD').replace(/[̀-ͯ]/g, '') : s;
}

/** Galería de predefinidos para una regla (modal creado al vuelo), por categorías y con buscador. */
SymbolPresets.open = function(rule) {
	var featureType = rule.utils.getFeatureType();
	var list = SymbolPresets.forType(featureType);
	if (!list.length) {
		return;
	}
	var modal = $('#modal-symbol-presets');
	if (!modal.length) {
		$('body').append(
			'<div class="modal fade gol-sympreset-modal" id="modal-symbol-presets" tabindex="-1" role="dialog" aria-labelledby="modal-symbol-presets-title">' +
			'<div class="modal-dialog modal-lg" role="document"><div class="modal-content">' +
			'<div class="modal-header"><button type="button" class="close" data-dismiss="modal" aria-label="' + symoptEsc(gettext('Close')) + '">' +
			'<span aria-hidden="true">&times;</span></button><h4 class="modal-title" id="modal-symbol-presets-title">' + symoptT('Symbol presets') + '</h4></div>' +
			'<div class="modal-body"><p class="gol-symopt-hint">' + symoptT('Choose a preset to replace the symbolizers of the rule. The label is kept, and you can edit the symbolizers afterwards.') + '</p>' +
			'<div class="gol-sympreset-toolbar">' +
			'<input type="search" class="form-control input-sm gol-sympreset-search" data-testid="symbol-presets-search" placeholder="' +
				symoptEsc(symoptT('Search presets')) + '" aria-label="' + symoptEsc(symoptT('Search presets')) + '">' +
			'<div class="gol-sympreset-cats" role="group" aria-label="' + symoptEsc(symoptT('Categories')) + '"></div></div>' +
			'<div class="gol-sympreset-list"></div>' +
			'<p class="gol-sympreset-empty" hidden>' + symoptT('No presets match the search.') + '</p>' +
			'</div></div></div></div>');
		modal = $('#modal-symbol-presets');
	}
	var categories = SymbolPresets.categories(featureType);
	var previewUrl = rule.utils.getPreviewUrl();
	var listNode = modal.find('.gol-sympreset-list').empty();
	var catsNode = modal.find('.gol-sympreset-cats').empty();
	var search = modal.find('.gol-sympreset-search').val('');
	var current = '';

	catsNode.append('<button type="button" class="gol-sympreset-cat active" data-cat="" aria-pressed="true">' + symoptT('All') + '</button>');
	for (var c = 0; c < categories.length; c++) {
		var cat = categories[c];
		var items = $.grep(list, function(p) { return p.category === cat.id; });
		if (!items.length) {
			continue;
		}
		catsNode.append('<button type="button" class="gol-sympreset-cat" data-cat="' + symoptEsc(cat.id) + '" aria-pressed="false">' +
			symoptEsc(cat.name) + '</button>');
		var section = $('<section class="gol-sympreset-section" data-cat="' + symoptEsc(cat.id) + '">' +
			'<h5 class="gol-sympreset-heading">' + symoptEsc(cat.name) + '</h5><div class="gol-sympreset-grid"></div></section>');
		var grid = section.find('.gol-sympreset-grid');
		for (var i = 0; i < items.length; i++) {
			var preset = items[i];
			var thumb = SymbolOptions.previewUrl(previewUrl, SymbolPresets.build(rule, featureType, preset), 120, 60);
			grid.append('<button type="button" class="gol-sympreset-card" data-preset="' + symoptEsc(preset.id) + '"' +
				' data-testid="symbol-preset" data-search="' + symoptEsc(presetNormalize(preset.name + ' ' + cat.name)) + '">' +
				'<span class="gol-sympreset-thumb"><img src="' + symoptEsc(thumb) + '" alt="" loading="lazy"></span>' +
				'<span class="gol-sympreset-name">' + symoptEsc(preset.name) + '</span></button>');
		}
		listNode.append(section);
	}

	function filter() {
		var q = presetNormalize(search.val()).trim();
		var shown = 0;
		listNode.find('.gol-sympreset-section').each(function() {
			var section = $(this);
			var inCat = !current || section.attr('data-cat') === current;
			var visible = 0;
			section.find('.gol-sympreset-card').each(function() {
				var ok = inCat && (!q || this.getAttribute('data-search').indexOf(q) !== -1);
				this.hidden = !ok;
				visible += ok ? 1 : 0;
			});
			section.prop('hidden', !visible);
			shown += visible;
		});
		modal.find('.gol-sympreset-empty').prop('hidden', shown > 0);
	}

	search.off('input.sympreset').on('input.sympreset', filter);
	catsNode.off('click.sympreset').on('click.sympreset', '.gol-sympreset-cat', function() {
		current = this.getAttribute('data-cat');
		catsNode.find('.gol-sympreset-cat').removeClass('active').attr('aria-pressed', 'false');
		$(this).addClass('active').attr('aria-pressed', 'true');
		filter();
	});
	listNode.off('click.sympreset').on('click.sympreset', '.gol-sympreset-card', function() {
		var preset = SymbolPresets.find(featureType, this.getAttribute('data-preset'));
		modal.modal('hide');
		if (preset) {
			rule.applyPreset(preset);
		}
	});
	filter();
	modal.off('shown.bs.modal.sympreset').on('shown.bs.modal.sympreset', function() {
		search.trigger('focus');
	});
	modal.modal('show');
};
