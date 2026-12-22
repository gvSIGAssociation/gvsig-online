// Diálogo del nodo «Comprobar datos» (trans_CheckData) con el PredictiveShapes.js real.
// NODE_PATH=/tmp/etl-js/node_modules node check_data.js
const assert = require('assert');
const { makeEnv, tick } = require('./harness');

let passed = 0, failed = 0;
const same = (a, b, msg) => assert.strictEqual(JSON.stringify(a), JSON.stringify(b), msg);
async function test(name, fn) {
    try { await fn(); passed++; console.log('  ok   ' + name); }
    catch (e) { failed++; console.log('  FAIL ' + name + '\n       ' + (e.stack || e).split('\n').slice(0, 4).join('\n       ')); }
}

const KEYS = ['geom-type', 'geom-valid', 'max-change-pct', 'min-rows', 'null-rules', 'on-fail', 'unique-columns'];

(async () => {
    const w = makeEnv();
    const $ = w.$;

    function node(inputs) {
        const fig = new w.trans_CheckData();
        fig.addEntity('id');
        const id = fig.id;
        w.__inputs[id] = inputs;
        const icon = fig.classLabel.kids[0];
        return {
            fig, id,
            open: () => icon.handlers.click(),
            accept: async () => { $('#accept-' + id).trigger('click'); await tick(); },
            error: () => ($('#error-' + id).css('display') !== 'none') ? $('#error-' + id).text() : '',
            f: (name) => $('#' + name + '-' + id),
            rows: () => $('#null-rules-' + id + ' .etl-check-null-row'),
            task: () => w.jsonParams.find((t) => t.id === id)
        };
    }
    const COLS = ['ogc_fid', 'id', 'name', 'wkb_geometry'];

    console.log('Comprobar datos');
    await test('dos puertos de tabla (una entrada, una salida)', () => {
        const n = node(COLS);
        const entry = w.listLabel.find((l) => l[0] === n.id);
        assert.strictEqual(entry[1].length, 1);
        assert.strictEqual(entry[2].length, 1);
    });
    await test('al abrir: parar por defecto, tipos de geometría y columnas sin las internas', () => {
        const n = node(COLS);
        n.open();
        assert.strictEqual(n.f('on-fail').val(), 'stop');
        same(n.f('geom-type').find('option').map((i, o) => o.value).get(), ['', 'POINT', 'LINESTRING', 'POLYGON']);
        same(n.f('unique-columns').find('option').map((i, o) => o.value).get(), ['id', 'name']);
        assert.strictEqual(n.rows().length, 0);
    });
    await test('sin reglas no se acepta', async () => {
        const n = node(COLS);
        n.open();
        await n.accept();
        assert.strictEqual(n.error(), 'Set at least one rule.');
        assert.strictEqual(n.task(), undefined);
    });
    await test('sin entrada conectada no se acepta', async () => {
        const n = node([]);
        n.open();
        n.f('min-rows').val('1');
        await n.accept();
        assert.strictEqual(n.error(), 'Connect a table first.');
    });
    await test('todas las reglas: se guardan con las claves declaradas y el esquema pasa igual', async () => {
        const n = node(COLS);
        n.open();
        n.f('on-fail').val('warn');
        n.f('min-rows').val('10');
        n.f('max-change-pct').val('20.5');
        n.f('geom-valid').prop('checked', true);
        n.f('geom-type').val('POLYGON');
        n.f('unique-columns').val(['id']);
        n.f('null-add').trigger('click');
        n.rows().eq(0).find('select').val('name');
        n.rows().eq(0).find('input').val('5');
        n.f('null-add').trigger('click');            // fila sin columna: se ignora
        await n.accept();
        assert.strictEqual(n.error(), '');
        const p = n.task().parameters[0];
        same(Object.keys(p).sort(), KEYS);
        same(p, {'on-fail': 'warn', 'min-rows': '10', 'null-rules': [{column: 'name', 'max-pct': '5'}],
                 'geom-valid': 'true', 'geom-type': 'POLYGON', 'unique-columns': ['id'], 'max-change-pct': '20.5'});
        same(n.task().schema, COLS);
        same(w.__edges[w.__edges.length - 1], [n.id, COLS]);
    });
    await test('al reabrir se rellena con lo guardado', async () => {
        const n = node(COLS);
        n.open();
        n.f('min-rows').val('3');
        n.f('null-add').trigger('click');
        n.rows().eq(0).find('select').val('id');
        n.rows().eq(0).find('input').val('0');
        await n.accept();
        n.open();
        assert.strictEqual(n.f('min-rows').val(), '3');
        assert.strictEqual(n.rows().length, 1);
        assert.strictEqual(n.rows().eq(0).find('select').val(), 'id');
        assert.strictEqual(n.rows().eq(0).find('input').val(), '0');
    });
    await test('quitar una regla de vacíos', () => {
        const n = node(COLS);
        n.open();
        n.f('null-add').trigger('click');
        n.f('null-add').trigger('click');
        n.rows().eq(0).find('.etl-check-null-remove').trigger('click');
        assert.strictEqual(n.rows().length, 1);
    });
    await test('valores no válidos', async () => {
        const cases = [
            [(n) => n.f('min-rows').val('2.5'), 'The minimum number of rows must be a whole number, 0 or more.'],
            [(n) => n.f('max-change-pct').val('-1'), 'The maximum change must be a percentage, 0 or more.'],
            [(n) => { n.f('null-add').trigger('click'); n.rows().eq(0).find('select').val('id'); n.rows().eq(0).find('input').val('150'); },
                'The percentage of empty values must be between 0 and 100.'],
            [(n) => { n.f('null-add').trigger('click'); n.f('null-add').trigger('click');
                      n.rows().find('select').val('id'); n.rows().find('input').val('1'); },
                'Each column can only have one rule of empty values.'],
        ];
        for (const [fill, msg] of cases) {
            const n = node(COLS);
            n.open();
            fill(n);
            await n.accept();
            assert.strictEqual(n.error(), msg);
        }
    });
    await test('una columna guardada que ya no llega a la entrada se avisa', async () => {
        const n = node(COLS);
        n.open();
        n.f('unique-columns').val(['name']);
        await n.accept();
        w.__inputs[n.id] = ['id', 'wkb_geometry'];
        n.open();
        assert.ok(n.f('unique-columns').find('option[value="name"]').length, 'la columna guardada sigue en la lista');
        await n.accept();
        assert.strictEqual(n.error(), 'These columns are not in the input: name');
    });
    await test('propagador: deja pasar el esquema', () => {
        same(w.SCHEMA_HANDLERS.trans_CheckData.computeOutputSchema([['a', 'b']]), ['a', 'b']);
        assert.strictEqual(w.SCHEMA_HANDLERS.trans_CheckData.validateParams([['a']], {}), true);
    });

    console.log('\n' + passed + ' ok, ' + failed + ' fallos');
    process.exit(failed ? 1 : 0);
})();
