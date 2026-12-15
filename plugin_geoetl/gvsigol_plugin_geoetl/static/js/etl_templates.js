/**
 * geoETL · «Nuevo › Desde plantilla…» en el listado de procesos.
 *
 * Plantilla «Datos en tiempo real»: Probar la fuente (etl/templates/realtime/probe/) y Crear el
 * proceso (etl/templates/realtime/create/). Al crearlo se abre en el editor. Las direcciones y los
 * textos traducidos llegan como data-* del modal (#modal-etl-template).
 *
 * El asistente del editor puede sugerir la plantilla: abre esta página con
 * ?template=realtime&name=…&url=…&id_field=… y el modal se abre relleno y prueba la fuente solo.
 * No se crea nada hasta pulsar «Crear».
 *
 * Tipo de fuente: «JSON o GeoJSON» (la de siempre; las peticiones no cambian) o una plataforma de
 * sensores (FIWARE, SensorThings, Sentilo). Con sensores se envían además source y source_params, con
 * las mismas claves que el diálogo del nodo en el editor (data-param de cada campo).
 */
(function ($) {
  'use strict';

  var $modal, probe = null, targetsLoaded = false, tablesEdited = false, busy = false, preferredId = '';
  var source = 'json';
  var FORMATS = { geojson: 'GeoJSON', arcgis: 'ArcGIS', fiware: 'FIWARE', sensorthings: 'SensorThings', sentilo: 'Sentilo' };

  function text(key) {
    return $modal.data(key) || '';
  }

  function csrf() {
    return (window.Cookies && Cookies.get('csrftoken')) || $('input[name=csrfmiddlewaretoken]').val() || '';
  }

  function postJson(url, data) {
    return $.ajax({
      type: 'POST', url: url, data: JSON.stringify(data), contentType: 'application/json',
      dataType: 'json', headers: { 'X-CSRFToken': csrf() },
    });
  }

  function errorText(xhr) {
    return (xhr && xhr.responseJSON && xhr.responseJSON.error) || text('msgUnexpected');
  }

  function showError(message) {
    var $error = $('#etl-tpl-error');
    $error.text(message || '').prop('hidden', !message);
  }

  /** Nombre de tabla a partir del nombre del proceso: minúsculas, sin acentos y con «_». */
  function slug(value) {
    var s = String(value || '').normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase()
      .replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
    if (s && !/^[a-z_]/.test(s)) s = 't_' + s;
    return s.substring(0, 48);
  }

  function suggestTables() {
    if (tablesEdited) return;
    var base = slug($('#etl-tpl-name').val());
    $('#etl-tpl-table-current').val(base ? base + '_actual' : '');
    $('#etl-tpl-table-history').val(base ? base + '_historico' : '');
  }

  // Desplegables con buscador (select2, lo carga base.html): las listas de grupos y almacenes pueden ser largas.
  // El <select> sigue siendo el que se lee al crear; tras cambiar sus opciones o su valor hay que avisar a select2.
  var SEARCHABLE = '#etl-tpl-id, #etl-tpl-datastore, #etl-tpl-group';

  function initSearchable() {
    if (!$.fn.select2) return;
    $(SEARCHABLE).each(function () {
      $(this).select2({
        width: '100%',
        // Dentro del modal: si no, Bootstrap le quita el foco al buscador
        dropdownParent: $modal,
        dropdownCssClass: 'etl-tpl__select2',
        language: { noResults: function () { return text('msgNoResults'); } },
      });
    });
  }

  /** select2 no ve el «disabled» del fieldset: se lo pasa a cada desplegable, y repinta el valor elegido. */
  function syncSearchable() {
    var locked = $('#etl-tpl-after-probe').prop('disabled');
    $('#etl-tpl-id, #etl-tpl-datastore').prop('disabled', locked);
    $('#etl-tpl-group').prop('disabled', locked || !$('#etl-tpl-publish').is(':checked'));
    $(SEARCHABLE).trigger('change.select2');
  }

  function option(value, label) {
    return $('<option>').val(value).text(label);
  }

  function loadTargets() {
    if (targetsLoaded) return;
    $.getJSON($modal.data('targetsUrl')).done(function (data) {
      var $ds = $('#etl-tpl-datastore').empty().append(option('', text('msgChoose')));
      (data.datastores || []).forEach(function (d) { $ds.append(option(d.value, d.text)); });
      var $group = $('#etl-tpl-group').empty().append(option('', text('msgChoose')));
      (data.layer_groups || []).forEach(function (g) { $group.append(option(g.name, g.title || g.name)); });
      var $api = $('#etl-tpl-api');
      $api.find('option').not('[value=""]').remove();
      (data.api_connections || []).forEach(function (name) { $api.append(option(name, name)); });
      targetsLoaded = true;
      syncSearchable();
    });
  }

  /** Cambia el tipo de fuente: tarjeta marcada, campos visibles y textos de la URL. */
  function selectSource(kind) {
    var $button = $('.etl-tpl__source[data-source="' + kind + '"]');
    if (!$button.length) return;
    source = kind;
    $('.etl-tpl__source').attr({ 'aria-checked': 'false', tabindex: '-1' });
    $button.attr({ 'aria-checked': 'true', tabindex: '0' });
    var $sensor = $('#etl-tpl-sensor').prop('hidden', kind === 'json');
    $sensor.find('[data-source]').each(function () {
      $(this).prop('hidden', $(this).data('source') !== kind);
    });
    // Sentilo necesita la identity key: sin la opción «Sin credenciales»
    $('#etl-tpl-api option[value=""]').text(kind === 'sentilo' ? text('msgChoose') : text('msgNoCredentials'));
    $('#etl-tpl-url-label').text($button.data('urlLabel') || '');
    $('#etl-tpl-url-hint').text($button.data('urlHint') || '');
    if (probe) resetProbe();
  }

  /** Parámetros del nodo de sensores elegido (claves del diálogo del editor). */
  function sourceParams() {
    var params = { api: $('#etl-tpl-api').val() || '' };
    $('#etl-tpl-sensor [data-source="' + source + '"] [data-param]').each(function () {
      params[$(this).data('param')] = $.trim($(this).val() || '');
    });
    return params;
  }

  /** Lo que identifica la fuente en probar y crear: {url} con JSON, más source/source_params con sensores. */
  function sourcePayload(url) {
    var payload = { url: url };
    if (source !== 'json') {
      payload.source = source;
      payload.source_params = sourceParams();
    }
    return payload;
  }

  function open() {
    reset();
    loadTargets();
    $modal.modal('show');
  }

  /** Parámetros de la sugerencia del asistente (?template=realtime…), o null si no hay. */
  function suggestion(search) {
    var params = new URLSearchParams(search || '');
    if (params.get('template') !== 'realtime') return null;
    return {
      name: (params.get('name') || '').substring(0, 100),
      url: (params.get('url') || '').substring(0, 2000),
      id_field: (params.get('id_field') || '').substring(0, 63),
    };
  }

  function openSuggested(s) {
    open();
    $('#etl-tpl-name').val(s.name);
    suggestTables();
    $('#etl-tpl-url').val(s.url);
    preferredId = s.id_field;
    // La página no debe volver a abrir el modal al recargarla
    if (window.history && history.replaceState) {
      history.replaceState(null, '', location.pathname + location.hash);
    }
    if (/^https?:\/\//i.test(s.url)) doProbe();
  }

  function resetProbe() {
    probe = null;
    $('#etl-tpl-probe-result').prop('hidden', true).empty().removeClass('etl-tpl__probe--ok');
    $('#etl-tpl-after-probe').prop('disabled', true);
    $('#etl-tpl-id, #etl-tpl-fields').empty();
    syncSearchable();
    updateCreate();
  }

  function reset() {
    $('#etl-tpl-form')[0].reset();
    $('#etl-tpl-retention').val(30);
    $('#etl-tpl-interval').val(5);
    $('#etl-tpl-publish').prop('checked', true);
    selectSource('json');
    tablesEdited = false;
    preferredId = '';
    showError('');
    resetProbe();
    syncPublish();
  }

  function syncPublish() {
    // El flujo en tiempo real (intervalo) solo se da de alta si se publican las capas
    $('#etl-tpl-group, #etl-tpl-interval').prop('disabled', !$('#etl-tpl-publish').is(':checked'));
    syncSearchable();
  }

  function updateCreate() {
    $('#etl-tpl-create').prop('disabled', busy || !probe);
  }

  function renderProbe(data) {
    var $result = $('#etl-tpl-probe-result').empty().addClass('etl-tpl__probe--ok').prop('hidden', false);
    $result.append($('<strong>').text('✓ ' + text('msgResponds')));
    var format = FORMATS[data.format] || 'GeoJSON';
    if (data.format === 'fiware' && data.version) format += ' · NGSI ' + (data.version === 'ld' ? 'LD' : data.version);
    $result.append($('<span>').text(format));
    $result.append($('<span>').text(data.count + ' ' + text('msgElements') +
      (data.truncated ? ' (' + text('msgTruncated') + ')' : '')));
    $result.append($('<span>').text((data.geometry || '') + (data.srid ? ' · EPSG:' + data.srid : '')));
    $result.append($('<span>').text(data.fields.length + ' ' + text('msgFields')));

    // Identificador: primero los únicos numéricos, luego los demás únicos
    var candidates = (data.id_candidates || []).slice().sort(function (a, b) {
      var ta = (data.fields.filter(function (f) { return f.name === a; })[0] || {}).type;
      var tb = (data.fields.filter(function (f) { return f.name === b; })[0] || {}).type;
      return (ta === 'bigint' ? 0 : 1) - (tb === 'bigint' ? 0 : 1);
    });
    var $id = $('#etl-tpl-id').empty();
    candidates.forEach(function (name) { $id.append(option(name, name)); });
    data.fields.forEach(function (f) {
      if (candidates.indexOf(f.name) < 0 && !f.reserved) $id.append(option(f.name, f.name));
    });
    if (preferredId && $id.find('option').filter(function () { return this.value === preferredId; }).length) {
      $id.val(preferredId);
    }

    var $fields = $('#etl-tpl-fields').empty();
    data.fields.forEach(function (f) {
      var $input = $('<input type="checkbox">').val(f.name).prop('checked', !f.reserved).prop('disabled', !!f.reserved);
      var $label = $('<label>').append($input).append($('<span>').text(f.name + ' '));
      $label.append($('<small>').text(f.reserved ? '(' + text('msgReserved') + ')' : f.type));
      $fields.append($label);
    });
    $('#etl-tpl-after-probe').prop('disabled', false);
    syncSearchable();
  }

  function doProbe() {
    var url = $.trim($('#etl-tpl-url').val());
    showError('');
    resetProbe();
    if (!url) {
      showError(text('msgProbeFirst'));
      return;
    }
    $('#etl-tpl-probe-result').prop('hidden', false).text(text('msgProbing'));
    $('#etl-tpl-probe').prop('disabled', true);
    postJson($modal.data('probeUrl'), sourcePayload(url)).done(function (data) {
      probe = data;
      renderProbe(data);
    }).fail(function (xhr) {
      $('#etl-tpl-probe-result').prop('hidden', true).empty();
      showError(errorText(xhr));
    }).always(function () {
      $('#etl-tpl-probe').prop('disabled', false);
      updateCreate();
    });
  }

  function doCreate() {
    if (!probe) {
      showError(text('msgProbeFirst'));
      return;
    }
    var name = $.trim($('#etl-tpl-name').val());
    var params = {
      name: name,
      description: $.trim($('#etl-tpl-desc').val()),
      url: $.trim($('#etl-tpl-url').val()),
      id_field: $('#etl-tpl-id').val(),
      fields: $('#etl-tpl-fields input:checked').map(function () { return this.value; }).get(),
      datastore: $('#etl-tpl-datastore').val(),
      table_current: $.trim($('#etl-tpl-table-current').val()),
      table_history: $.trim($('#etl-tpl-table-history').val()),
      retention_days: $('#etl-tpl-retention').val() || '0',
      publish: $('#etl-tpl-publish').is(':checked'),
      layer_group: $('#etl-tpl-group').val(),
      title_current: name + ' · ' + text('msgNow'),
      title_history: name + ' · ' + text('msgHistory'),
    };
    if (source !== 'json') {
      $.extend(params, sourcePayload(params.url));
    }
    // Solo existe con gvsigol_plugin_realtime instalado
    if ($('#etl-tpl-interval').length && params.publish) {
      params.expected_interval = $('#etl-tpl-interval').val();
    }
    if (!params.name || !params.url || !params.id_field || !params.datastore || !params.table_current ||
        !params.table_history) {
      showError(text('msgRequired'));
      return;
    }
    if (params.publish && !params.layer_group) {
      showError(text('msgGroupRequired'));
      return;
    }
    showError('');
    busy = true;
    var $button = $('#etl-tpl-create').text(text('msgCreating'));
    updateCreate();
    postJson($modal.data('createUrl'), params).done(function (data) {
      location.href = $modal.data('editorUrl') + '?lgid=' + encodeURIComponent(data.workspace_id);
    }).fail(function (xhr) {
      showError(errorText(xhr));
      busy = false;
      $button.text(text('msgCreate'));
      updateCreate();
    });
  }

  $(function () {
    $modal = $('#modal-etl-template');
    if (!$modal.length) return;
    initSearchable();

    $('#button-new-from-template').on('click', function (e) {
      e.preventDefault();
      open();
    });
    $modal.on('shown.bs.modal', function () { $('#etl-tpl-name').trigger('focus'); });
    $('#etl-tpl-name').on('input', suggestTables);
    $('#etl-tpl-table-current, #etl-tpl-table-history').on('input', function () { tablesEdited = true; });
    $('#etl-tpl-url').on('input', function () { if (probe) resetProbe(); });
    $('#etl-tpl-url').on('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); doProbe(); }
    });
    $('#etl-tpl-probe').on('click', doProbe);
    $('.etl-tpl__source').on('click', function () { selectSource($(this).data('source')); });
    $('.etl-tpl__sources').on('keydown', '.etl-tpl__source', function (e) {
      var step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
      if (!step) return;
      e.preventDefault();
      var $all = $('.etl-tpl__source');
      var $next = $all.eq(($all.index(this) + step + $all.length) % $all.length);
      selectSource($next.data('source'));
      $next.trigger('focus');
    });
    $('#etl-tpl-sensor').on('input change', '[data-param]', function () { if (probe) resetProbe(); });
    $('#etl-tpl-publish').on('change', syncPublish);
    $('#etl-tpl-create').on('click', doCreate);
    $('#etl-tpl-form').on('submit', function (e) { e.preventDefault(); });

    var suggested = suggestion(location.search);
    if (suggested) openSuggested(suggested);
  });
})(jQuery);
