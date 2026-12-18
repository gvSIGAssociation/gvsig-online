# -*- coding: utf-8 -*-
"""
Nodo «Datos catastrales» (trans_CadastralData) y su módulo catastro_data.

- CatastroDataTest: extracción de las respuestas de Consulta_DNPRC (urbano, rústico con cultivos, varios
  inmuebles y error), referencias, campos, resumen y petición con reintento. Sin red ni base de datos.
- CadastralDataViewTest: vista de la ventana del nodo (catálogo y prueba), con Catastro simulado.
- CadastralDataIntegrationTest: el nodo completo contra la BD del ETL, con Catastro simulado. No se ejecuta
  por defecto: escribe tablas con el prefijo "zzit_" (las borra al terminar). Para lanzarlo:
      GEOETL_INTEGRATION=1 python manage.py test gvsigol_plugin_geoetl.tests.test_cadastral_data

Las respuestas XML son sintéticas (misma estructura que las reales, datos inventados).
"""
import json
import os
import unittest
from unittest import mock

import requests
from django.test import RequestFactory, SimpleTestCase

from gvsigol_plugin_geoetl import catastro_data as cd

NS = 'xmlns="http://www.catastro.meh.es/"'

URBAN = ('<consulta_dnp %s><control><cudnp>1</cudnp><cucons>2</cucons><cucul>0</cucul></control>'
         '<bico><bi><idbi><cn>UR</cn><rc><pc1>1234567</pc1><pc2>AB1234C</pc2><car>0003</car><cc1>X</cc1>'
         '<cc2>Y</cc2></rc></idbi><dt><loine><cp>46</cp><cm>7</cm></loine><np>VALENCIA</np><nm>PUEBLO</nm>'
         '<locs><lous><lourb><dir><cv>1</cv><tv>CL</tv><nv>MAYOR</nv><pnp>5</pnp></dir>'
         '<loint><es>1</es><pt>02</pt><pu>B</pu></loint><dp>46000</dp></lourb></lous></locs></dt>'
         '<ldt>CL MAYOR 5 Es:1 Pl:02 Pt:B</ldt><debi><luso>Residencial</luso><sfc>115</sfc>'
         '<cpt>12,500000</cpt><ant>1990</ant></debi></bi>'
         '<finca><ldt>CL MAYOR 5 PUEBLO</ldt><ltp>Parcela con varios inmuebles</ltp><dff><ss>300</ss></dff>'
         '<infgraf><igraf>https://example.org/mapa</igraf></infgraf></finca>'
         '<lcons><cons><lcd>VIVIENDA</lcd><dfcons><stl>100</stl></dfcons></cons>'
         '<cons><lcd>TRASTERO</lcd><dfcons><stl>15</stl></dfcons></cons></lcons></bico></consulta_dnp>' % NS)

RUSTIC = ('<consulta_dnp %s><control><cudnp>1</cudnp></control>'
          '<bico><bi><idbi><cn>RU</cn><rc><pc1>46001A0</pc1><pc2>0200003</pc2><car>0000</car><cc1>Q</cc1>'
          '<cc2>W</cc2></rc></idbi><dt><loine><cp>46</cp><cm>1</cm></loine><np>VALENCIA</np><nm>ALDEA</nm>'
          '<locs><lors><lorus><cpp><cpo>2</cpo><cpa>3</cpa></cpp><npa>EL PRADO</npa></lorus></lors></locs>'
          '</dt><debi><luso>Agrario</luso><sfc>40</sfc><ant>1950</ant></debi></bi>'
          '<finca><ltp>Parcela rústica</ltp><dff><ss>10000</ss></dff></finca>'
          '<lspr><spr><cspr>a</cspr><dspr><ccc>C-</ccc><dcc>LABOR</dcc><ip>02</ip><ssp>6000</ssp></dspr></spr>'
          '<spr><cspr>b</cspr><dspr><ccc>MT</ccc><dcc>MATORRAL</dcc><ip>01</ip><ssp>4000</ssp></dspr></spr>'
          '</lspr></bico></consulta_dnp>' % NS)

MANY = ('<consulta_dnp %s><control><cudnp>2</cudnp></control><lrcdnp>'
        '<rcdnp><rc><pc1>1234567</pc1><pc2>AB1234C</pc2><car>0001</car><cc1>A</cc1><cc2>B</cc2></rc>'
        '<dt><np>VALENCIA</np><nm>PUEBLO</nm></dt><debi><luso>Residencial</luso><sfc>80</sfc><ant>1990</ant></debi>'
        '</rcdnp>'
        '<rcdnp><rc><pc1>1234567</pc1><pc2>AB1234C</pc2><car>0002</car><cc1>C</cc1><cc2>D</cc2></rc>'
        '<dt><np>VALENCIA</np><nm>PUEBLO</nm></dt><debi><luso>Comercial</luso><sfc>20</sfc><ant>1985</ant></debi>'
        '</rcdnp></lrcdnp></consulta_dnp>' % NS)

ERROR = ('<consulta_dnp %s><control><cuerr>1</cuerr></control><lerr><err><cod>4</cod>'
         '<des>LA REFERENCIA CATASTRAL NO ESTÁ CORRECTAMENTE FORMADA</des></err></lerr></consulta_dnp>' % NS)

URBAN_REF = '1234567AB1234C0003XY'


def fields(*keys):
    return cd.normalize_fields([{'key': k, 'column': k} for k in keys])


class CatastroDataTest(SimpleTestCase):

    def test_extract_refs(self):
        self.assertEqual(cd.extract_refs('1234567 AB1234C 0003 XY'), [URBAN_REF])
        self.assertEqual(cd.extract_refs('1234567AB1234C0003XY | PUEBLO | CALLEMAYORDELPUEBLO; 46001a00200003'),
                         [URBAN_REF, '46001A00200003'])
        self.assertEqual(cd.extract_refs('CALLEMAYORDELPUEBLOS'), [])
        self.assertEqual(cd.extract_refs(None), [])
        self.assertEqual(cd.extract_refs('%s; %s' % (URBAN_REF, URBAN_REF)), [URBAN_REF])

    def test_extract_refs_separators(self):
        other = '0367001XJ0106E0005TA'
        both = [URBAN_REF, other]
        for sep in (';', '; ', ',', ' | ', '/', ' / ', ' ', '   ', '\t', '\n', ' ;  '):
            self.assertEqual(cd.extract_refs(URBAN_REF + sep + other), both, repr(sep))
        # Partidas en grupos y separadas solo por espacios
        self.assertEqual(cd.extract_refs('1234567 AB1234C 0003 XY 0367001 XJ0106E 0005 TA'), both)
        self.assertEqual(cd.extract_refs('1234567-AB1234C-0003-XY / RC:0367001 XJ0106E 0005 TA'), both)
        # Palabras sueltas entre referencias («y», «(PARTE)»): se ignoran
        self.assertEqual(cd.extract_refs('( %s y %s)' % (URBAN_REF, other)), both)
        self.assertEqual(cd.extract_refs('%s (PARTE)' % URBAN_REF), [URBAN_REF])
        # Parcela (14) seguida de otra referencia
        self.assertEqual(cd.extract_refs('46001A00200003 ' + URBAN_REF), ['46001A00200003', URBAN_REF])
        self.assertEqual(cd.extract_refs('1234567AB1234C 0367001XJ0106E0005TA'),
                         ['1234567AB1234C', other])

    def test_normalize_fields(self):
        self.assertEqual(cd.normalize_fields([{'key': 'sup_const', 'column': 'sup_catas'}]),
                         [{'key': 'sup_const', 'path': None, 'column': 'sup_catas', 'type': cd.NUMBER}])
        self.assertEqual(cd.normalize_fields([{'path': '/bico/bi/debi/sfc/', 'column': 'x'}])[0]['path'],
                         'bico/bi/debi/sfc')
        for bad in ([], None, [{'key': 'nope', 'column': 'a'}], [{'key': 'uso', 'column': '1a'}],
                    [{'key': 'uso', 'column': 'a'}, {'key': 'ant', 'column': 'A'}],
                    [{'path': "bico/../x';", 'column': 'a'}], [{'column': 'a'}]):
            with self.assertRaises(ValueError):
                cd.normalize_fields(bad)

    def test_urban(self):
        root = cd.parse(URBAN.encode('utf-8'))
        values = cd.extract(root, fields('clase', 'refcat', 'cod_ine', 'direccion', 'planta', 'sup_const',
                                         'coef_part', 'anyo_const', 'sup_suelo', 'n_constr', 'sup_constr',
                                         'det_constr', 'n_cultivos', 'n_inmueb', 'error_cat'))
        self.assertEqual(values['clase'], 'UR')
        self.assertEqual(values['refcat'], URBAN_REF)
        self.assertEqual(values['cod_ine'], '46007')
        self.assertEqual(values['direccion'], 'CL MAYOR 5 Es:1 Pl:02 Pt:B')
        self.assertEqual(values['planta'], '02')
        self.assertEqual(values['sup_const'], 115.0)
        self.assertEqual(values['coef_part'], 12.5)
        self.assertEqual(values['anyo_const'], 1990.0)
        self.assertEqual(values['sup_suelo'], 300.0)
        self.assertEqual(values['n_constr'], 2.0)
        self.assertEqual(values['sup_constr'], 115.0)
        self.assertEqual(values['det_constr'], 'VIVIENDA: 100 m²; TRASTERO: 15 m²')
        self.assertIsNone(values['n_cultivos'])
        self.assertEqual(values['n_inmueb'], 1.0)
        self.assertIsNone(values['error_cat'])

    def test_rustic_with_crops(self):
        root = cd.parse(RUSTIC.encode('utf-8'))
        values = cd.extract(root, fields('clase', 'poligono', 'parcela', 'paraje', 'sup_const', 'sup_suelo',
                                         'n_cultivos', 'sup_cultiv', 'det_cultiv', 'n_constr'))
        self.assertEqual(values['clase'], 'RU')
        self.assertEqual((values['poligono'], values['parcela'], values['paraje']), ('2', '3', 'EL PRADO'))
        self.assertEqual(values['sup_const'], 40.0)
        self.assertEqual(values['sup_suelo'], 10000.0)
        self.assertEqual(values['n_cultivos'], 2.0)
        self.assertEqual(values['sup_cultiv'], 10000.0)
        self.assertEqual(values['det_cultiv'], 'LABOR: 6000 m²; MATORRAL: 4000 m²')
        self.assertEqual(values['n_constr'], 0.0)

    def test_many_properties_are_summarised(self):
        root = cd.parse(MANY.encode('utf-8'))
        values = cd.extract(root, fields('clase', 'refcat', 'uso', 'sup_const', 'anyo_const', 'municipio',
                                         'sup_suelo', 'n_inmueb'))
        self.assertEqual(values['clase'], 'UR')                  # deducida de la referencia
        self.assertEqual(values['refcat'], '1234567AB1234C0001AB; 1234567AB1234C0002CD')
        self.assertEqual(values['uso'], 'Residencial; Comercial')
        self.assertEqual(values['sup_const'], 100.0)
        self.assertEqual(values['anyo_const'], 1985.0)           # el más antiguo
        self.assertEqual(values['municipio'], 'PUEBLO')          # sin repetir
        self.assertIsNone(values['sup_suelo'])                   # Catastro no la da en la lista
        self.assertEqual(values['n_inmueb'], 2.0)

    def test_to_number(self):
        self.assertEqual(cd.to_number('115'), 115.0)
        self.assertEqual(cd.to_number('0'), 0.0)
        self.assertEqual(cd.to_number('91,65'), 91.65)
        self.assertEqual(cd.to_number('19,400000'), 19.4)
        self.assertEqual(cd.to_number('1.5'), 1.5)                  # no son grupos de miles
        self.assertEqual(cd.to_number('1.611'), 1611.0)             # punto de miles (lista lrcdnp)
        self.assertEqual(cd.to_number('4.454.203'), 4454203.0)
        self.assertEqual(cd.to_number('12.345,5'), 12345.5)
        self.assertEqual(cd.to_number(' 1.116 '), 1116.0)
        self.assertEqual(cd.to_number(1611), 1611.0)
        self.assertIsNone(cd.to_number('1.61.1'))
        self.assertIsNone(cd.to_number('abc'))
        self.assertIsNone(cd.to_number(None))

    def test_many_properties_thousands_separator(self):
        # Formato real de Catastro (02900A002000050000JY por parcela): «1.611» en la lista = 1611 m²
        xml = MANY.replace('<sfc>80</sfc>', '<sfc>1.611</sfc>')
        values = cd.extract(cd.parse(xml.encode('utf-8')), fields('sup_const'))
        self.assertEqual(values['sup_const'], 1631.0)

    def test_error(self):
        root = cd.parse(ERROR.encode('utf-8'))
        values = cd.extract(root, fields('sup_const', 'error_cat'))
        self.assertIsNone(values['sup_const'])
        self.assertIn('CORRECTAMENTE', values['error_cat'])

    def test_free_paths(self):
        root = cd.parse(URBAN.encode('utf-8'))
        paths = dict(cd.leaf_paths(root))
        self.assertEqual(paths['bico/bi/debi/sfc'], '115')
        self.assertEqual(paths['bico/lcons/cons/lcd'], 'VIVIENDA')     # una vez, con el primer valor
        field = cd.normalize_fields([{'path': 'bico/lcons/cons/lcd', 'column': 'usos'}])
        self.assertEqual(cd.extract(root, field), {'usos': 'VIVIENDA; TRASTERO'})

    def test_combine_rows(self):
        f = fields('sup_const', 'uso', 'anyo_const')
        rows = [{'sup_const': 10.0, 'uso': 'A', 'anyo_const': 2000.0},
                {'sup_const': 5.0, 'uso': 'B', 'anyo_const': 1990.0},
                {'sup_const': None, 'uso': 'A', 'anyo_const': None}]
        self.assertEqual(cd.combine(rows, f), {'sup_const': 15.0, 'uso': 'A; B', 'anyo_const': 1990.0})
        self.assertEqual(cd.combine([], f), {'sup_const': None, 'uso': None, 'anyo_const': None})

    # Referencias de ejemplo: A y B son parcelas distintas; A1/A2 son pisos de A
    A, B = '1234567AB1234C', '7654321AB1234C'
    A1, A2, B1 = A + '0001XX', A + '0002YY', B + '0001ZZ'

    def test_combine_parcel_once_same_parcel(self):
        f = fields('sup_suelo', 'sup_constr', 'n_constr', 'sup_const')
        rows = [{'sup_suelo': 784.0, 'sup_constr': 900.0, 'n_constr': 3.0, 'sup_const': 115.0},
                {'sup_suelo': 784.0, 'sup_constr': 900.0, 'n_constr': 3.0, 'sup_const': 96.0}]
        self.assertEqual(cd.combine(rows, f, refs=[self.A1, self.A2]),
                         {'sup_suelo': 784.0, 'sup_constr': 900.0, 'n_constr': 3.0, 'sup_const': 211.0})

    def test_combine_parcel_once_distinct_parcels(self):
        f = fields('sup_suelo', 'sup_const')
        rows = [{'sup_suelo': 79.0, 'sup_const': 60.0}, {'sup_suelo': 38.0, 'sup_const': 30.0}]
        self.assertEqual(cd.combine(rows, f, refs=[self.A1, self.B1]), {'sup_suelo': 117.0, 'sup_const': 90.0})

    def test_combine_parcel_once_mixed(self):
        f = fields('sup_suelo', 'tipo_finca')
        rows = [{'sup_suelo': 784.0, 'tipo_finca': 'DH'}, {'sup_suelo': 784.0, 'tipo_finca': 'DH'},
                {'sup_suelo': 38.0, 'tipo_finca': 'Sin DH'}]
        self.assertEqual(cd.combine(rows, f, refs=[self.A1, self.A2, self.B1]),
                         {'sup_suelo': 822.0, 'tipo_finca': 'DH; Sin DH'})

    def test_combine_parcel_ref_covers_unit_ref(self):
        # La de 14 (división horizontal: lista sin finca) ya trae todos los pisos; la de 20 aporta el suelo
        f = fields('sup_suelo', 'sup_const', 'n_inmueb')
        rows = [{'sup_suelo': None, 'sup_const': 634.0, 'n_inmueb': 6.0},
                {'sup_suelo': 784.0, 'sup_const': 115.0, 'n_inmueb': 1.0}]
        self.assertEqual(cd.combine(rows, f, refs=[self.A, self.A1]),
                         {'sup_suelo': 784.0, 'sup_const': 634.0, 'n_inmueb': 6.0})
        # Una de 20 de otra parcela sí se suma
        rows.append({'sup_suelo': 38.0, 'sup_const': 30.0, 'n_inmueb': 1.0})
        self.assertEqual(cd.combine(rows, f, refs=[self.A, self.A1, self.B1]),
                         {'sup_suelo': 822.0, 'sup_const': 664.0, 'n_inmueb': 7.0})

    def test_combine_without_refs_keeps_old_behaviour(self):
        f = fields('sup_suelo')
        rows = [{'sup_suelo': 784.0}, {'sup_suelo': 784.0}]
        self.assertEqual(cd.combine(rows, f), {'sup_suelo': 1568.0})
        with self.assertRaises(ValueError):
            cd.combine(rows, f, refs=[self.A1])

    def test_fetch_retries_server_errors(self):
        session = mock.Mock()
        session.get.side_effect = [mock.Mock(status_code=503), mock.Mock(status_code=200, content=URBAN.encode())]
        with mock.patch.object(cd.time, 'sleep'):
            root = cd.fetch(URBAN_REF, session=session)
        self.assertEqual(cd.extract(root, fields('sup_const'))['sup_const'], 115.0)
        self.assertEqual(session.get.call_args[1]['params'], {'RefCat': URBAN_REF})
        self.assertTrue(session.get.call_args[0][0].endswith('/COVCCallejero.svc/rest/Consulta_DNPRC'))

    def test_fetch_errors(self):
        with self.assertRaises(ValueError):
            cd.fetch('NO-ES-UNA-REF')
        session = mock.Mock()
        session.get.side_effect = requests.ConnectionError('sin red')
        with mock.patch.object(cd.time, 'sleep'), self.assertRaises(cd.CatastroError):
            cd.fetch(URBAN_REF, session=session)
        self.assertEqual(session.get.call_count, cd.ATTEMPTS)

    def test_catalog_for_client(self):
        catalog = cd.catalog_for_client()
        self.assertEqual(len(catalog), len(cd.CATALOG))
        self.assertTrue(all(set(item) == {'key', 'label', 'type', 'group', 'scope'} for item in catalog))
        self.assertTrue(all(len(item['key']) <= 10 for item in catalog))      # nombres válidos para Shape


class CadastralDataViewTest(SimpleTestCase):

    def call(self, data, staff=True):
        from gvsigol_plugin_geoetl import views
        request = RequestFactory().post('/gvsigonline/etl/etl_cadastral_data/', data)
        request.user = mock.Mock(is_authenticated=True, is_staff=staff, is_superuser=False)
        return views.etl_cadastral_data(request)

    def test_catalog_only(self):
        with mock.patch.object(cd, 'fetch') as fetch:
            data = json.loads(self.call({}).content)
        fetch.assert_not_called()
        self.assertIsNone(data['probe'])
        self.assertEqual(len(data['catalog']), len(cd.CATALOG))
        self.assertIn('group_label', data['catalog'][0])

    def test_probe(self):
        from gvsigol_plugin_geoetl import etl_tasks
        with mock.patch.object(etl_tasks, 'reserve_cadastral_request', return_value=0.0), \
                mock.patch.object(cd, 'fetch', return_value=cd.parse(RUSTIC.encode())) as fetch:
            data = json.loads(self.call({'ref': ' 46001a0 0200003 0000 qw '}).content)
        fetch.assert_called_once_with('46001A002000030000QW')
        probe = data['probe']
        self.assertEqual(probe['classes'], ['RU'])
        self.assertEqual(probe['values']['sup_cultiv'], 10000.0)
        self.assertIn({'path': 'bico/lspr/spr/dspr/dcc', 'value': 'LABOR'}, probe['paths'])

    def test_probe_bad_reference_and_quota(self):
        from gvsigol_plugin_geoetl import etl_tasks
        with mock.patch.object(cd, 'fetch') as fetch:
            self.assertIn('error', json.loads(self.call({'ref': 'XYZ'}).content)['probe'])
            with mock.patch.object(etl_tasks, 'reserve_cadastral_request', return_value=60.0):
                self.assertIn('error', json.loads(self.call({'ref': URBAN_REF}).content)['probe'])
        fetch.assert_not_called()

    def test_not_staff(self):
        with mock.patch.object(cd, 'fetch') as fetch:
            response = self.call({'ref': URBAN_REF}, staff=False)
        fetch.assert_not_called()
        self.assertNotIn(b'catalog', response.content)


try:
    import psycopg2
    from gvsigol_plugin_geoetl import etl_tasks
    from gvsigol_plugin_geoetl.settings import GEOETL_DB as DB
    DEPS = True
except ImportError:  # pragma: no cover
    DEPS = False

ENABLED = bool(os.environ.get('GEOETL_INTEGRATION'))
SRC = 'zzit_cadastral_origen'
DST = 'zzit_cadastral_destino'


@unittest.skipUnless(DEPS and ENABLED, 'Integración con la BD del ETL: lanzar con GEOETL_INTEGRATION=1')
class CadastralDataIntegrationTest(SimpleTestCase):

    def setUp(self):
        self.conn = psycopg2.connect(user=DB['user'], password=DB['password'], host=DB['host'], port=DB['port'],
                                     database=DB['database'])
        self.conn.autocommit = True
        self.cur = self.conn.cursor()
        self.schema = DB['schema']
        self.addCleanup(self._cleanup)
        self._cleanup(close=False)
        self.cur.execute('CREATE TABLE "%s"."%s" (id integer, rc text, sup_catas double precision)'
                         % (self.schema, SRC))
        self.cur.execute('INSERT INTO "%s"."%s" VALUES (1, %%s, 1), (2, %%s, 2), (3, NULL, 3), (4, %%s, 4)'
                         % (self.schema, SRC),
                         [URBAN_REF, '%s; 46001A00200003' % URBAN_REF, 'MALA0000000000ZZ'])

    def _cleanup(self, close=True):
        self.cur.execute('DROP TABLE IF EXISTS "%s"."%s", "%s"."%s"' % (self.schema, SRC, self.schema, DST))
        if close:
            self.conn.close()

    def test_node(self):
        responses = {URBAN_REF: URBAN, '46001A00200003': RUSTIC}
        calls = []

        def fake_fetch(ref, session=None):
            calls.append(ref)
            return cd.parse(responses.get(ref, ERROR).encode('utf-8'))

        dicc = {'id': DST, 'data': [SRC], 'attr': 'rc',
                'fields': [{'key': 'sup_const', 'column': 'sup_catas'}, {'key': 'uso', 'column': 'uso'},
                           {'path': 'bico/finca/dff/ss', 'column': 'suelo_txt'}]}
        with mock.patch.object(cd, 'fetch', side_effect=fake_fetch), \
                mock.patch.object(etl_tasks, 'reserve_cadastral_request', return_value=0.0), \
                mock.patch.object(etl_tasks, 'check_and_reset_cadastral_requests'):
            self.assertEqual(etl_tasks.trans_CadastralData(dicc), [DST])

        self.assertEqual(sorted(calls), sorted([URBAN_REF, '46001A00200003']))   # una petición por referencia
        self.cur.execute('SELECT column_name, data_type FROM information_schema.columns '
                         'WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position',
                         [self.schema, DST])
        self.assertEqual(self.cur.fetchall(), [('id', 'integer'), ('rc', 'text'), ('sup_catas', 'double precision'),
                                               ('uso', 'text'), ('suelo_txt', 'text')])
        self.cur.execute('SELECT id, sup_catas, uso, suelo_txt FROM "%s"."%s" ORDER BY id' % (self.schema, DST))
        self.assertEqual(self.cur.fetchall(), [
            (1, 115.0, 'Residencial', '300'),
            (2, 155.0, 'Residencial; Agrario', '300; 10000'),   # urbano + rústico: se suman
            (3, None, None, None),                               # sin referencia
            (4, None, None, None),                               # la «referencia» no tiene formato válido
        ])

    def test_reference_column_cannot_be_overwritten(self):
        dicc = {'id': DST, 'data': [SRC], 'attr': 'rc', 'fields': [{'key': 'refcat', 'column': 'rc'}]}
        with mock.patch.object(etl_tasks, 'check_and_reset_cadastral_requests'), \
                self.assertRaises(Exception):
            etl_tasks.trans_CadastralData(dicc)
