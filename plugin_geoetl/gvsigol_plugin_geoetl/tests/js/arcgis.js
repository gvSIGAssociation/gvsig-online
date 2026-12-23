// Diálogo del nodo ArcGIS (input_Arcgis) con el TableShape.js y el DrawNodes.js reales.
//   NODE_PATH=/tmp/etl-js/node_modules node arcgis.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const { makeEnv, tick } = require('./harness');

const JS = path.join(__dirname, '..', '..', 'static', 'js');
let passed = 0, failed = 0;
const same = (a, b, msg) => assert.strictEqual(JSON.stringify(a), JSON.stringify(b), msg);
async function test(name, fn) {
    try { await fn(); passed++; console.log('  ok   ' + name); }
    catch (e) { failed++; console.log('  FAIL ' + name + '\n       ' + (e.stack || e).split('\n').slice(0, 4).join('\n       ')); }
}

(async () => {
    const w = makeEnv();
    const $ = w.$;
    const table = fs.readFileSync(path.join(JS, 'TableShape.js'), 'utf8');
    w.eval('var dbc = [];' + table.slice(table.indexOf('// FIWARE (NGSI v2 y NGSI-LD)')));
    w.eval('draw2d.command.Command = { extend: function () { return function () {}; } };');
    w.eval(fs.readFileSync(path.join(JS, 'DrawNodes.js'), 'utf8'));

    let sent = [], reply = {};
    $.ajax = (opts) => {
        const body = JSON.parse(opts.data.get('jsonParamsArcgis'));
        sent.push(body);
        const answer = reply[body.action];
        const finish = () => {
            if (answer.error) { opts.error({ responseJSON: answer }); } else { opts.success(answer); }
            opts.complete();
        };
        if (answer.wait) { answer.finish = finish; } else { finish(); }
    };
    const LAYERS = { layers: [{ id: 0, name: 'Zonas' }, { id: 3, name: 'Áreas' }], layer: null };
    const LAYER = { fields: ['ID', 'NOMBRE'], count: 204, srid: 25830, geometry: true };
    function node() {
        sent = [];
        reply = { layers: LAYERS, layer: LAYER, schema: { schema: ['NOMBRE', 'wkb_geometry'], count: 204 } };
        const fig = new w.input_Arcgis();
        fig.addEntity('id');
        const f = (name) => $('#' + name + '-' + fig.id);
        return { fig, f, task: () => w.jsonParams.find((t) => t.id === fig.id),
            values: (name) => f(name).find('option').map((i, o) => o.value).get() };
    }

    console.log('Nodo ArcGIS');
    await test('la etiqueta del nodo en marcha enseña el avance, con total o sin él', () => {
        const html = fs.readFileSync(path.join(__dirname, '..', '..', 'templates', 'etl.html'), 'utf8');
        const start = html.indexOf('function etlRunningNodeLabel');
        const label = w.eval('(' + html.slice(start, html.indexOf('var _etlStopPending')) + ')');
        assert.strictEqual(label('Running: n1 input_Csv (1/2)'), 'n1 · input_Csv');
        assert.strictEqual(label('Running: n1 input_Csv (1/2) · 500/1000 (50%)'), 'n1 · input_Csv · 500 / 1000');
        assert.strictEqual(label('Running: n1 input_Oracle (1/2) · 500'), 'n1 · input_Oracle · 500');
    });

    await test('ver capas y elegir una llena los campos', () => {
        const n = node();
        n.f('url').val(' https://h/MapServer ');
        n.f('arcgis-layers').trigger('click');
        same(n.values('layer'), ['', '0', '3']);
        n.f('layer').val('3').trigger('change');
        same(n.values('fields'), ['ID', 'NOMBRE']);
        assert.ok(n.f('arcgis-info').text().includes('204') && n.f('arcgis-info').text().includes('EPSG:25830'));
        same(sent.map((s) => s.action), ['layers', 'layer']);
        same(sent[1].parameters, [{ url: 'https://h/MapServer', layer: '3' }]);
    });
    await test('la capa de la URL queda elegida, también la 0', () => {
        const n = node();
        reply.layers = Object.assign({}, LAYERS, { layer: 0 });
        n.f('arcgis-layers').trigger('click');
        assert.strictEqual(n.f('layer').val(), '0');
        same(n.values('fields'), ['ID', 'NOMBRE']);
    });
    await test('aceptar guarda los parámetros y pasa las columnas', () => {
        const n = node();
        n.f('url').val('https://h/MapServer');
        n.f('arcgis-layers').trigger('click');
        n.f('layer').val('3').trigger('change');
        n.f('fields').val(['NOMBRE']);
        n.f('geometry').prop('checked', false);
        n.f('input-arcgis-accept').trigger('click');
        const p = n.task().parameters[0];
        same([p.layer, p.fields, p.geometry, p.get_layer], ['3', ['NOMBRE'], 'false', [['0', '0 - Zonas'], ['3', '3 - Áreas']]]);
        same(n.task().schema, ['NOMBRE', 'wkb_geometry']);
        assert.strictEqual(w.__edges[w.__edges.length - 1][0], n.fig.id);
        assert.strictEqual($('#dialog-input-arcgis-' + n.fig.id)[0].dataset.modal, 'hide');
    });
    await test('el flujo guardado se restaura igual', () => {
        const n = node();
        const saved = { url: 'https://h/MapServer', get_layer: [['0', '0 - Zonas'], ['3', '3 - Áreas']], layer: '3',
            get_fields: ['ID', 'NOMBRE'], fields: ['NOMBRE'], where: "A = 'x'", epsg: '25830', geometry: 'false' };
        w.fillEtlNodeForm('input_Arcgis', n.fig, [saved]);
        assert.strictEqual(n.f('layer').find('option:selected').text(), '3 - Áreas');
        same(Array.from(n.f('fields').val()), ['NOMBRE']);
        assert.strictEqual(n.f('geometry').prop('checked'), false);
        n.f('input-arcgis-accept').trigger('click');
        const p = Object.assign({}, n.task().parameters[0]);
        delete p.schema;
        same(p, saved);
    });
    await test('un error se ve en el diálogo y no lo cierra', () => {
        const n = node();
        reply.schema = { error: 'Falta elegir la capa' };
        n.f('input-arcgis-accept').trigger('click');
        assert.strictEqual(n.f('arcgis-error').text(), 'Falta elegir la capa');
        assert.strictEqual($('#dialog-input-arcgis-' + n.fig.id)[0].dataset.modal, undefined);
        assert.strictEqual(n.f('input-arcgis-accept').prop('disabled'), false);
    });
    await test('una respuesta atrasada no pisa a la de la última capa', () => {
        const n = node();
        n.f('arcgis-layers').trigger('click');
        const slow = reply.layer = { wait: true, fields: ['VIEJO'], count: 1 };
        n.f('layer').val('0').trigger('change');
        reply.layer = LAYER;
        n.f('layer').val('3').trigger('change');
        slow.finish();
        same(n.values('fields'), ['ID', 'NOMBRE']);
    });
    await test('cambiar la URL descarta la capa y los campos', () => {
        const n = node();
        n.f('arcgis-layers').trigger('click');
        n.f('url').val('https://otro/MapServer').trigger('change');
        same(n.values('layer'), []);
    });

    await tick();
    console.log('\n' + passed + ' correctos, ' + failed + ' fallidos');
    process.exit(failed ? 1 : 0);
})();
