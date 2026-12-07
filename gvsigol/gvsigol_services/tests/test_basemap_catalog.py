# -*- coding: utf-8 -*-
"""Catálogo de mapas base (gvsigol_services.basemap_catalog). Sin base de datos ni red."""
import json
import os
import tempfile

from django.http import QueryDict
from django.test import SimpleTestCase, override_settings

from gvsigol_services import basemap_catalog as bc


def _ids():
    return [e['id'] for e in bc.get_catalog()]


def _params_for(entry_id, **extra):
    entry = bc.get_entry(entry_id)
    params = {'url': entry['url'], 'layers': entry.get('layer'), 'format': entry.get('format')}
    params.update(extra)
    return params


def _post(**data):
    q = QueryDict('', mutable=True)
    for k, v in data.items():
        q[k] = v
    return q


class CatalogContentTest(SimpleTestCase):

    def test_default_catalog_only_free_entries_enabled(self):
        ids = _ids()
        self.assertIn('ign_base_gris', ids)
        self.assertIn('eox_s2cloudless_2016', ids)
        # Desactivadas por defecto
        self.assertNotIn('nasa_city_lights', ids)
        self.assertNotIn('nasa_bluemarble_relief', ids)

    def test_entries_are_3857_grids_with_thumbnail(self):
        static_dir = os.path.join(os.path.dirname(bc.__file__), 'static', 'img', 'basemaps')
        for entry in bc._BUILTIN:
            self.assertIn(entry['type'], ('WMTS', 'XYZ', 'WMS', 'OSM'))
            if entry['type'] == 'WMTS':
                # El visor 3D solo admite rejillas 3857
                self.assertRegex(entry['matrixset'], r'GoogleMaps')
            if entry['thumbnail'].startswith('http'):
                # Proveedores con condiciones propias: la miniatura es una tesela del servicio
                self.assertTrue(entry['thumbnail'].startswith('https://'), entry['id'])
                self.assertNotIn('{', entry['thumbnail'], entry['id'])
            else:
                self.assertTrue(os.path.isfile(os.path.join(static_dir, entry['thumbnail'])), entry['id'])
            self.assertTrue(entry.get('attribution'), entry['id'])
            self.assertTrue(entry.get('attribution_short'), entry['id'])

    def test_ids_unique(self):
        ids = [e['id'] for e in bc._BUILTIN]
        self.assertEqual(len(ids), len(set(ids)))

    @override_settings(BASEMAP_CATALOG_DISABLED=['ign_mtn'], BASEMAP_CATALOG_ENABLE=['nasa_city_lights'])
    def test_deployment_can_disable_and_enable(self):
        ids = _ids()
        self.assertNotIn('ign_mtn', ids)
        self.assertIn('nasa_city_lights', ids)

    def test_extra_file_adds_valid_entries_and_skips_bad_ones(self):
        extra = [
            {'id': 'mi_base', 'name': 'Mi base', 'type': 'XYZ', 'url': 'https://t.example.org/{z}/{x}/{y}.png'},
            {'id': 'sin_url', 'name': 'Rota', 'type': 'XYZ'},
            {'id': 'tipo_raro', 'name': 'Rara', 'type': 'Bing', 'url': 'https://x'},
            {'id': 'ign_base_gris', 'name': 'Duplicada', 'type': 'XYZ', 'url': 'https://dup'},
        ]
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as fh:
            json.dump(extra, fh)
            path = fh.name
        try:
            with override_settings(BASEMAP_CATALOG_EXTRA_FILE=path):
                ids = _ids()
                self.assertIn('mi_base', ids)
                self.assertNotIn('sin_url', ids)
                self.assertNotIn('tipo_raro', ids)
                # Un id repetido no sustituye al del catálogo
                self.assertEqual(bc.get_entry('ign_base_gris')['layer'], 'IGNBase-gris')
        finally:
            os.unlink(path)

    @override_settings(BASEMAP_CATALOG_EXTRA_FILE='/no/existe.json')
    def test_missing_extra_file_keeps_builtin(self):
        self.assertIn('ign_base_gris', _ids())

    def test_serialize_catalog_is_json(self):
        data = bc.serialize_catalog()
        json.dumps(data)
        self.assertTrue(data['entries'])
        cats = {c['id'] for c in data['categories']}
        self.assertTrue({e['category'] for e in data['entries']} <= cats)
        self.assertTrue(all(e['thumbnail'].startswith('http') for e in data['entries']))


class CatalogParamsFromPostTest(SimpleTestCase):

    def test_stores_id_and_max_zoom_when_layer_matches(self):
        params = _params_for('ign_base_gris')
        result = bc.catalog_params_from_post(_post(catalog_id='ign_base_gris'), 'WMTS', params)
        self.assertEqual(result, {'catalog_id': 'ign_base_gris', 'max_zoom': 20})

    def test_nothing_when_layer_was_changed_by_hand(self):
        params = _params_for('ign_base_gris', layers='IGNBaseTodo')
        self.assertEqual(bc.catalog_params_from_post(_post(catalog_id='ign_base_gris'), 'WMTS', params), {})

    def test_nothing_for_wrong_type_or_unknown_id(self):
        params = _params_for('ign_base_gris')
        self.assertEqual(bc.catalog_params_from_post(_post(catalog_id='ign_base_gris'), 'XYZ', params), {})
        self.assertEqual(bc.catalog_params_from_post(_post(catalog_id='no_existe'), 'WMTS', params), {})

    def test_empty_id_clears(self):
        params = _params_for('ign_base_gris')
        prev = {'catalog_id': 'ign_base_gris', 'max_zoom': 20}
        self.assertEqual(bc.catalog_params_from_post(_post(catalog_id=''), 'WMTS', params, prev), {})

    def test_old_form_without_field_keeps_previous_while_service_matches(self):
        params = _params_for('ign_base_gris')
        prev = {'catalog_id': 'ign_base_gris', 'max_zoom': 20}
        self.assertEqual(bc.catalog_params_from_post(_post(), 'WMTS', params, prev),
                         {'catalog_id': 'ign_base_gris', 'max_zoom': 20})
        other = _params_for('ign_base_gris', url='https://otro.example.org/wmts')
        self.assertEqual(bc.catalog_params_from_post(_post(), 'WMTS', other, prev), {})

    def test_normal_layer_untouched(self):
        self.assertEqual(bc.catalog_params_from_post(_post(), 'WMS', {'url': 'https://x'}, {}), {})

    def test_url_with_query_or_trailing_slash_still_matches(self):
        params = _params_for('ign_base_gris', url='https://www.ign.es/wmts/ign-base/?request=GetCapabilities')
        self.assertEqual(bc.catalog_params_from_post(_post(catalog_id='ign_base_gris'), 'WMTS', params)['catalog_id'],
                         'ign_base_gris')


class EnrichExternalParamsTest(SimpleTestCase):

    def test_layer_without_catalog_is_returned_unchanged(self):
        params = {'url': 'https://x', 'layers': 'a'}
        self.assertIs(bc.enrich_external_params(params), params)
        self.assertIsNone(bc.enrich_external_params(None))

    def test_adds_catalog_data_without_mutating_input(self):
        params = _params_for('ign_base_gris', catalog_id='ign_base_gris')
        before = dict(params)
        enriched = bc.enrich_external_params(params)
        self.assertEqual(params, before)
        self.assertEqual(enriched['catalog_role'], 'base')
        self.assertIn('scne.es', enriched['catalog_attribution'])
        self.assertEqual(enriched['catalog_attribution_short'], '© IGN · CC BY 4.0')
        self.assertTrue(enriched['catalog_thumbnail'].endswith('/img/basemaps/ign_base_gris.png'))
        self.assertEqual(enriched['max_zoom'], 20)
        for key in bc.ENRICHED_KEYS:
            self.assertIn(key, enriched)

    def test_keeps_stored_max_zoom(self):
        params = _params_for('ign_base_gris', catalog_id='ign_base_gris', max_zoom=15)
        self.assertEqual(bc.enrich_external_params(params)['max_zoom'], 15)

    def test_entry_disabled_in_this_deployment_keeps_attribution(self):
        # Quitada del catálogo: no se ofrece para capas nuevas, pero la capa guardada conserva
        # su atribución
        params = _params_for('ign_base_gris', catalog_id='ign_base_gris')
        with self.settings(BASEMAP_CATALOG_DISABLED=['ign_base_gris']):
            self.assertIsNone(bc.get_entry('ign_base_gris'))
            self.assertTrue(bc.enrich_external_params(params)['catalog_attribution'])

    def test_unknown_entry_leaves_layer_as_is(self):
        params = {'url': 'https://x', 'catalog_id': 'no_existe'}
        self.assertIs(bc.enrich_external_params(params), params)

    def test_print_wms_for_entry_without_utm_matrix(self):
        # IGNBase-gris no tiene matriz en EPSG:25830: se imprime con el WMS gris del IGN
        enriched = bc.enrich_external_params(_params_for('ign_base_gris', catalog_id='ign_base_gris'))
        self.assertEqual(enriched['catalog_print_wms'],
                         {'url': 'https://www.ign.es/wms-inspire/ign-base', 'layers': 'IGNBaseTodo-gris'})

    def test_print_wms_none_when_entry_has_none(self):
        enriched = bc.enrich_external_params(_params_for('ign_pnoa', catalog_id='ign_pnoa'))
        self.assertIn('catalog_print_wms', enriched)
        self.assertIsNone(enriched['catalog_print_wms'])

    def test_print_wms_validation(self):
        self.assertIsNone(bc.print_wms(None))
        self.assertIsNone(bc.print_wms({}))
        self.assertIsNone(bc.print_wms({'print_wms': 'https://x'}))
        self.assertIsNone(bc.print_wms({'print_wms': {'url': 'ftp://x', 'layers': 'a'}}))
        self.assertIsNone(bc.print_wms({'print_wms': {'url': 'https://x', 'layers': ' '}}))
        self.assertIsNone(bc.print_wms({'print_wms': {'url': 'https://x'}}))
        self.assertEqual(bc.print_wms({'print_wms': {'url': 'https://x/wms', 'layers': ' a,b ', 'otro': 1}}),
                         {'url': 'https://x/wms', 'layers': 'a,b'})

    @override_settings(BASE_URL='https://gvsigol.example.org/')
    def test_thumbnail_is_absolute(self):
        url = bc.thumbnail_url(bc.get_entry('ign_pnoa'))
        self.assertTrue(url.startswith('https://gvsigol.example.org/'), url)
        self.assertNotIn('org//', url)


class FormHelpersTest(SimpleTestCase):

    def test_picker_data_has_entries(self):
        data = bc.picker_data()
        self.assertTrue(data['entries'])

    @override_settings(BASEMAP_CATALOG_ENABLED=False)
    def test_picker_data_none_when_disabled(self):
        self.assertIsNone(bc.picker_data())

    def test_layer_summary(self):
        params = _params_for('ign_pnoa', catalog_id='ign_pnoa')
        self.assertEqual(bc.layer_summary(json.dumps(params))['id'], 'ign_pnoa')
        self.assertEqual(bc.layer_summary(params)['id'], 'ign_pnoa')
        self.assertIsNone(bc.layer_summary(json.dumps({'url': 'https://x'})))
        self.assertIsNone(bc.layer_summary(None))
        self.assertIsNone(bc.layer_summary('no es json'))
        self.assertIsNone(bc.layer_summary(json.dumps({'catalog_id': 'no_existe'})))

    def test_picker_template_renders_text_safely(self):
        from django.template.loader import render_to_string
        html = render_to_string('basemap_catalog_picker.html', {
            'basemap_catalog': bc.picker_data(), 'basemap_catalog_selected': '"><script>x</script>'})
        self.assertIn('id="basemap-catalog-data"', html)
        self.assertIn('name="catalog_id"', html)
        self.assertNotIn('<script>x</script>', html)
        self.assertEqual(render_to_string('basemap_catalog_picker.html', {'basemap_catalog': None}).strip(), '')


class ThirdPartyProvidersTest(SimpleTestCase):
    """Esri y CARTO: XYZ en 3857, sin subdominios, con condiciones y max_zoom."""

    def _third_party(self):
        return [e for e in bc._BUILTIN if e.get('provider') in ('Esri', 'CARTO')]

    def test_entries(self):
        entries = self._third_party()
        self.assertEqual({e['provider'] for e in entries}, {'Esri', 'CARTO'})
        for e in entries:
            self.assertTrue(e.get('terms_url'), e['id'])
            self.assertEqual(e['type'], 'XYZ', e['id'])
            self.assertNotIn('{a-', e['url'], e['id'])  # Cesium no entiende {a-d}
            for ph in ('{z}', '{x}', '{y}'):
                self.assertIn(ph, e['url'], e['id'])
            self.assertIsInstance(e['max_zoom'], int)

    @override_settings(BASEMAP_CATALOG_ENABLE=[])
    def test_disabled_by_default(self):
        ids = {e['id'] for e in bc.get_catalog()}
        self.assertFalse(ids & {e['id'] for e in self._third_party()})
        self.assertIn('ign_pnoa', ids)

    @override_settings(BASEMAP_CATALOG_ENABLE=['Esri', ''])
    def test_enable_by_provider(self):
        providers = {e.get('provider') for e in bc.get_catalog()}
        self.assertIn('Esri', providers)
        self.assertNotIn('CARTO', providers)
        self.assertIn('IGN', providers)

    @override_settings(BASEMAP_CATALOG_ENABLE=['carto_positron'], BASEMAP_CATALOG_DISABLED=['ign'])
    def test_enable_by_id_and_disable_by_provider(self):
        ids = {e['id'] for e in bc.get_catalog()}
        self.assertIn('carto_positron', ids)
        self.assertNotIn('carto_voyager', ids)
        self.assertFalse(any(i.startswith('ign_') for i in ids))

    @override_settings(BASEMAP_CATALOG_ENABLE=['esri', 'carto'])
    def test_xyz_save_and_enrich(self):
        entry = bc.get_entry('esri_light_gray')
        params = {'url': entry['url'], 'key': ''}
        saved = bc.catalog_params_from_post({'catalog_id': 'esri_light_gray'}, 'XYZ', params)
        self.assertEqual(saved, {'catalog_id': 'esri_light_gray', 'max_zoom': 16})
        # Otra URL: deja de ser del catálogo
        self.assertEqual(bc.catalog_params_from_post(
            {'catalog_id': 'esri_light_gray'}, 'XYZ', {'url': 'https://otro/{z}/{x}/{y}.png'}), {})
        enriched = bc.enrich_external_params(dict(params, **saved))
        self.assertEqual(enriched['catalog_attribution_short'], 'Powered by Esri')
        self.assertTrue(enriched['catalog_terms_url'].startswith('https://'))
        # Las del IGN no tienen condiciones propias
        self.assertEqual(bc.enrich_external_params(
            _params_for('ign_pnoa', catalog_id='ign_pnoa'))['catalog_terms_url'], '')
        self.assertTrue(enriched['catalog_thumbnail'].startswith('https://server.arcgisonline.com/'))
        data = bc.serialize_entry(entry)
        self.assertIsInstance(data['license'], str)
        self.assertTrue(data['terms_url'].startswith('https://'))


class SavedLayerKeepsAttributionTest(SimpleTestCase):

    @override_settings(BASEMAP_CATALOG_ENABLE=[], BASEMAP_CATALOG_DISABLED=['carto'])
    def test_disabled_entry_still_enriches_saved_layer(self):
        self.assertIsNone(bc.get_entry('carto_positron'))
        entry = bc.get_known_entry('carto_positron')
        params = {'url': entry['url'], 'catalog_id': 'carto_positron', 'max_zoom': 20}
        enriched = bc.enrich_external_params(params)
        self.assertEqual(enriched['catalog_attribution_short'], '© OpenStreetMap · © CARTO')
        self.assertTrue(enriched['catalog_terms_url'])
        self.assertIsNone(bc.get_known_entry('no_existe'))


class OpenStreetMapEntryTest(SimpleTestCase):

    def test_visible_by_default_as_osm_type(self):
        entry = bc.get_entry('osm_standard')
        self.assertEqual(entry['type'], 'OSM')
        self.assertEqual(entry['url'], '')  # Cesium añade la plantilla a la URL base
        self.assertTrue(bc.thumbnail_url(entry).endswith('/img/basemaps/osm_standard.png'))

    def test_save_with_empty_url(self):
        saved = bc.catalog_params_from_post({'catalog_id': 'osm_standard'}, 'OSM', {'url': '', 'key': ''})
        self.assertEqual(saved, {'catalog_id': 'osm_standard', 'max_zoom': 19})
        # Con una URL propia deja de ser la entrada del catálogo
        self.assertEqual(bc.catalog_params_from_post(
            {'catalog_id': 'osm_standard'}, 'OSM', {'url': 'https://mi.servidor/{z}/{x}/{y}.png'}), {})
        enriched = bc.enrich_external_params({'url': '', 'catalog_id': 'osm_standard'})
        self.assertEqual(enriched['catalog_attribution_short'], '© OpenStreetMap')
        self.assertTrue(enriched['catalog_terms_url'])


class RetiredTypesTest(SimpleTestCase):
    """Bing: fuera del alta, pero se conserva al editar una capa Bing existente."""

    def _form(self, *args, **kwargs):
        from unittest import mock
        from gvsigol_services import forms_services
        from gvsigol_services.models import Layer
        with mock.patch.object(forms_services, 'get_user_layergroups') as groups:
            groups.return_value.order_by.return_value.distinct.return_value = Layer.objects.none()
            return forms_services.ExternalLayerForm(object(), *args, **kwargs)

    def _types(self, form):
        return [c[0] for c in form.fields['type'].choices]

    def test_new_layer_without_bing(self):
        types = self._types(self._form())
        self.assertNotIn('Bing', types)
        self.assertIn('OSM', types)
        self.assertIn('WMTS', types)

    def test_existing_bing_layer_keeps_it(self):
        from gvsigol_services.models import Layer
        layer = Layer(type='Bing')
        layer.pk = 1
        self.assertIn('Bing', self._types(self._form(instance=layer)))
        self.assertIn('Bing', self._types(self._form({'type': 'Bing'})))
