# -*- coding: utf-8 -*-
"""F2.5: el asistente sugiere la plantilla «Datos en tiempo real» con un botón (ETL_ASSISTANT_TEMPLATES).

El asistente no crea nada: la herramienta solo deja una tarjeta con un enlace al listado
(?template=realtime&name=…&url=…), donde el modal prueba la fuente y crea el proceso al pulsar Crear.
Sin el interruptor, ni el prompt ni las herramientas cambian.
"""
import json
import socket
from unittest import mock
from urllib.parse import parse_qs, urlparse

from django.test import SimpleTestCase, override_settings

from gvsigol_plugin_geoetl import settings as geoetl_settings
from gvsigol_plugin_geoetl.assistant import agent
from gvsigol_plugin_geoetl.assistant.catalog import load_catalog
from gvsigol_plugin_geoetl.assistant.context import AssistantContext
from gvsigol_plugin_geoetl.assistant.prompt import _TEMPLATES_RULES, system_prompt
from gvsigol_plugin_geoetl.assistant.template_suggest import suggest, template_note, templates_enabled
from gvsigol_plugin_geoetl.assistant.tools import build_tools

URL = 'https://geoportal.valencia.es/server/rest/services/OPENDATA/Trafico/MapServer/228/query?where=1%3D1&f=geojson'
REAL_GETADDRINFO = socket.getaddrinfo


def _public_dns(host, port, *args, **kwargs):
    """Sin red en los tests: los nombres resuelven a una IP pública; las IP literales, a sí mismas."""
    try:
        return REAL_GETADDRINFO(host, port, *args, **kwargs) if host[0].isdigit() or ':' in host else \
            [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', port))]
    except socket.gaierror:
        raise


def _context():
    return AssistantContext.from_payload({'is_superuser': True, 'is_staff': True, 'connections': [],
                                          'language': 'es'})


@mock.patch('gvsigol_plugin_geoetl.etl_security.socket.getaddrinfo', side_effect=_public_dns)
class SuggestTests(SimpleTestCase):

    def test_card_with_link_to_the_list(self, _dns):
        card, errors = suggest('realtime', '  Valenbisi  ', URL, 'number')
        self.assertEqual(errors, [])
        self.assertEqual(card['name'], 'Valenbisi')
        parsed = urlparse(card['href'])
        self.assertTrue(parsed.path.endswith('/etl/etl_workspace_list/'))
        self.assertFalse(parsed.netloc)                                   # siempre del propio servidor
        query = parse_qs(parsed.query)
        self.assertEqual(query, {'template': ['realtime'], 'name': ['Valenbisi'], 'url': [URL],
                                 'id_field': ['number']})

    def test_without_id_field(self, _dns):
        card, _ = suggest('REALTIME', 'Bicis', URL)
        self.assertNotIn('id_field', parse_qs(urlparse(card['href']).query))
        self.assertEqual(card['template'], 'realtime')

    def test_odd_id_field_is_dropped(self, _dns):
        card, errors = suggest('realtime', 'Bicis', URL, 'a"; drop table x')
        self.assertEqual(errors, [])
        self.assertEqual(card['id_field'], '')

    def test_errors_go_back_to_the_model(self, _dns):
        self.assertIn('Plantilla desconocida', suggest('otra', 'A', URL)[1][0])
        self.assertIn('Falta name', suggest('realtime', '', URL)[1][0])
        self.assertIn('Falta url', suggest('realtime', 'A', '')[1][0])
        self.assertIn('demasiado larga', suggest('realtime', 'A', 'https://e.com/' + 'x' * 2000)[1][0])
        self.assertIsNone(suggest('realtime', None, None)[0])

    def test_unsafe_urls_are_rejected(self, _dns):
        for url in ('file:///etc/passwd', 'ftp://example.com/a.json', 'http://10.0.0.1/a.json',
                    'http://127.0.0.1:8000/gvsigonline/', 'http://169.254.169.254/latest/meta-data/'):
            card, errors = suggest('realtime', 'A', url)
            self.assertIsNone(card, url)
            self.assertTrue(errors, url)

    def test_name_is_clipped(self, _dns):
        card, _ = suggest('realtime', 'n' * 300, URL)
        self.assertEqual(len(card['name']), 100)


class FlagTests(SimpleTestCase):

    def test_off_by_default(self):
        self.assertFalse(geoetl_settings.ETL_ASSISTANT_TEMPLATES)
        self.assertFalse(templates_enabled())

    def test_prompt_unchanged_without_the_flag(self):
        catalog = load_catalog()
        self.assertEqual(system_prompt(catalog, 'es'), system_prompt(catalog, 'es', templates=False))
        self.assertNotIn('suggest_template', system_prompt(catalog, 'es', questions=True, columns=True,
                                                            alternatives=True))

    def test_prompt_with_the_flag(self):
        catalog = load_catalog()
        prompt = system_prompt(catalog, 'es', questions=True, templates=True)
        self.assertIn('llama a suggest_template', prompt)
        self.assertNotIn('%', _TEMPLATES_RULES)
        self.assertEqual(prompt.count('{{'), system_prompt(catalog, 'es').count('{{'))
        # La regla va entre las intenciones, antes de la de los mensajes mezclados
        self.assertLess(prompt.index('- PLANTILLA:'), prompt.index('Si un mensaje mezcla intenciones'))

    def test_tool_only_with_the_list(self):
        names = [t.name for t in build_tools(_context(), load_catalog(), {}, None, None, [])]
        self.assertNotIn('suggest_template', names)
        names = [t.name for t in build_tools(_context(), load_catalog(), {}, None, None, [], suggested=[])]
        self.assertIn('suggest_template', names)


@mock.patch('gvsigol_plugin_geoetl.etl_security.socket.getaddrinfo', side_effect=_public_dns)
class ToolTests(SimpleTestCase):

    def tool(self, suggested):
        tools = {t.name: t for t in build_tools(_context(), load_catalog(), {}, None, None, [], suggested=suggested)}
        return tools['suggest_template']

    def test_registers_the_card(self, _dns):
        suggested = []
        out = json.loads(self.tool(suggested).invoke({'template': 'realtime', 'name': 'Valenbisi', 'url': URL}))
        self.assertTrue(out['accepted'])
        self.assertIn('no llames a propose_workspace', out['instruction'])
        self.assertEqual(suggested[0]['url'], URL)

    def test_rejects_without_registering(self, _dns):
        suggested = []
        out = json.loads(self.tool(suggested).invoke({'template': 'realtime', 'name': 'A',
                                                      'url': 'http://192.168.1.10/x'}))
        self.assertFalse(out['accepted'])
        self.assertIn('red interna', out['errors'][0])
        self.assertEqual(suggested, [])


class ScriptedExecutor:
    def __init__(self, tools, calls, output):
        self.tools = {t.name: t for t in tools}
        self.calls = calls
        self.output = output

    def invoke(self, payload, config=None):
        for name, args in self.calls:
            self.tools[name].invoke(args)
        return {'output': self.output}


SUGGEST = ('suggest_template', {'template': 'realtime', 'name': 'Valenbisi', 'url': URL})


@override_settings(LANGUAGE_CODE='es')
@mock.patch('gvsigol_plugin_geoetl.etl_security.socket.getaddrinfo', side_effect=_public_dns)
class RunTests(SimpleTestCase):

    def _run(self, flag, calls, reply='Te dejo la plantilla preparada.', next_steps=False):
        seen = {}

        def executor(llm, tools, prompt):
            seen['tools'] = [t.name for t in tools]
            seen['system'] = prompt.format_messages(input='x', chat_history=[], agent_scratchpad=[])[0].content
            usable = [(n, a) for n, a in calls if n in seen['tools']]
            seen['executor'] = ScriptedExecutor(tools, usable, reply)
            return seen['executor']
        with mock.patch.object(geoetl_settings, 'ETL_ASSISTANT_TEMPLATES', flag, create=True), \
                mock.patch.object(geoetl_settings, 'ETL_ASSISTANT_NEXT_STEPS', next_steps, create=True), \
                mock.patch.object(agent, '_build_llm', return_value=None), \
                mock.patch.object(agent, '_executor', side_effect=executor):
            result = agent.run_assistant(_context(), 'quiero las bicis de valenbisi cada minuto', [],
                                         {'nodes': [], 'edges': []}, None, None)
        return result, seen

    def test_off(self, _dns):
        result, seen = self._run(False, [SUGGEST])
        self.assertNotIn('suggest_template', seen['tools'])
        self.assertNotIn('suggest_template', seen['system'])
        self.assertNotIn('template_suggestion', result)

    def test_on(self, _dns):
        result, seen = self._run(True, [SUGGEST], next_steps=True)
        self.assertIn('suggest_template', seen['tools'])
        self.assertIn('suggest_template', seen['system'])
        self.assertEqual(result['reply'], 'Te dejo la plantilla preparada.')
        self.assertIsNone(result['proposal'])                             # el lienzo no cambia
        self.assertEqual(result['template_suggestion']['name'], 'Valenbisi')
        self.assertNotIn('next_steps', result)                            # la tarjeta ya es el siguiente paso
        json.dumps(result)

    def test_on_without_suggesting(self, _dns):
        result, _ = self._run(True, [], reply='¿De qué dirección leo los datos?')
        self.assertNotIn('template_suggestion', result)

    def test_no_second_pass_when_the_card_is_there(self, _dns):
        # «He creado…» dispararía la segunda pasada si no hubiera tarjeta
        result, _ = self._run(True, [SUGGEST], reply='He creado la tarjeta de la plantilla.')
        self.assertEqual(result['warnings'], [])

    def test_public_json(self, _dns):
        from gvsigol_plugin_geoetl.assistant.views import _public
        result, _ = self._run(True, [SUGGEST])
        self.assertEqual(_public(result)['template_suggestion']['template'], 'realtime')
        self.assertNotIn('template_suggestion', _public({'reply': 'x'}))

    def test_history_tells_the_model_what_was_suggested(self, _dns):
        history = [{'role': 'user', 'content': 'bicis'},
                   {'role': 'assistant', 'content': 'Te dejo la plantilla.', 'summary': [], 'status': '',
                    'template_suggestion': {'template': 'realtime', 'url': URL}}]
        messages = agent._history(history)
        self.assertIn('[Sugeriste la plantilla realtime con ' + URL, messages[1].content)
        self.assertEqual(template_note({'template_suggestion': 'x'}), '')
        self.assertEqual(template_note({}), '')
