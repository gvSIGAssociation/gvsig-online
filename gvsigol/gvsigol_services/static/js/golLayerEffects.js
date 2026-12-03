/* =================================================================
   gvSIG Online — Efectos de presentación de una capa externa

   Vista previa en vivo de templates/layer_effects_fields.html. El filtro es el mismo que
   aplica el visor 2D (@scolab/common, project/layerEffects.js): si se cambia uno, el otro.
   Sin jQuery: se ejecuta al cargar el fichero, con el formulario ya pintado.
   ================================================================= */
(function () {
	'use strict';

	var root = document.getElementById('layer-effects');
	if (!root) { return; }
	var img = document.getElementById('layer-effects-preview');
	var reset = document.getElementById('layer-effects-reset');

	function num(id, def) {
		var el = document.getElementById(id);
		var v = el ? parseFloat(el.value) : NaN;
		return isNaN(v) ? def : v;
	}

	function cssFilter(fx) {
		var parts = [];
		if (fx.night) { parts.push('invert(0.92)', 'hue-rotate(180deg)'); }
		if (fx.grayscale) { parts.push('grayscale(' + fx.grayscale + '%)'); }
		if (fx.brightness !== 100) { parts.push('brightness(' + fx.brightness + '%)'); }
		if (fx.contrast !== 100) { parts.push('contrast(' + fx.contrast + '%)'); }
		if (fx.saturate !== 100) { parts.push('saturate(' + fx.saturate + '%)'); }
		if (fx.opacity !== 100) { parts.push('opacity(' + fx.opacity + '%)'); }
		return parts.length ? parts.join(' ') : 'none';
	}

	function read() {
		var night = document.getElementById('effect_night');
		var blend = document.getElementById('effect_blend');
		return {
			grayscale: num('effect_grayscale', 0),
			brightness: num('effect_brightness', 100),
			contrast: num('effect_contrast', 100),
			saturate: num('effect_saturate', 100),
			opacity: num('effect_opacity', 100),
			blend: blend ? blend.value : 'normal',
			night: !!(night && night.checked)
		};
	}

	function update() {
		Array.prototype.forEach.call(root.querySelectorAll('input[type="range"]'), function (r) {
			var out = root.querySelector('output[for="' + r.id + '"]');
			if (out) { out.textContent = r.value + (out.getAttribute('data-unit') || ''); }
		});
		if (img) { img.style.filter = cssFilter(read()); }
	}

	root.addEventListener('input', update);
	root.addEventListener('change', update);
	if (reset) {
		reset.addEventListener('click', function () {
			Array.prototype.forEach.call(root.querySelectorAll('[data-default]'), function (el) {
				el.value = el.getAttribute('data-default');
			});
			var night = document.getElementById('effect_night');
			if (night) { night.checked = false; }
			update();
		});
	}
	update();
})();
