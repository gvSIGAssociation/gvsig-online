"""Novedades de la versión (gvsigol_core.whats_new y su API)."""
import datetime
import os
import shutil
import tempfile
import time
from unittest import mock

from django.contrib.auth.models import AnonymousUser, User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from gvsigol_core import whats_new as wn
from gvsigol_core.models import GolSettings, WhatsNewSeen

MANUALS = """
manuals:
  - app: gvsigol_core
    slug: visor
    path: visor
    title: {es: Visor}
    audience: public
    pages: [herramientas.md]
"""

NEWS = """
releases:
  - release: "4.5"
    items:
      - id: 4.5-dibujo
        side: viewer
        featured: true
        title: {es: Dibujo renovado, en: New drawing}
        text: {es: "Diez **herramientas**. <script>alert(1)</script>"}
        image: visor/img/dibujo.svg
        manual: {app: gvsigol_core, slug: visor, page: herramientas.md}
      - id: 4.5-lista
        side: viewer
        title: {es: Mejora menor}
        text: {es: Una mejora.}
      - id: 4.5-menu
        side: admin
        featured: true
        audience: staff
        title: {es: Menú}
        text: {es: Menú nuevo.}
      - id: 4.5-plugin
        side: viewer
        featured: true
        app: gvsigol_plugin_no_instalado
        title: {es: De un plugin}
        text: {es: No sale.}
        image: visor/img/plugin.svg
      - id: 4.5-dibujo
        side: viewer
        title: {es: Repetida}
        text: {es: Se descarta.}
      - id: 4.5-sin-texto
        side: viewer
        title: {es: Sin texto}
      - id: 4.5-lado-raro
        side: mobile
        title: {es: X}
        text: {es: X}
  - release: "4.4"
    items:
      - id: 4.4-visor-3d
        side: viewer
        featured: true
        title: {es: Visor 3D}
        text: {es: En 3D.}
  - release: "no-valida"
    items: []
"""

PATCH_ITEM = """
      - id: 4.5-parche
        side: viewer
        featured: true
        title: {es: Del parche}
        text: {es: Nueva en 4.5.1.}
"""


class WhatsNewBase(TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.write('manuales.yml', MANUALS)
        self.write('novedades.yml', NEWS)
        self.write('docs/es/visor/herramientas.md', '# Herramientas\n')
        self.write('docs/es/visor/img/dibujo.svg', '<svg xmlns="http://www.w3.org/2000/svg"/>')
        self.write('docs/en/visor/img/dibujo.svg', '<svg xmlns="http://www.w3.org/2000/svg"><!--en--></svg>')
        self.write('docs/es/visor/img/plugin.svg', '<svg xmlns="http://www.w3.org/2000/svg"/>')
        self.write('docs/es/visor/img/no-citada.svg', '<svg xmlns="http://www.w3.org/2000/svg"/>')
        overrides = override_settings(DOCS_ROOT=self.root, GVSIGOL_VERSION='4.5.0', WHATS_NEW_ENABLED='auto',
                                      WHATS_NEW_HIDDEN=[])
        overrides.enable()
        self.addCleanup(overrides.disable)
        past = timezone.now() - datetime.timedelta(days=30)
        self.user = User.objects.create_user('wn-test-ana', password='x')
        self.staff = User.objects.create_user('wn-test-eva', password='x', is_staff=True)
        User.objects.filter(pk__in=[self.user.pk, self.staff.pk]).update(date_joined=past)
        self.user.refresh_from_db()
        self.staff.refresh_from_db()

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
        # La caché de manifiestos compara la fecha del fichero: que cambie al reescribirlo
        stamp = time.time() + len(os.listdir(os.path.dirname(path)))
        os.utime(path, (stamp, stamp))

    def ids(self, data):
        return [i['id'] for i in data['items']]


class ManifestTests(WhatsNewBase):
    def test_lee_releases_y_descarta_lo_no_valido(self):
        with self.assertLogs('gvsigol', level='WARNING'):
            blocks = wn.releases()
        self.assertEqual([b.release for b in blocks], ['4.5', '4.4'])
        self.assertEqual([i.id for i in blocks[0].items], ['4.5-dibujo', '4.5-lista', '4.5-menu', '4.5-plugin'])

    def test_release_instalada(self):
        self.assertEqual(wn.installed_release().release, '4.5')
        with override_settings(GVSIGOL_VERSION='4.4.2'):
            self.assertEqual(wn.installed_release().release, '4.4')
        with override_settings(GVSIGOL_VERSION='4.6.0'):
            self.assertIsNone(wn.installed_release())
        with override_settings(GVSIGOL_VERSION='4.6.0-dev'):
            # En desarrollo, la más reciente del fichero
            self.assertEqual(wn.installed_release().release, '4.5')

    def test_sin_fichero(self):
        os.remove(os.path.join(self.root, 'novedades.yml'))
        self.assertEqual(wn.releases(), [])
        self.assertFalse(wn.payload(self.user, 'es')['enabled'])


class PayloadTests(WhatsNewBase):
    def test_sin_sesion(self):
        from django.contrib.auth.models import AnonymousUser
        data = wn.payload(AnonymousUser(), 'es')
        self.assertFalse(data['enabled'])
        self.assertFalse(data['show'])
        self.assertEqual(data['items'], [])

    def test_usuario_existente_ve_la_ventana(self):
        data = wn.payload(self.user, 'es', 'viewer')
        self.assertTrue(data['enabled'])
        self.assertEqual(data['release'], '4.5')
        self.assertTrue(data['show'])
        # Sin la de staff (otro lado y otra audience) ni la del plugin que no está instalado
        self.assertEqual(self.ids(data), ['4.5-dibujo', '4.5-lista'])

    def test_contenido_de_una_novedad(self):
        item = wn.payload(self.user, 'en', 'viewer')['items'][0]
        self.assertEqual(item['title'], 'New drawing')
        self.assertIn('<strong>herramientas</strong>', item['html'])   # sin texto en inglés: el de español
        self.assertNotIn('<script', item['html'])
        self.assertEqual(item['image_url'], reverse('whats_new_file', kwargs={'path': 'visor/img/dibujo.svg'}))
        self.assertFalse(item['seen'])

    def test_lado_y_audience(self):
        self.assertEqual(self.ids(wn.payload(self.user, 'es', 'admin')), [])
        self.assertEqual(self.ids(wn.payload(self.staff, 'es', 'admin')), ['4.5-menu'])
        self.assertEqual(self.ids(wn.payload(self.staff, 'es')), ['4.5-dibujo', '4.5-lista', '4.5-menu'])

    def test_vistas_por_novedad_y_parche(self):
        self.assertEqual(wn.mark_seen(self.user, ['4.5-dibujo', '4.5-menu', 'no-existe']), ['4.5-dibujo'])
        data = wn.payload(self.user, 'es', 'viewer')
        self.assertFalse(data['show'])          # la que queda sin ver no es destacada
        self.assertEqual([i['seen'] for i in data['items']], [True, False])
        # Un parche añade una novedad: sale solo esa
        self.write('novedades.yml', NEWS.replace('  - release: "4.4"', PATCH_ITEM.lstrip('\n') + '  - release: "4.4"'))
        data = wn.payload(self.user, 'es', 'viewer')
        self.assertTrue(data['show'])
        self.assertEqual([i['id'] for i in data['items'] if not i['seen']], ['4.5-lista', '4.5-parche'])

    def test_usuario_nuevo_no_ve_la_ventana(self):
        wn.payload(self.user, 'es')          # el servidor empieza a servir la 4.5
        nuevo = User.objects.create_user('wn-test-luis', password='x')
        data = wn.payload(nuevo, 'es', 'viewer')
        self.assertFalse(data['show'])
        self.assertTrue(all(i['seen'] for i in data['items']))
        # Las que lleguen después en un parche sí las ve
        self.write('novedades.yml', NEWS.replace('  - release: "4.4"', PATCH_ITEM.lstrip('\n') + '  - release: "4.4"'))
        data = wn.payload(nuevo, 'es', 'viewer')
        self.assertTrue(data['show'])
        self.assertEqual([i['id'] for i in data['items'] if not i['seen']], ['4.5-parche'])

    def test_ocultas_por_entorno_y_administracion(self):
        with override_settings(WHATS_NEW_HIDDEN=['4.5-lista']):
            wn.set_hidden('4.5-dibujo', True)
            self.assertEqual(self.ids(wn.payload(self.user, 'es', 'viewer')), [])
            wn.set_hidden('4.5-dibujo', False)
            self.assertEqual(self.ids(wn.payload(self.user, 'es', 'viewer')), ['4.5-dibujo'])
        self.assertEqual(GolSettings.objects.get_value(wn.SETTINGS_PLUGIN, wn.HIDDEN_KEY), '')

    def test_activacion(self):
        with override_settings(WHATS_NEW_ENABLED='false'):
            self.assertFalse(wn.payload(self.user, 'es')['enabled'])
        with mock.patch.object(wn.apps, 'is_installed', side_effect=lambda app: app == wn.LIBRA_APP):
            self.assertFalse(wn.enabled())
            with override_settings(WHATS_NEW_ENABLED='true'):
                self.assertTrue(wn.enabled())

    def test_historial(self):
        history = wn.history(self.user, 'es')
        self.assertEqual([h['release'] for h in history], ['4.5', '4.4'])
        self.assertEqual(self.ids(history[1]), ['4.4-visor-3d'])
        self.assertEqual([h['current'] for h in history], [True, False])
        self.assertEqual([i['id'] for i in history[0]['featured']], ['4.5-dibujo'])
        self.assertEqual([i['id'] for i in history[0]['others']], ['4.5-lista'])
        # Nunca las releases posteriores a la instalada
        with override_settings(GVSIGOL_VERSION='4.4.2'):
            self.assertEqual([h['release'] for h in wn.history(self.user, 'es')], ['4.4'])
        self.assertEqual(wn.history(AnonymousUser(), 'es'), [])


class ImageTests(WhatsNewBase):
    def test_solo_imagenes_citadas(self):
        self.assertTrue(wn.image_file('visor/img/dibujo.svg', 'es').endswith('/es/visor/img/dibujo.svg'))
        self.assertTrue(wn.image_file('visor/img/dibujo.svg', 'en').endswith('/en/visor/img/dibujo.svg'))
        self.assertTrue(wn.image_file('visor/img/dibujo.svg', 'pt-br').endswith('/es/visor/img/dibujo.svg'))
        self.assertIsNone(wn.image_file('visor/img/no-citada.svg', 'es'))
        self.assertIsNone(wn.image_file('../manuales.yml', 'es'))
        self.assertIsNone(wn.image_file('visor/herramientas.md', 'es'))

    def test_vista(self):
        client = APIClient()
        response = client.get(reverse('whats_new_file', kwargs={'path': 'visor/img/dibujo.svg'}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/svg+xml')
        self.assertIn("default-src 'none'", response['Content-Security-Policy'])
        response.close()
        self.assertEqual(client.get(reverse('whats_new_file', kwargs={'path': 'visor/img/no-citada.svg'})).status_code, 404)


class ApiTests(WhatsNewBase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()

    def test_get_sin_sesion(self):
        response = self.client.get(reverse('whats_new'))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()['enabled'])
        self.assertEqual(response['Cache-Control'], 'no-store')

    def test_get_y_marcar_vistas(self):
        self.client.force_authenticate(self.user)
        self.assertEqual(self.client.get(reverse('whats_new'), {'side': 'viewer'}).json()['show'], True)
        self.assertEqual(self.client.get(reverse('whats_new'), {'side': 'mobile'}).status_code, 400)
        response = self.client.post(reverse('whats_new_seen'), {'ids': ['4.5-dibujo']}, format='json')
        self.assertEqual(response.json(), {'seen': ['4.5-dibujo']})
        self.assertTrue(WhatsNewSeen.objects.filter(user=self.user, item_id='4.5-dibujo').exists())
        self.assertFalse(self.client.get(reverse('whats_new'), {'side': 'viewer'}).json()['show'])
        self.assertEqual(self.client.post(reverse('whats_new_seen'), {'ids': 'x'}, format='json').status_code, 400)

    def test_marcar_sin_sesion(self):
        response = self.client.post(reverse('whats_new_seen'), {'ids': ['4.5-dibujo']}, format='json')
        self.assertIn(response.status_code, (401, 403))

    def test_administracion_solo_superusuario(self):
        self.client.force_authenticate(self.staff)
        self.assertEqual(self.client.get(reverse('whats_new_admin')).status_code, 403)
        admin = User.objects.create_superuser('wn-test-root', 'wn-test-root@example.org', 'x')
        self.client.force_authenticate(admin)
        data = self.client.get(reverse('whats_new_admin')).json()
        self.assertEqual(data['release'], '4.5')
        plugin = next(i for i in data['items'] if i['id'] == '4.5-plugin')
        self.assertFalse(plugin['installed'])
        response = self.client.post(reverse('whats_new_admin'), {'id': '4.5-menu', 'hidden': True}, format='json')
        self.assertTrue(next(i for i in response.json()['items'] if i['id'] == '4.5-menu')['hidden'])
        self.assertEqual(self.client.post(reverse('whats_new_admin'), {'id': 'no-existe', 'hidden': True},
                                          format='json').status_code, 400)
        with override_settings(WHATS_NEW_HIDDEN=['4.5-lista']):
            response = self.client.post(reverse('whats_new_admin'), {'id': '4.5-lista', 'hidden': False}, format='json')
            self.assertEqual(response.status_code, 409)


class ManageTests(WhatsNewBase):
    """Pantalla del superusuario (whats_new_manage) y ventana en las plantillas base."""

    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_superuser('wn-test-root', 'wn-test-root@example.org', 'x')

    def test_solo_superusuario(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse('whats_new_manage'))
        self.assertNotContains(response, 'data-testid="whatsnew-manage-table"', status_code=response.status_code)

    def test_listado_ocultar_y_mostrar(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('whats_new_manage'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-id="4.5-menu"')
        self.assertContains(response, 'data-id="4.5-plugin"')
        response = self.client.post(reverse('whats_new_manage'), {'id': '4.5-menu', 'hidden': '1'})
        self.assertRedirects(response, reverse('whats_new_manage'), fetch_redirect_response=False)
        self.assertIn('4.5-menu', wn.admin_hidden_ids())
        self.client.post(reverse('whats_new_manage'), {'id': '4.5-menu', 'hidden': '0'})
        self.assertNotIn('4.5-menu', wn.admin_hidden_ids())
        with override_settings(WHATS_NEW_HIDDEN=['4.5-lista']):
            self.client.post(reverse('whats_new_manage'), {'id': '4.5-lista', 'hidden': '0'})
            self.assertNotIn('4.5-lista', wn.admin_hidden_ids())
            self.assertFalse(wn.is_visible(self.user, wn.find_item('4.5-lista')))

    def test_ventana_en_la_base(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse('whats_new_manage')).content.decode()
        self.assertIn('id="gol-wn"', page)
        self.assertIn('id="gol-wn-open"', page)
        self.assertIn('js/gol-whats-new.js', page)
        with override_settings(WHATS_NEW_ENABLED='false'):
            page = self.client.get(reverse('whats_new_manage')).content.decode()
            self.assertNotIn('id="gol-wn"', page)
            self.assertIn('data-testid="whatsnew-manage-disabled"', page)


class HistoryPageTests(WhatsNewBase):
    """Página «Novedades» del centro de documentación (whats_new_history)."""

    def test_sin_sesion_pide_iniciarla(self):
        response = self.client.get(reverse('whats_new_history'))
        self.assertEqual(response.status_code, 302)

    def test_pagina(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse('whats_new_history'))
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        self.assertIn('data-release="4.5"', page)
        self.assertIn('data-release="4.4"', page)
        self.assertIn('id="4.5-dibujo"', page)
        self.assertIn('id="4.5-menu"', page)
        self.assertIn('whatsnew-history-filter-admin', page)
        self.assertIn('/visor/img/dibujo.svg?lang=', page)
        self.assertNotIn('<script>alert(1)</script>', page)
        self.assertNotIn('id="4.5-plugin"', page)
        # El enlace de la API y del índice lateral apuntan aquí
        self.assertEqual(wn.history_url(), reverse('whats_new_history'))
        self.assertIn('href="%s"' % reverse('whats_new_history'), page)

    def test_desactivada(self):
        self.client.force_login(self.user)
        with override_settings(WHATS_NEW_ENABLED='false'):
            self.assertEqual(self.client.get(reverse('whats_new_history')).status_code, 404)
