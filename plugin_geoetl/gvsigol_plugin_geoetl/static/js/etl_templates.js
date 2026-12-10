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
 */
(function ($) {
  'use strict';

  var $modal, probe = null, targetsLoaded = false, tablesEdited = false, busy = false, preferredId = '';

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
      targetsLoaded = true;
    });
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
    updateCreate();
  }

  function reset() {
    $('#etl-tpl-form')[0].reset();
    $('#etl-tpl-retention').val(30);
    $('#etl-tpl-interval').val(5);
    $('#etl-tpl-publish').prop('checked', true);
    tablesEdited = false;
    preferredId = '';
    showError('');
    resetProbe();
    syncPublish();
  }

  function syncPublish() {
    // El flujo en tiempo real (intervalo) solo se da de alta si se publican las capas
    $('#etl-tpl-group, #etl-tpl-interval').prop('disabled', !$('#etl-tpl-publish').is(':checked'));
  }

  function updateCreate() {
    $('#etl-tpl-create').prop('disabled', busy || !probe);
  }

  function renderProbe(data) {
    var $result = $('#etl-tpl-probe-result').empty().addClass('etl-tpl__probe--ok').prop('hidden', false);
    $result.append($('<strong>').text('✓ ' + text('msgResponds')));
    $result.append($('<span>').text(data.format === 'arcgis' ? 'ArcGIS' : 'GeoJSON'));
    $result.append($('<span>').text(data.count + ' ' + text('msgElements')));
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
    postJson($modal.data('probeUrl'), { url: url }).done(function (data) {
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
    $('#etl-tpl-publish').on('change', syncPublish);
    $('#etl-tpl-create').on('click', doCreate);
    $('#etl-tpl-form').on('submit', function (e) { e.preventDefault(); });

    var suggested = suggestion(location.search);
    if (suggested) openSuggested(suggested);
  });
})(jQuery);
