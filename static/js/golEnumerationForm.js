/*
 * gvSIG Online — Formulario de enumeraciones (enumeration_add.html y enumeration_update.html).
 *
 * Contrato con las vistas (no cambia): cada elemento va en un campo item-content-<id> y,
 * con orden manual, toc_value lleva {id: {id, name, order}} con el orden de la lista.
 * Los elementos existentes usan su id de la base de datos; los nuevos, ids «n0», «n1»…
 * para que nunca coincidan con uno existente (antes se pisaban en toc_value).
 * Si este script no llega a ejecutarse, toc_value queda vacío y la vista recoge los
 * elementos de los campos item-content-*, así que no se pierde nada.
 */
(function ($) {
	'use strict';

	$(function () {
		var $form = $('#enumeration-form');
		if (!$form.length) {
			return;
		}
		var $root = $form.find('.gol-enum');
		var $list = $('#enumeration-items-list');
		var $count = $('#enumeration-items-count');
		var $empty = $('#enumeration-items-empty');
		var $newItem = $('#enumeration-new-item');
		var $newItemHint = $('#enumeration-new-item-hint');
		var template = document.getElementById('enumeration-item-template');
		var manualValue = $root.attr('data-manual');
		var newCount = 0;

		function isManual() {
			return $form.find('input[name="order_type"]:checked').val() === manualValue;
		}

		function refresh() {
			var n = $list.children('.gol-enum-item').length;
			$count.text(n);
			$empty.prop('hidden', n > 0);
			$root.toggleClass('is-alpha', !isManual());
			$list.sortable('option', 'disabled', !isManual());
		}

		function addItem(value) {
			var id = 'n' + newCount++;
			var node = template.content.firstElementChild.cloneNode(true);
			var input = node.querySelector('input');
			node.setAttribute('data-itemid', id);
			input.name = 'item-content-' + id;
			input.id = 'item-content-' + id;
			input.value = value;
			$list.append(node);
			refresh();
			return input;
		}

		// La propia ayuda («no pueden contener punto y coma») se pone en rojo
		function showNewItemError(show) {
			$newItemHint.toggleClass('gol-enum-add-error', show);
			$newItem.attr('aria-invalid', show ? 'true' : null);
		}

		function addFromInput() {
			var value = $.trim($newItem.val());
			if (value.indexOf(';') !== -1) {
				showNewItemError(true);
				$newItem.trigger('focus');
				return;
			}
			showNewItemError(false);
			if (value) {
				addItem(value);
				$newItem.val('').trigger('focus');
			} else {
				// Sin texto: fila vacía para escribir en ella, como hacía el botón antes
				addItem('').focus();
			}
		}

		$list.sortable({
			items: '> .gol-enum-item',
			handle: '.gol-enum-item__handle',
			placeholder: 'gol-enum-item--placeholder',
			forcePlaceholderSize: true,
			axis: 'y',
			tolerance: 'pointer'
		});

		$('#add-item-button').on('click', function (e) {
			e.preventDefault();
			addFromInput();
		});

		$newItem.on('keydown', function (e) {
			if (e.key === 'Enter') {
				e.preventDefault();
				addFromInput();
			}
		}).on('input', function () {
			showNewItemError(false);
		});

		// Enter en un elemento no envía el formulario: lleva al campo «nuevo elemento»
		$list.on('keydown', '.gol-enum-item input', function (e) {
			if (e.key === 'Enter') {
				e.preventDefault();
				$newItem.trigger('focus');
			}
		});

		$list.on('click', '.gol-enum-item__del', function (e) {
			e.preventDefault();
			var $item = $(this).closest('.gol-enum-item');
			var $next = $item.next('.gol-enum-item');
			if (!$next.length) {
				$next = $item.prev('.gol-enum-item');
			}
			$item.remove();
			refresh();
			// El foco no se pierde al borrar con el teclado
			($next.length ? $next.find('.gol-enum-item__del') : $newItem).trigger('focus');
		});

		$form.on('change', 'input[name="order_type"]', refresh);

		$form.on('submit', function () {
			if (!isManual()) {
				$('#toc_value').val('{}');
				return;
			}
			var toc = {};
			$list.children('.gol-enum-item').each(function (i) {
				var itemId = $(this).attr('data-itemid');
				toc[itemId] = {
					id: itemId,
					name: $.trim($(this).find('input[name^="item-content-"]').val() || ''),
					order: i
				};
			});
			$('#toc_value').val(JSON.stringify(toc));
		});

		refresh();
	});
})(jQuery);
