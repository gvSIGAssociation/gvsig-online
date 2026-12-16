# -*- coding: utf-8 -*-
'''
Tests del backend del editor de simbología del visor (fase 6 de la revisión de 12/2026): vista
previa de una tabla de color con leyenda propia, «es de puntos» con la conexión real de la capa,
borrado de la vista previa al borrar un estilo e importación de SLD como predeterminado.
GeoServer simulado; la BD, en transacción.
'''
from types import SimpleNamespace
from unittest import mock

from django.test import RequestFactory, SimpleTestCase

from gvsigol_symbology import editor_service as svc
from gvsigol_symbology.models import Style, StyleLayer
from gvsigol_symbology.tests import POLYGON_GEOM, _poly, _rule, _style
from gvsigol_symbology.tests_editor_api import SIMPLE_SLD, _attach, _WriteBase
from gvsigol_symbology import utils as sym_utils


class ColorTablePreviewLegendTest(SimpleTestCase):
    '''La vista previa va por JSON, sin fichero: con «Leyenda propia» no debe exigir la imagen.'''

    def _call(self, is_preview):
        module = mock.Mock()
        module.create_style.return_value = 'estilo'
        request = RequestFactory().post('/')
        with mock.patch.object(svc, 'service_module', return_value=module), \
                mock.patch.object(svc, 'to_style_data', return_value={}):
            result = svc._call_service(request, 'CT', {'has_custom_legend': True}, mock.Mock(), mock.Mock(),
                                       'n', is_preview=is_preview)
        return module, result

    def test_preview_ignores_custom_legend(self):
        module, result = self._call(is_preview=True)
        self.assertEqual(result, 'estilo')
        self.assertEqual(module.create_style.call_args[0][-1], 'false')

    def test_save_still_requires_the_image(self):
        with self.assertRaises(svc.EditorError):
            self._call(is_preview=False)


class IsPointsTest(SimpleTestCase):

    def _layer(self, geom_type):
        introspect = mock.MagicMock()
        introspect.__enter__.return_value = introspect
        introspect.__exit__.return_value = False
        introspect.get_geometry_columns_info.return_value = [('esq', 'tabla_real', 'geom', 2, 4326, geom_type)]
        layer = SimpleNamespace(name='capa_publicada', get_db_connection=lambda: (introspect, 'tabla_real', 'esq'))
        return layer, introspect

    def test_uses_source_table_and_schema(self):
        layer, introspect = self._layer('MULTIPOINT')
        self.assertTrue(svc._is_points(layer))
        introspect.get_geometry_columns_info.assert_called_once_with('tabla_real', 'esq')

    def test_polygons_and_errors(self):
        layer, _ = self._layer('POLYGON')
        self.assertFalse(svc._is_points(layer))
        broken = SimpleNamespace(name='x', get_db_connection=mock.Mock(side_effect=Exception('sin conexión')))
        self.assertFalse(svc._is_points(broken))


class DeleteStyleRemovesPreviewTest(_WriteBase):

    def test_preview_is_deleted_with_its_style(self):
        keep = _attach(_style('zz_f6_keep', 'US'), self.layer)
        _poly(_rule(keep, 'r', ''))
        Style.objects.filter(stylelayer__layer=self.layer).update(is_default=False)
        Style.objects.filter(id=keep.id).update(is_default=True)
        target = _attach(_style('zz_f6_del', 'US'), self.layer)
        _poly(_rule(target, 'r', ''))
        tmp = _attach(_style('zz_f6_del__tmp', 'US'), self.layer)
        # 8.4: también las vistas previas de cada usuario, pero no las de otro estilo con nombre parecido
        own = _attach(_style('zz_f6_del__u7__tmp', 'US'), self.layer)
        other = _attach(_style('zz_f6_del_b__tmp', 'US'), self.layer)
        target.refresh_from_db()
        svc.delete_style(self.layer, target, {'fingerprint': svc.style_detail(target)['fingerprint']})
        self.assertFalse(Style.objects.filter(id=target.id).exists())
        self.assertFalse(Style.objects.filter(id=tmp.id).exists())
        self.assertFalse(StyleLayer.objects.filter(style_id=tmp.id).exists())
        self.assertFalse(Style.objects.filter(id=own.id).exists())
        self.assertTrue(Style.objects.filter(id=other.id).exists())


class ImportSldDefaultTest(_WriteBase):

    def _upload(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return SimpleUploadedFile('estilo.sld', SIMPLE_SLD, content_type='application/xml')

    def test_import_as_default_refreshes_thumbnail(self):
        with mock.patch.object(sym_utils, 'get_geometry_field', return_value=POLYGON_GEOM), \
                mock.patch.object(svc, '_after_save') as after_save:
            svc.import_sld(self.layer, self._upload(), name='zz_f6_imp_def', is_default=True, style_type='CS')
        after_save.assert_called_once()

    def test_import_not_default_does_not(self):
        with mock.patch.object(svc, '_after_save') as after_save:
            svc.import_sld(self.layer, self._upload(), name='zz_f6_imp_nodef', style_type='CS')
        after_save.assert_not_called()
