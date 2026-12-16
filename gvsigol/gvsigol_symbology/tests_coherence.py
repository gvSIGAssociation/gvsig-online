# -*- coding: utf-8 -*-
'''
Tests de la coherencia BD <-> GeoServer de la simbología (fase 2 de la revisión de 12/2026):
si GeoServer falla, el guardado y la importación de SLD se deshacen; el estilo predeterminado
nunca queda en ninguno ni en dos. GeoServer simulado; las capas, de la BD (todo en transacción).
'''
from unittest import mock
import io
import json

from django.db import transaction
from django.test import TestCase

from gvsigol_services.models import Layer
from gvsigol_symbology import services, services_custom, utils
from gvsigol_symbology.models import Rule, Style, StyleLayer


SLD_EX = b'''<?xml version="1.0" encoding="UTF-8"?>
<sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc"
    xmlns="http://www.opengis.net/sld" version="1.0.0">
  <sld:NamedLayer><sld:Name>capa</sld:Name>
    <sld:UserStyle><sld:Name>estilo</sld:Name><sld:Title>Estilo</sld:Title>
      <sld:FeatureTypeStyle>
        <sld:Rule><sld:Name>r1</sld:Name><sld:Title>r1</sld:Title>
          <sld:PolygonSymbolizer><sld:Fill><sld:CssParameter name="fill">#ff0000</sld:CssParameter></sld:Fill></sld:PolygonSymbolizer>
        </sld:Rule>
      </sld:FeatureTypeStyle>
    </sld:UserStyle>
  </sld:NamedLayer>
</sld:StyledLayerDescriptor>'''


def _gs(update=True, create=True, overwrite=True, set_layer=True):
    gs = mock.Mock()
    gs.updateStyle.return_value = update
    gs.createStyle.return_value = create
    gs.createOverwrittenStyle.return_value = overwrite
    gs.setLayerStyle.return_value = set_layer
    gs.getStyle.return_value = None
    gs.last_style_error = None
    return gs


def _layer():
    return (Layer.objects.filter(external=False, type='v_PostGIS', datastore__isnull=False)
            .select_related('datastore__workspace').order_by('id').first())


class _LayerBase(TestCase):
    def setUp(self):
        self.layer = _layer()
        if self.layer is None:
            self.skipTest('No hay capas PostGIS en la BD')
        self.prefix = utils.style_name_prefix(self.layer) + 'f2test'

    def _style(self, suffix, is_default=False, type='CS', title='Antiguo'):
        style = Style.objects.create(name=self.prefix + suffix, title=title, is_default=is_default,
                                     type=type, sld='<sld/>')
        StyleLayer.objects.create(style=style, layer=self.layer)
        return style


class PublishStyleUpdateTest(_LayerBase):

    def test_preview_overwrites_tmp(self):
        gs = _gs()
        style = self._style('a__tmp')
        self.assertIs(utils.publish_style_update(gs, self.layer, style, 'SLD', is_preview=True), style)
        gs.createOverwrittenStyle.assert_called_once_with(style.name, 'SLD', True)
        gs.updateStyle.assert_not_called()

    def test_save_updates_and_assigns(self):
        gs = _gs()
        style = self._style('a')
        self.assertIs(utils.publish_style_update(gs, self.layer, style, 'SLD'), style)
        gs.updateStyle.assert_called_once_with(self.layer, style.name, 'SLD')
        gs.createStyle.assert_not_called()
        gs.setLayerStyle.assert_called_once_with(self.layer, style.name, style.is_default)

    def test_raw_only_when_requested(self):
        gs = _gs()
        style = self._style('a')
        utils.publish_style_update(gs, self.layer, style, 'SLD', raw=True)
        gs.updateStyle.assert_called_once_with(self.layer, style.name, 'SLD', raw=True)

    def test_missing_in_geoserver_is_created_with_same_sld(self):
        gs = _gs(update=False)
        style = self._style('a')
        self.assertIs(utils.publish_style_update(gs, self.layer, style, 'SLD-NUEVO'), style)
        gs.createStyle.assert_called_once_with(style.name, 'SLD-NUEVO')
        gs.setLayerStyle.assert_called_once()

    def test_rejected_sld_does_not_overwrite_published_style(self):
        gs = _gs(update=False)
        gs.getStyle.return_value = object()  # está en GeoServer: el fallo es del SLD
        gs.last_style_error = 'SLD no válido'
        style = self._style('a')
        with transaction.atomic():
            self.assertIsNone(utils.publish_style_update(gs, self.layer, style, 'SLD'))
            self.assertTrue(transaction.get_rollback())
        gs.createStyle.assert_not_called()
        self.assertIn('SLD no válido', utils.get_style_error())

    def test_failure_rolls_back_and_reports(self):
        gs = _gs(update=False, create=False)
        gs.last_style_error = 'SLD no válido'
        style = self._style('a')
        with transaction.atomic():
            self.assertIsNone(utils.publish_style_update(gs, self.layer, style, 'SLD'))
            self.assertTrue(transaction.get_rollback())
        self.assertIn('SLD no válido', utils.get_style_error())
        gs.setLayerStyle.assert_not_called()

    def test_exception_rolls_back(self):
        gs = _gs()
        gs.updateStyle.side_effect = RuntimeError('GeoServer caído')
        style = self._style('a')
        with transaction.atomic():
            self.assertIsNone(utils.publish_style_update(gs, self.layer, style, 'SLD'))
            self.assertTrue(transaction.get_rollback())
        self.assertTrue(utils.get_style_error())


class UpdateStyleRollbackTest(_LayerBase):

    def test_geoserver_failure_keeps_db(self):
        other = self._style('b', is_default=True)
        style = self._style('a')
        result = services_custom.update_style('Nuevo', True, '<sld nuevo/>', self.layer,
                                              _gs(update=False, create=False), style)
        self.assertIsNone(result)
        style.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(style.title, 'Antiguo')
        self.assertEqual(style.sld, '<sld/>')
        self.assertFalse(style.is_default)
        self.assertTrue(other.is_default)

    def test_success_saves(self):
        style = self._style('a')
        gs = _gs()
        self.assertIsNotNone(services_custom.update_style('Nuevo', False, '<sld nuevo/>', self.layer, gs, style))
        style.refresh_from_db()
        self.assertEqual(style.title, 'Nuevo')


class DefaultStyleTest(_LayerBase):

    def test_unchecking_the_only_default_keeps_it(self):
        Style.objects.filter(stylelayer__layer=self.layer).update(is_default=False)
        style = self._style('a', is_default=True)
        self.assertTrue(utils.set_default_style(self.layer, None, style=style, is_default=False))

    def test_unchecking_with_another_default(self):
        Style.objects.filter(stylelayer__layer=self.layer).update(is_default=False)
        self._style('b', is_default=True)
        style = self._style('a')
        self.assertFalse(utils.set_default_style(self.layer, None, style=style, is_default=False))

    def test_checking_unmarks_others_without_geoserver(self):
        other = self._style('b', is_default=True)
        style = self._style('a')
        gs = _gs()
        self.assertTrue(utils.set_default_style(self.layer, gs, style=style, is_default=True))
        other.refresh_from_db()
        self.assertFalse(other.is_default)
        self.assertEqual(gs.mock_calls, [])

    def test_preview_is_never_default(self):
        style = self._style('a__tmp')
        self.assertFalse(utils.set_default_style(self.layer, None, style=style, is_preview=True,
                                                 is_default=True))


class SldImportAtomicTest(_LayerBase):

    def _import(self, gs, suffix, style_type=None, is_default=True):
        # build_sld consulta la geometría en la BD de la capa: se simula
        with mock.patch.object(utils, 'get_geometry_field', return_value='geom'):
            return services.sld_import(self.prefix + suffix, is_default, self.layer.id, io.BytesIO(SLD_EX), gs,
                                       style_type=style_type)

    def test_stored_type_failure_leaves_nothing(self):
        other = self._style('b', is_default=True)
        self.assertFalse(self._import(_gs(create=False), 'cs', style_type='CS'))
        self.assertFalse(Style.objects.filter(name=self.prefix + 'cs').exists())
        other.refresh_from_db()
        self.assertTrue(other.is_default)

    def test_rules_failure_leaves_nothing(self):
        other = self._style('b', is_default=True)
        self.assertFalse(self._import(_gs(create=False), 'ex'))
        self.assertFalse(Style.objects.filter(name=self.prefix + 'ex').exists())
        self.assertFalse(Rule.objects.filter(style__name=self.prefix + 'ex').exists())
        other.refresh_from_db()
        self.assertTrue(other.is_default)

    def test_exception_leaves_nothing(self):
        gs = _gs()
        gs.createStyle.side_effect = RuntimeError('GeoServer caído')
        with self.assertRaises(RuntimeError):
            self._import(gs, 'ex')
        self.assertFalse(Style.objects.filter(name=self.prefix + 'ex').exists())

    def test_success_creates_style_and_rules(self):
        gs = _gs()
        self.assertTrue(self._import(gs, 'ex', is_default=False))
        style = Style.objects.get(name=self.prefix + 'ex')
        self.assertEqual(Rule.objects.filter(style=style).count(), 1)
        gs.createStyle.assert_called_once()


class ShortStyleErrorTest(TestCase):

    def test_tomcat_page_keeps_only_message(self):
        page = ('<!doctype html><html lang="en"><head><title>HTTP Status 400</title><style>b {color:white}</style>'
                '</head><body><h1>HTTP Status 400 – Bad Request</h1><p><b>Type</b> Status Report</p>'
                '<p><b>Message</b> Error parsing &quot;style&quot;</p><p><b>Description</b> x</p></body></html>')
        self.assertEqual(utils._short_style_error(page), 'Error parsing "style"')

    def test_other_html_is_stripped(self):
        self.assertEqual(utils._short_style_error('<html><body><p>Fallo   grave</p></body></html>'), 'Fallo grave')

    def test_plain_text_unchanged(self):
        self.assertEqual(utils._short_style_error('SLD no válido'), 'SLD no válido')


# --- Fase 3: estilos de vista previa (__tmp) -------------------------------------------------------

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client
from django.urls import reverse


def _superuser_client(enforce_csrf=False):
    user = User.objects.create(username='f3_test_admin', is_staff=True, is_superuser=True)
    client = Client(enforce_csrf_checks=enforce_csrf)
    client.force_login(user, backend='django.contrib.auth.backends.ModelBackend')
    return client


class PreviewStylesTest(_LayerBase):

    def setUp(self):
        super().setUp()
        # La capa de prueba queda solo con estilos creados aquí (todo se deshace al acabar)
        StyleLayer.objects.filter(layer=self.layer).delete()

    def test_tmp_does_not_count_as_a_real_style(self):
        real = self._style('a')
        self._style('a__tmp')
        with mock.patch('gvsigol_symbology.views.services.delete_style') as delete_style, \
                mock.patch('gvsigol_symbology.views.geographic_servers'):
            resp = _superuser_client().post(reverse('style_layer_delete'),
                                            {'style_id': real.id, 'layer_id': self.layer.id})
        self.assertFalse(json.loads(resp.content)['success'])
        delete_style.assert_not_called()

    def test_remove_preview_accepts_beacon_form_with_csrf_field(self):
        from django.middleware.csrf import _get_new_csrf_string
        self._style('a')
        tmp = self._style('a__tmp')
        token = _get_new_csrf_string()
        client = _superuser_client(enforce_csrf=True)
        client.cookies['csrftoken'] = token
        gs = _gs()
        with mock.patch('gvsigol_symbology.views.geographic_servers') as servers:
            servers.get_instance.return_value.get_server_by_id.return_value = gs
            # multipart, como FormData de navigator.sendBeacon (sin cabecera X-CSRFToken)
            resp = client.post(reverse('remove_temporal_preview'),
                               {'name': self.prefix + 'a', 'layer_id': self.layer.id,
                                'csrfmiddlewaretoken': token})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Style.objects.filter(id=tmp.id).exists())
        gs.deleteStyle.assert_called_once_with(tmp.name)

    def test_export_and_fingerprint_skip_tmp(self):
        from gvsigol_core.project_package import export_service, fingerprint
        self._style('a')
        self._style('a__tmp')
        styles, _errors = export_service._styles_payload(self.layer, skip_db_sld=True)
        self.assertEqual([s['name'] for s in styles], [self.prefix + 'a'])
        with mock.patch.object(fingerprint, '_feature_count', return_value=0):
            fp = fingerprint._layer_fingerprint(self.layer, with_counts=False)
        self.assertEqual(len(fp['styles']), 1)

    def test_purge_command(self):
        self._style('a')
        tmp = self._style('a__tmp')
        out = io.StringIO()
        gs = _gs()
        with mock.patch('gvsigol_symbology.management.commands.purge_preview_styles.geographic_servers') as servers:
            servers.get_instance.return_value.get_server_by_id.return_value = gs
            servers.get_instance.return_value.get_servers.return_value = [gs]
            call_command('purge_preview_styles', '--layer-id', str(self.layer.id), stdout=out)
            self.assertTrue(Style.objects.filter(id=tmp.id).exists())  # sin --apply no borra
            self.assertIn(tmp.name, out.getvalue())
            call_command('purge_preview_styles', '--layer-id', str(self.layer.id), '--apply', stdout=out)
        self.assertFalse(Style.objects.filter(id=tmp.id).exists())
        self.assertTrue(Style.objects.filter(name=self.prefix + 'a').exists())
        gs.deleteStyle.assert_called_once_with(tmp.name)
