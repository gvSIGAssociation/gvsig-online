// Tests del modal «Nuevo proceso desde plantilla»: carga el etl_templates.js REAL en jsdom con jQuery
// real. El backend (probar, crear, destinos) y el modal de Bootstrap están simulados.
//   NODE_PATH=/tmp/etl-js/node_modules node templates.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const { JSDOM } = require('jsdom');

const JS = path.join(__dirname, '..', '..', 'static', 'js');
const TEMPLATE = path.join(__dirname, '..', '..', 'templates', 'dashboard_geoetl_workspaces_list.html');
const tick = (ms = 5) => new Promise((r) => setTimeout(r, ms));

let passed = 0, failed = 0;
async function test(name, fn) {
    try { await fn(); passed++; console.log('  ok   ' + name); }
    catch (e) { failed++; console.log('  FAIL ' + name + '\n       ' + (e.stack || e).split('\n').slice(0, 4).join('\n       ')); }
}

// El marcado real del modal y del menú, sacado de la plantilla (sin las etiquetas de Django)
function markup() {
    const html = fs.readFileSync(TEMPLATE, 'utf8');
    const menu = html.match(/<div class="dropdown etl-new-menu">[\s\S]*?<\/ul>\s*<\/div>/)[0];
    const modal = html.match(/<div id="modal-etl-template"[\s\S]*?<!-- Modal para configurar TTL -->/)[0];
    return (menu + modal)
        .replace(/\{% url '([a-z_]+)' %\}/g, (_, n) => '/u/' + n + '/')
        .replace(/\{% trans "([^"]*)" %\}/g, '$1').replace(/\{% trans '([^']*)' %\}/g, '$1')
        .replace(/\{#[\s\S]*?#\}/g, '');
}

const PROBE = {
    format: 'geojson', count: 275, geometry: 'POINT', srid: 4326, extent: [0, 0, 1, 1],
    fields: [
        { name: 'name', type: 'text', unique: true, reserved: false },
        { name: 'number', type: 'bigint', unique: true, reserved: false },
        { name: 'available', type: 'bigint', unique: false, reserved: false },
        { name: 'ogc_fid', type: 'bigint', unique: false, reserved: true },
    ],
    id_candidates: ['name', 'number'],
};

function setup(responses = {}, url = 'https://x/') {
    const dom = new JSDOM('<!doctype html><body>' + markup() + '</body>', { runScripts: 'outside-only', url });
    const { window } = dom;
    window.eval(fs.readFileSync(require.resolve('jquery/dist/jquery.js'), 'utf8'));
    const $ = window.jQuery;
    const calls = [];
    $.fn.modal = function (action) { calls.push(['modal', action]); return this; };
    window.Cookies = { get: () => 'tok' };
    $.getJSON = (url) => {
        calls.push(['GET', url]);
        return $.Deferred().resolve({ datastores: [{ value: 'ws_valencia/ds_valencia', text: 'Valencia' }],
                                      layer_groups: [{ id: 3, name: 'movilidad', title: 'Movilidad' }],
                                      api_connections: ['Sentilo BCN'] }).promise();
    };
    $.ajax = (opts) => {
        calls.push(['POST', opts.url, JSON.parse(opts.data), opts.headers]);
        const answer = responses[opts.url];
        const d = $.Deferred();
        if (answer && answer.error) d.reject({ responseJSON: { error: answer.error } });
        else d.resolve(answer || {});
        return d.promise();
    };
    let assigned = null;
    window.eval(fs.readFileSync(path.join(JS, 'etl_templates.js'), 'utf8').replace(/location\.href =/g, 'window.__go ='));
    Object.defineProperty(window, '__go', { set: (v) => { assigned = v; }, get: () => assigned });
    $.ready && $(window.document).trigger('ready');
    return { window, $, calls, go: () => assigned };
}

const val = ($, sel, v) => $(sel).val(v).trigger('input');

(async () => {
    await test('el menú abre el modal y carga almacenes y grupos', async () => {
        const { $, calls } = setup();
        await tick();
        $('#button-new-from-template').trigger('click');
        assert.deepStrictEqual(calls.find((c) => c[0] === 'modal'), ['modal', 'show']);
        assert.ok(calls.some((c) => c[0] === 'GET' && c[1] === '/u/etl_layer_publish_targets/'));
        assert.strictEqual($('#etl-tpl-datastore option').length, 2);
        assert.strictEqual($('#etl-tpl-group option[value="movilidad"]').text(), 'Movilidad');
        assert.ok($('#etl-tpl-create').prop('disabled'));
        assert.ok($('#etl-tpl-after-probe').prop('disabled'));
    });

    await test('«Proceso en blanco» conserva su id (lo usa el manejador de siempre)', async () => {
        const { $ } = setup();
        assert.strictEqual($('#button-new-empty-canvas').length, 1);
    });

    await test('el nombre propone las tablas hasta que se editan a mano', async () => {
        const { $ } = setup();
        await tick();
        $('#button-new-from-template').trigger('click');
        val($, '#etl-tpl-name', 'Valenbisi · Bicis 2026');
        assert.strictEqual($('#etl-tpl-table-current').val(), 'valenbisi_bicis_2026_actual');
        assert.strictEqual($('#etl-tpl-table-history').val(), 'valenbisi_bicis_2026_historico');
        val($, '#etl-tpl-table-current', 'mia');
        val($, '#etl-tpl-name', 'Otro');
        assert.strictEqual($('#etl-tpl-table-current').val(), 'mia');
    });

    await test('probar: resumen, identificador numérico primero y campos reservados desactivados', async () => {
        const { $, calls } = setup({ '/u/etl_template_realtime_probe/': PROBE });
        await tick();
        $('#button-new-from-template').trigger('click');
        val($, '#etl-tpl-url', 'https://example.com/q');
        $('#etl-tpl-probe').trigger('click');
        await tick();
        const post = calls.find((c) => c[0] === 'POST');
        assert.deepStrictEqual(post[2], { url: 'https://example.com/q' });
        assert.strictEqual(post[3]['X-CSRFToken'], 'tok');
        assert.ok(/275/.test($('#etl-tpl-probe-result').text()));
        assert.strictEqual($('#etl-tpl-id').val(), 'number');
        assert.ok($('#etl-tpl-fields input[value="ogc_fid"]').prop('disabled'));
        assert.ok(!$('#etl-tpl-fields input[value="ogc_fid"]').prop('checked'));
        assert.ok(!$('#etl-tpl-after-probe').prop('disabled'));
        assert.ok(!$('#etl-tpl-create').prop('disabled'));
    });

    await test('cambiar la URL obliga a volver a probar', async () => {
        const { $ } = setup({ '/u/etl_template_realtime_probe/': PROBE });
        await tick();
        $('#button-new-from-template').trigger('click');
        val($, '#etl-tpl-url', 'https://example.com/q');
        $('#etl-tpl-probe').trigger('click');
        await tick();
        val($, '#etl-tpl-url', 'https://example.com/otra');
        assert.ok($('#etl-tpl-create').prop('disabled'));
        assert.ok($('#etl-tpl-probe-result').prop('hidden'));
    });

    await test('error al probar: mensaje del servidor', async () => {
        const { $ } = setup({ '/u/etl_template_realtime_probe/': { error: 'La dirección apunta a una red interna' } });
        await tick();
        $('#button-new-from-template').trigger('click');
        val($, '#etl-tpl-url', 'http://10.0.0.1/');
        $('#etl-tpl-probe').trigger('click');
        await tick();
        assert.ok(!$('#etl-tpl-error').prop('hidden'));
        assert.ok(/red interna/.test($('#etl-tpl-error').text()));
    });

    await test('crear: parámetros enviados y se abre el editor del proceso', async () => {
        const { $, calls, go } = setup({ '/u/etl_template_realtime_probe/': PROBE,
                                         '/u/etl_template_realtime_create/': { ok: true, workspace_id: 16 } });
        await tick();
        $('#button-new-from-template').trigger('click');
        val($, '#etl-tpl-name', 'Valenbisi');
        val($, '#etl-tpl-url', 'https://example.com/q');
        $('#etl-tpl-probe').trigger('click');
        await tick();
        $('#etl-tpl-datastore').val('ws_valencia/ds_valencia');
        $('#etl-tpl-group').val('movilidad');
        $('#etl-tpl-create').trigger('click');
        await tick();
        const sent = calls.filter((c) => c[0] === 'POST' && c[1] === '/u/etl_template_realtime_create/')[0][2];
        assert.strictEqual(sent.id_field, 'number');
        assert.deepStrictEqual(sent.fields, ['name', 'number', 'available']);
        assert.strictEqual(sent.table_current, 'valenbisi_actual');
        assert.strictEqual(sent.retention_days, '30');
        assert.strictEqual(sent.publish, true);
        assert.strictEqual(sent.layer_group, 'movilidad');
        assert.strictEqual(sent.title_current, 'Valenbisi · now');
        assert.strictEqual(go(), '/u/etl_canvas/?lgid=16');
    });

    await test('crear: faltan datos o el grupo de capas', async () => {
        const { $, calls } = setup({ '/u/etl_template_realtime_probe/': PROBE });
        await tick();
        $('#button-new-from-template').trigger('click');
        val($, '#etl-tpl-name', 'Valenbisi');
        val($, '#etl-tpl-url', 'https://example.com/q');
        $('#etl-tpl-probe').trigger('click');
        await tick();
        $('#etl-tpl-create').trigger('click');                         // sin almacén
        assert.ok(/name, the source/.test($('#etl-tpl-error').text()));
        $('#etl-tpl-datastore').val('ws_valencia/ds_valencia');
        $('#etl-tpl-create').trigger('click');                         // sin grupo
        assert.ok(/layer group/.test($('#etl-tpl-error').text()));
        assert.ok(!calls.some((c) => c[1] === '/u/etl_template_realtime_create/'));
    });

    await test('crear con error del servidor: se puede reintentar', async () => {
        const { $ } = setup({ '/u/etl_template_realtime_probe/': PROBE,
                              '/u/etl_template_realtime_create/': { error: 'Ya existe la tabla «valenbisi_actual»' } });
        await tick();
        $('#button-new-from-template').trigger('click');
        val($, '#etl-tpl-name', 'Valenbisi');
        val($, '#etl-tpl-url', 'https://example.com/q');
        $('#etl-tpl-probe').trigger('click');
        await tick();
        $('#etl-tpl-datastore').val('ws_valencia/ds_valencia');
        $('#etl-tpl-publish').prop('checked', false).trigger('change');
        $('#etl-tpl-create').trigger('click');
        await tick();
        assert.ok(/Ya existe/.test($('#etl-tpl-error').text()));
        assert.ok(!$('#etl-tpl-create').prop('disabled'));
        assert.strictEqual($('#etl-tpl-create').text(), 'Create workflow');
    });

    await test('sugerencia del asistente: modal relleno, prueba sola e identificador sugerido', async () => {
        const q = '?template=realtime&name=' + encodeURIComponent('Bicis València') +
                  '&url=' + encodeURIComponent('https://example.com/q?f=json') + '&id_field=name#x';
        const { window, $, calls } = setup({ '/u/etl_template_realtime_probe/': PROBE }, 'https://x/etl/list/' + q);
        await tick();
        assert.deepStrictEqual(calls.find((c) => c[0] === 'modal'), ['modal', 'show']);
        assert.strictEqual($('#etl-tpl-name').val(), 'Bicis València');
        assert.strictEqual($('#etl-tpl-table-current').val(), 'bicis_valencia_actual');
        const post = calls.find((c) => c[0] === 'POST');
        assert.deepStrictEqual(post[2], { url: 'https://example.com/q?f=json' });
        assert.strictEqual($('#etl-tpl-id').val(), 'name');            // el sugerido gana al numérico
        assert.ok(!$('#etl-tpl-create').prop('disabled'));
        assert.ok(!calls.some((c) => c[1] === '/u/etl_template_realtime_create/'));   // no crea nada solo
        assert.strictEqual(window.location.search, '');                // recargar no lo vuelve a abrir
        assert.strictEqual(window.location.hash, '#x');
    });

    await test('sugerencia con un identificador que no existe: se queda el propuesto', async () => {
        const q = '?template=realtime&name=A&url=' + encodeURIComponent('https://example.com/q') + '&id_field=nope';
        const { $ } = setup({ '/u/etl_template_realtime_probe/': PROBE }, 'https://x/' + q);
        await tick();
        assert.strictEqual($('#etl-tpl-id').val(), 'number');
    });

    await test('sugerencia sin http(s) o de otra plantilla: no prueba / no abre', async () => {
        let r = setup({}, 'https://x/?template=realtime&name=A&url=' + encodeURIComponent('file:///etc/passwd'));
        await tick();
        assert.strictEqual(r.$('#etl-tpl-url').val(), 'file:///etc/passwd');
        assert.ok(!r.calls.some((c) => c[0] === 'POST'));
        r = setup({}, 'https://x/?template=otra&url=' + encodeURIComponent('https://e.com/'));
        await tick();
        assert.ok(!r.calls.some((c) => c[0] === 'modal'));
    });

    await test('abrir el modal desde el menú olvida el identificador sugerido', async () => {
        const q = '?template=realtime&name=A&url=' + encodeURIComponent('https://example.com/q') + '&id_field=name';
        const { $ } = setup({ '/u/etl_template_realtime_probe/': PROBE }, 'https://x/' + q);
        await tick();
        $('#button-new-from-template').trigger('click');
        val($, '#etl-tpl-url', 'https://example.com/q');
        $('#etl-tpl-probe').trigger('click');
        await tick();
        assert.strictEqual($('#etl-tpl-id').val(), 'number');
    });

    await test('tipo de fuente: JSON por defecto, campos de cada plataforma y conexiones', async () => {
        const { $ } = setup();
        await tick();
        $('#button-new-from-template').trigger('click');
        assert.strictEqual($('.etl-tpl__source[aria-checked="true"]').data('source'), 'json');
        assert.ok($('#etl-tpl-sensor').prop('hidden'));
        $('[data-testid="geoetl-template-source-sentilo"]').trigger('click');
        assert.ok(!$('#etl-tpl-sensor').prop('hidden'));
        assert.ok(!$('#etl-tpl-sensor [data-source="sentilo"]').prop('hidden'));
        assert.ok($('#etl-tpl-sensor [data-source="fiware"]').first().prop('hidden'));
        assert.strictEqual($('#etl-tpl-url-label').text(), 'Sentilo API URL');
        assert.strictEqual($('#etl-tpl-api option[value=""]').text(), 'Choose…');      // sin «Sin credenciales»
        assert.strictEqual($('#etl-tpl-api option[value="Sentilo BCN"]').length, 1);
        $('[data-testid="geoetl-template-source-fiware"]').trigger('click');
        assert.strictEqual($('#etl-tpl-api option[value=""]').text(), 'No credentials');
        $('#button-new-from-template').trigger('click');                               // reabrir: vuelve a JSON
        assert.strictEqual($('.etl-tpl__source[aria-checked="true"]').data('source'), 'json');
    });

    await test('fuente Sentilo: probar y crear envían source y source_params', async () => {
        const { $, calls } = setup({ '/u/etl_template_realtime_probe/': Object.assign({}, PROBE, { format: 'sentilo' }),
                                     '/u/etl_template_realtime_create/': { ok: true, workspace_id: 5 } });
        await tick();
        $('#button-new-from-template').trigger('click');
        $('[data-testid="geoetl-template-source-sentilo"]').trigger('click');
        val($, '#etl-tpl-name', 'Ruido');
        val($, '#etl-tpl-url', 'https://api.sentilo.example');
        $('#etl-tpl-api').val('Sentilo BCN');
        val($, '#etl-tpl-p-provider', 'ajuntament');
        $('#etl-tpl-probe').trigger('click');
        await tick();
        const post = calls.find((c) => c[0] === 'POST');
        assert.deepStrictEqual(post[2], { url: 'https://api.sentilo.example', source: 'sentilo',
            source_params: { api: 'Sentilo BCN', provider: 'ajuntament', 'sensor-type': '', per: 'component' } });
        assert.ok(/Sentilo/.test($('#etl-tpl-probe-result').text()));
        val($, '#etl-tpl-p-sensor-type', 'noise');                                     // cambiar un campo obliga a probar
        assert.ok($('#etl-tpl-create').prop('disabled'));
        $('#etl-tpl-probe').trigger('click');
        await tick();
        $('#etl-tpl-datastore').val('ws_valencia/ds_valencia');
        $('#etl-tpl-publish').prop('checked', false).trigger('change');
        $('#etl-tpl-create').trigger('click');
        await tick();
        const sent = calls.filter((c) => c[1] === '/u/etl_template_realtime_create/')[0][2];
        assert.strictEqual(sent.source, 'sentilo');
        assert.strictEqual(sent.source_params['sensor-type'], 'noise');
    });

    console.log(`\n${passed} ok, ${failed} fallidos`);
    process.exit(failed ? 1 : 0);
})();
