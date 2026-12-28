# -*- coding: utf-8 -*-
"""Información detallada de las capas (gvsigol_services.detailed_info). Sin base de datos ni red."""
import json
from types import SimpleNamespace

from django.http import QueryDict
from django.test import SimpleTestCase
from django.utils import translation

from gvsigol_services import detailed_info as di

CONF = repr({'fields': [
    {'name': 'nombre', 'title-es': 'Nombre', 'title-en': 'Name'},
    {'name': 'codbarrio', 'title-es': 'Código de barrio'},
    {'name': 'ogc_fid', 'title-es': 'ogc_fid'},
]})

GUIDED = {
    'mode': 'guided',
    'description': 'Barrios de la ciudad.\n\nMás en https://example.org/barrios.',
    'source': 'Ayuntamiento',
    'license': 'CC BY 4.0',
    'updated': '2026-03-01',
    'frequency': 'annually',
    'contact': 'sig@example.org',
    'url': 'https://example.org',
    'fields': [
        {'name': 'nombre', 'description': 'Nombre oficial', 'show': True},
        {'name': 'codbarrio', 'description': '', 'show': True},
        {'name': 'ogc_fid', 'description': 'Interno', 'show': False},
    ],
}


def post(**values):
    q = QueryDict(mutable=True)
    for k, v in values.items():
        q[k] = v
    return q


class SanitizeTests(SimpleTestCase):

    def test_html_legitimo_no_se_toca(self):
        # Ni se re-serializa: estilos, tablas, iframes y clases de Bootstrap tal cual
        html = ('<div class="col-md-12"> \n\t <h2>Título</h2><table style="width: 100%"><tr>'
                '<td style="padding: 8px">x</td></tr></table>'
                '<iframe width="800" height="600" src="/media/x.html" frameborder="0"></iframe></div>')
        self.assertEqual(di.sanitize_html(html), (html, False))
        for value in (None, '', 'null'):
            self.assertEqual(di.sanitize_html(value), (value, False))

    def test_quita_lo_peligroso_y_conserva_el_resto(self):
        html = ('<div style="color: red" onclick="alert(1)"><p>Hola</p><script>alert(2)</script>'
                '<a href="javascript:alert(3)">x</a><a href="https://ok.es" target="_blank">ok</a>'
                '<img src="https://ok.es/a.png" onerror="alert(4)"></div>')
        clean, changed = di.sanitize_html(html)
        self.assertTrue(changed)
        for bad in ('onclick', '<script', 'alert(2)', 'javascript:', 'onerror'):
            self.assertNotIn(bad, clean)
        for good in ('style="color: red"', '<p>Hola</p>', 'href="https://ok.es"', 'target="_blank"',
                     'src="https://ok.es/a.png"'):
            self.assertIn(good, clean)

    def test_otras_vias(self):
        for html in ('<iframe srcdoc="&lt;script&gt;"></iframe>', '<meta http-equiv="refresh" content="0">',
                     '<object data="x"></object>', '<a href="vbscript:x">a</a>',
                     '<a href="data:text/html;base64,xx">a</a>'):
            clean, changed = di.sanitize_html(html)
            self.assertTrue(changed, html)
            for bad in ('srcdoc', '<meta', '<object', 'vbscript:', 'data:text/html'):
                self.assertNotIn(bad, clean)


class NormalizeTests(SimpleTestCase):

    def test_sin_ficha(self):
        for raw in (None, '', 'roto', '[]', '"x"'):
            self.assertIsNone(di.normalize(raw))

    def test_normaliza_y_descarta(self):
        data = di.normalize(json.dumps({
            'mode': 'otro', 'description': '  Hola\r\nadiós  ', 'source': 'A' * 400,
            'updated': '01/03/2026', 'frequency': 'cada rato', 'url': 'javascript:alert(1)',
            'contact': ' x ', 'extra': 'fuera',
            'fields': [{'name': 'ok', 'description': ' d ', 'show': False}, {'name': 'ok'},
                       {'name': 'mal nombre'}, {'name': '1x'}, 'no'],
        }))
        self.assertEqual(data['mode'], 'guided')
        self.assertEqual(data['description'], 'Hola\nadiós')
        self.assertEqual(len(data['source']), 300)
        self.assertEqual((data['updated'], data['frequency'], data['url'], data['contact']), ('', '', '', 'x'))
        self.assertNotIn('extra', data)
        self.assertEqual(data['fields'], [{'name': 'ok', 'description': 'd', 'show': False}])

    def test_ida_y_vuelta(self):
        data = di.normalize(GUIDED)
        self.assertEqual(di.normalize(di.to_json(data)), data)
        self.assertIsNone(di.to_json(None))


class RenderTests(SimpleTestCase):

    def test_html_de_la_ficha(self):
        layer = SimpleNamespace(conf=CONF)
        with translation.override('es'):
            html = di.render_html(di.normalize(GUIDED), layer)
        self.assertIn('<p>Barrios de la ciudad.</p>', html)
        self.assertIn('<a href="https://example.org/barrios" target="_blank" rel="noopener noreferrer">'
                      'https://example.org/barrios</a>.', html)
        self.assertIn('<a href="mailto:sig@example.org">', html)
        self.assertIn('<dt>Nombre</dt>', html)
        self.assertIn('<dd>Nombre oficial</dd>', html)
        self.assertIn('<dt>Código de barrio</dt>', html)
        self.assertNotIn('Interno', html)  # campo oculto
        # Lo generado no necesita limpieza
        self.assertEqual(di.sanitize_html(html), (html, False))

    def test_escapa_el_texto(self):
        data = di.normalize({'description': '<script>alert(1)</script> "x"', 'source': '<b>a</b>',
                             'fields': [{'name': 'f', 'description': '<img src=x onerror=y>'}]})
        html = di.render_html(data)
        self.assertNotIn('<script>', html)
        self.assertNotIn('<b>', html)
        self.assertNotIn('<img', html)
        self.assertIn('&lt;script&gt;', html)

    def test_titulos_por_idioma(self):
        layer = SimpleNamespace(conf=CONF)
        self.assertEqual(di.field_titles(layer, 'en')['nombre'], 'Name')
        self.assertEqual(di.field_titles(layer, 'en')['codbarrio'], 'Código de barrio')  # sin inglés
        self.assertEqual(di.field_titles(SimpleNamespace(conf='roto'), 'es'), {})

    def test_html_de_una_ficha_en_modo_html(self):
        self.assertEqual(di.render_html(di.normalize({'mode': 'html', 'description': 'x'})), '')


class HasContentTests(SimpleTestCase):

    def layer(self, enabled=True, html=None, data=None):
        return SimpleNamespace(detailed_info_enabled=enabled, detailed_info_html=html,
                               detailed_info_sheet=SimpleNamespace(data=json.dumps(data) if data else None), conf=CONF)

    def test_html_vacio_o_de_ejemplo(self):
        sample_es = ('<div class="col-md-12"> \n\t <h2>Título de la capa</h2> \n\t '
                     '<p>Descripción de la capa</p> \n</div> \n')
        sample_en = '<div class="col-md-12"><h2>Layer title</h2><p>Layer description</p></div>'
        for html in (None, '', '   ', 'null', sample_es, sample_en, '<div> </div>'):
            self.assertFalse(di.has_content(self.layer(html=html)), html)

    def test_html_con_contenido(self):
        for html in ('<p>Barrios</p>', '<h2>Título de la capa</h2><p>Con datos reales</p>',
                     '<iframe src="/media/x.html"></iframe>', '<img src="a.png">'):
            self.assertTrue(di.has_content(self.layer(html=html)), html)

    def test_desactivada(self):
        self.assertFalse(di.has_content(self.layer(enabled=False, html='<p>Barrios</p>')))

    def test_ficha_guiada(self):
        self.assertTrue(di.has_content(self.layer(data=GUIDED)))
        vacia = {'mode': 'guided', 'fields': [{'name': 'nombre', 'description': '', 'show': True}]}
        self.assertFalse(di.has_content(self.layer(data=vacia, html='<p>viejo</p>')))
        # En modo HTML manda el HTML
        self.assertTrue(di.has_content(self.layer(data={'mode': 'html'}, html='<p>Barrios</p>')))


class FromPostTests(SimpleTestCase):

    def test_formulario_anterior(self):
        layer = SimpleNamespace(detailed_info_sheet=SimpleNamespace(data='{"mode": "guided"}'), conf=CONF)
        values = di.from_post(post(detailed_info_enabled='on', detailed_info_button_title='Info',
                                   detailed_info_html='<p onclick="x()">Hola</p>'), layer)
        self.assertEqual(values[:2], (True, 'Info'))
        self.assertNotIn('onclick', values[2])
        self.assertIn('Hola', values[2])
        self.assertEqual(values[3], '{"mode": "guided"}')  # la ficha que tenía se conserva
        # HTML legítimo: tal cual
        html = '<div class="col-md-12"><h2>T</h2></div>'
        self.assertEqual(di.from_post(post(detailed_info_html=html))[:3], (False, None, html))

    def test_ficha_guiada(self):
        layer = SimpleNamespace(conf=CONF)
        with translation.override('es'):
            enabled, _title, html, data = di.from_post(
                post(detailed_info_enabled='on', detailed_info=json.dumps(GUIDED),
                     detailed_info_html='<p>se ignora</p>'), layer)
        self.assertTrue(enabled)
        self.assertIn('<dt>Nombre</dt>', html)
        self.assertNotIn('se ignora', html)
        self.assertEqual(json.loads(data)['fields'][0]['name'], 'nombre')

    def test_modo_html(self):
        enabled, _title, html, data = di.from_post(post(
            detailed_info=json.dumps({'mode': 'html', 'description': 'se guarda'}),
            detailed_info_html='<p>Mío</p><script>x</script>'))
        self.assertFalse(enabled)
        self.assertIn('<p>Mío</p>', html)
        self.assertNotIn('<script', html)
        self.assertEqual(json.loads(data)['description'], 'se guarda')

    def test_ficha_invalida_es_como_el_formulario_anterior(self):
        layer = SimpleNamespace(detailed_info_sheet=SimpleNamespace(data='{"mode": "html"}'), conf=CONF)
        values = di.from_post(post(detailed_info='roto', detailed_info_html='<p>H</p>'), layer)
        self.assertEqual(values[2:], ('<p>H</p>', '{"mode": "html"}'))


class ViewerPayloadTests(SimpleTestCase):

    def layer(self, enabled=True, html=None, data=None):
        sheet = SimpleNamespace(data=json.dumps(data)) if data else None
        return SimpleNamespace(pk=1, detailed_info_enabled=enabled, detailed_info_html=html,
                               detailed_info_sheet=sheet, conf=CONF)

    def test_desactivada_o_vacia(self):
        empty = {'enabled': False, 'html': '', 'sheet': None}
        self.assertEqual(di.viewer_payload(self.layer(enabled=False, html='<p>Algo</p>')), empty)
        self.assertEqual(di.viewer_payload(self.layer(html='')), empty)
        self.assertEqual(di.viewer_payload(self.layer(html='null')), empty)

    def test_html_limpio(self):
        out = di.viewer_payload(self.layer(html='<p onclick="x()">Hola</p><script>alert(1)</script>'))
        self.assertTrue(out['enabled'])
        self.assertIsNone(out['sheet'])
        self.assertIn('Hola', out['html'])
        self.assertNotIn('script', out['html'])
        self.assertNotIn('onclick', out['html'])

    def test_ficha_guiada_en_el_idioma_pedido(self):
        out = di.viewer_payload(self.layer(data=GUIDED), 'en')
        self.assertTrue(out['enabled'])
        sheet = out['sheet']
        self.assertEqual(sheet['mode'], 'guided')
        self.assertEqual([f['title'] for f in sheet['fields']], ['Name', 'Código de barrio'])
        self.assertEqual(sheet['meta'][0], {'label': 'Source', 'value_html': 'Ayuntamiento'})
        self.assertIn('https://example.org/barrios', sheet['description_html'])
        self.assertIn('<dt>Name</dt>', out['html'])

    def test_idioma_de_cabecera_http(self):
        out = di.viewer_payload(self.layer(data=GUIDED), 'es,en;q=0.9')
        self.assertEqual(out['sheet']['fields'][0]['title'], 'Nombre')

    def test_nunca_lanza(self):
        layer = self.layer(data=GUIDED)
        layer.conf = object()  # conf ilegible: títulos = nombres de campo
        self.assertTrue(di.viewer_payload(layer)['enabled'])
        self.assertEqual(di.viewer_payload(None), {'enabled': False, 'html': '', 'sheet': None})


class FormContextTests(SimpleTestCase):

    def layer(self, html=None, data=None, abstract='Resumen'):
        sheet = SimpleNamespace(data=json.dumps(data)) if data else None
        conf = repr({'fields': [
            {'name': 'ogc_fid', 'title-es': 'ogc_fid'},
            {'name': 'nombre', 'title-es': 'Nombre', 'title-en': 'Name'},
            {'name': 'oculto', 'title-es': 'Oculto', 'visible': False},
        ]})
        return SimpleNamespace(pk=1, detailed_info_html=html, detailed_info_sheet=sheet,
                               conf=conf, abstract=abstract)

    def test_capa_nueva(self):
        ctx = di.form_context()
        self.assertEqual(ctx['initial']['mode'], 'guided')
        self.assertEqual(ctx['initial']['fields'], [])
        self.assertFalse(ctx['has_layer_fields'])
        self.assertEqual(len(ctx['frequencies']), len(di.FREQUENCIES))

    def test_capa_con_html_propio_empieza_en_html(self):
        self.assertEqual(di.form_context(self.layer(html='<p>Mío</p>'))['initial']['mode'], 'html')

    def test_capa_con_ejemplo_empieza_en_guiada(self):
        sample = '<div class="col-md-12"><h2>Título de la capa</h2><p>Descripción de la capa</p></div>'
        self.assertEqual(di.form_context(self.layer(html=sample))['initial']['mode'], 'guided')

    def test_campos_por_defecto(self):
        with translation.override('es'):
            ctx = di.form_context(self.layer())
        rows = {f['name']: f for f in ctx['initial']['fields']}
        self.assertEqual(list(rows), ['ogc_fid', 'nombre', 'oculto'])
        self.assertFalse(rows['ogc_fid']['show'])
        self.assertTrue(rows['nombre']['show'])
        self.assertFalse(rows['oculto']['show'])
        self.assertEqual(rows['nombre']['title'], 'Nombre')
        self.assertEqual(ctx['abstract'], 'Resumen')

    def test_ficha_guardada_y_enviada(self):
        data = {'mode': 'guided', 'description': 'Guardada',
                'fields': [{'name': 'ogc_fid', 'description': 'Clave', 'show': True}]}
        ctx = di.form_context(self.layer(data=data))
        self.assertEqual(ctx['initial']['description'], 'Guardada')
        self.assertTrue(ctx['initial']['fields'][0]['show'])
        self.assertEqual(ctx['initial']['fields'][0]['description'], 'Clave')
        posted = json.dumps({'mode': 'html', 'description': 'Enviada'})
        self.assertEqual(di.form_context(self.layer(data=data), posted)['initial']['description'], 'Enviada')

    def test_lo_que_envia_el_formulario(self):
        # Forma exacta del JSON de golDetailedInfoForm.js
        sent = {'v': 1, 'mode': 'guided', 'description': 'Hola', 'source': '', 'license': 'CC BY 4.0',
                'updated': '2026-12-01', 'frequency': 'monthly', 'contact': '', 'url': '',
                'fields': [{'name': 'nombre', 'description': '', 'show': True}]}
        values = di.from_post(post(detailed_info_enabled='on', detailed_info=json.dumps(sent),
                                   detailed_info_html='<p>viejo</p>'), self.layer())
        self.assertTrue(values[0])
        self.assertIn('<p>Hola</p>', values[2])
        self.assertNotIn('viejo', values[2])
        self.assertEqual(json.loads(values[3])['license'], 'CC BY 4.0')
