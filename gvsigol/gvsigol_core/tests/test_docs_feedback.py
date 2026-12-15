from django.test import SimpleTestCase, override_settings
from django.urls import reverse


class DocsFeedbackInfoTests(SimpleTestCase):
    """Dirección de comentarios que la SPA muestra en la tarjeta de usuario (DOCS_FEEDBACK_EMAIL)."""

    def get(self):
        return self.client.get(reverse('documentation_feedback_info'))

    @override_settings(DOCS_FEEDBACK_EMAIL='documentacion@ejemplo.org', GVSIGOL_NAME='Plataforma')
    def test_con_direccion_sin_sesion(self):
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'email': 'documentacion@ejemplo.org', 'name': 'Plataforma'})

    @override_settings(DOCS_FEEDBACK_EMAIL='')
    def test_sin_direccion(self):
        self.assertIsNone(self.get().json()['email'])

    @override_settings(DOCS_FEEDBACK_EMAIL='no es un correo')
    def test_direccion_no_valida(self):
        with self.assertLogs('gvsigol', level='WARNING'):
            self.assertIsNone(self.get().json()['email'])

    def test_solo_lectura(self):
        response = self.client.post(reverse('documentation_feedback_info'))
        self.assertEqual(response.status_code, 405)
