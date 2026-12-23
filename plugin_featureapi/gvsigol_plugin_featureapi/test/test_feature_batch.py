# -*- coding: utf-8 -*-
"""
Comprobaciones sin BD del guardado por lotes (feature_batch): forma del lote y etiqueta.

    python manage.py test gvsigol_plugin_featureapi.test.test_feature_batch
"""
import unittest

from gvsigol_plugin_baseapi.validation import HttpException
from gvsigol_plugin_featureapi import feature_batch as fb


def _feature(pk=None, version=1):
    props = {'nombre': 'a', 'feat_version_gvol': version}
    if pk is not None:
        props['ogc_fid'] = pk
    return {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [0, 0]}, 'properties': props}


class ParseBatchTest(unittest.TestCase):

    def parse(self, **content):
        return fb.parse_batch(content)

    def assertBad(self, code=400, **content):
        with self.assertRaises(HttpException) as ctx:
            fb.parse_batch(content)
        self.assertEqual(ctx.exception.code, code)

    def test_valid_split(self):
        kind, ops, resources = self.parse(kind='split', operations=[
            {'op': 'update', 'feature': _feature(12)},
            {'op': 'create', 'ref': 'f2', 'feature': _feature()},
        ])
        self.assertEqual(kind, 'split')
        self.assertEqual([(o['op'], o['index']) for o in ops], [('update', 0), ('create', 1)])
        self.assertEqual(ops[1]['ref'], 'f2')
        self.assertIsNone(resources)

    def test_feature_as_string_and_defaults(self):
        _k, ops, _r = self.parse(kind='divide', operations=[
            {'op': 'create', 'feature': '{"geometry": null, "properties": null}'}])
        self.assertEqual(ops[0]['feature'], {'type': 'Feature', 'geometry': None, 'properties': {}})

    def test_rejects_bad_shapes(self):
        self.assertBad(kind='other', operations=[{'op': 'delete', 'id': 1}])
        self.assertBad(kind='join', operations=[])
        self.assertBad(kind='join', operations=[{'op': 'drop', 'id': 1}])
        self.assertBad(kind='join', operations=[{'op': 'delete', 'id': 'x'}])
        self.assertBad(kind='join', operations=[{'op': 'update'}])
        self.assertBad(kind='split', operations=[{'op': 'create', 'ref': 'a', 'feature': _feature()},
                                                 {'op': 'create', 'ref': 'a', 'feature': _feature()}])
        self.assertBad(kind='join', operations=[{'op': 'delete', 'id': 1}], resources={'move_from': [1]})
        self.assertBad(kind='join', operations=[{'op': 'delete', 'id': 1}], resources={'keep': 2, 'move_from': ['x']})

    def test_too_many_operations(self):
        ops = [{'op': 'delete', 'id': i} for i in range(fb.MAX_OPERATIONS + 1)]
        self.assertBad(413, kind='join', operations=ops)

    def test_resources(self):
        _k, _o, resources = self.parse(kind='join', operations=[{'op': 'delete', 'id': 4}],
                                       resources={'keep': 'f1', 'move_from': ['4']})
        self.assertEqual(resources, {'keep': 'f1', 'move_from': [4]})


class ParseAttributesTest(unittest.TestCase):

    def assertBad(self, code=400, **content):
        with self.assertRaises(HttpException) as ctx:
            fb.parse_batch(dict(content, kind='attributes'))
        self.assertEqual(ctx.exception.code, code)

    def test_one_update_without_geometry_per_feature(self):
        kind, ops, resources = fb.parse_batch({'kind': 'attributes', 'ids': [12, '45'], 'properties': {'uso': 'R'}})
        self.assertEqual(kind, 'attributes')
        self.assertIsNone(resources)
        self.assertEqual([(o['op'], o['index'], o['id']) for o in ops], [('update', 0, 12), ('update', 1, 45)])
        self.assertEqual(ops[0]['feature'], {'type': 'Feature', 'geometry': None, 'properties': {'uso': 'R'}})
        # Cada elemento con su copia de las propiedades (luego se les pone la clave y la versión)
        self.assertIsNot(ops[0]['feature']['properties'], ops[1]['feature']['properties'])

    def test_rejects_bad_shapes(self):
        self.assertBad(ids=[], properties={'uso': 'R'})
        self.assertBad(ids=[1, 'x'], properties={'uso': 'R'})
        self.assertBad(ids=[1, 1], properties={'uso': 'R'})
        self.assertBad(ids=[1], properties={})
        self.assertBad(ids=[1], properties=['uso'])
        self.assertBad(ids=[1], properties={'feat_version_gvol': 3})
        self.assertBad(ids=[1], properties={'FEAT_DATE_GVOL': 'now()'})

    def test_too_many_features(self):
        self.assertBad(413, ids=list(range(fb.MAX_OPERATIONS + 1)), properties={'uso': 'R'})
        ops = fb.parse_batch({'kind': 'attributes', 'ids': list(range(fb.MAX_OPERATIONS)), 'properties': {'uso': 'R'}})[1]
        self.assertEqual(len(ops), fb.MAX_OPERATIONS)

    def test_label(self):
        ops = fb.parse_batch({'kind': 'attributes', 'ids': [3, 4], 'properties': {'uso': 'R'}})[1]
        for op in ops:
            op['feature']['properties']['ogc_fid'] = op['id']
        self.assertEqual(fb.build_label('attributes', ops, 'ogc_fid'), 'Atributos en lote: 3+4')


class ParseCopyTest(unittest.TestCase):

    def test_only_creates(self):
        kind, ops, resources = fb.parse_batch({'kind': 'copy', 'source': 'Parcelas', 'operations': [
            {'op': 'create', 'feature': _feature()}, {'op': 'create', 'feature': _feature()}]})
        self.assertEqual(kind, 'copy')
        self.assertEqual([o['op'] for o in ops], ['create', 'create'])
        self.assertIsNone(resources)
        for content in (
            {'kind': 'copy', 'operations': [{'op': 'create', 'feature': _feature()}, {'op': 'delete', 'id': 3}]},
            {'kind': 'copy', 'operations': [{'op': 'update', 'feature': _feature(12)}]},
            {'kind': 'copy', 'operations': [{'op': 'create', 'feature': _feature()}], 'resources': {'keep': 1}},
        ):
            with self.assertRaises(HttpException) as ctx:
                fb.parse_batch(content)
            self.assertEqual(ctx.exception.code, 400)

    def test_source_and_label(self):
        self.assertEqual(fb.copy_source({'source': '  Parcelas\n municipales '}), 'Parcelas municipales')
        self.assertIsNone(fb.copy_source({'source': '   '}))
        self.assertIsNone(fb.copy_source({'source': 12}))
        long = fb.copy_source({'source': 'x' * 200})
        self.assertEqual(len(long), fb.MAX_SOURCE_LEN)
        self.assertTrue(long.endswith('…'))
        self.assertEqual(fb.build_label('copy', [], 'ogc_fid', 'Parcelas'), 'Copiar elementos de Parcelas')
        self.assertEqual(fb.build_label('copy', [], 'ogc_fid'), 'Copiar elementos de -')


class BuildLabelTest(unittest.TestCase):

    def ops(self, *items):
        return fb.parse_batch({'kind': 'join', 'operations': list(items)})[1]

    def test_join_label_starts_with_the_kept_feature(self):
        ops = self.ops({'op': 'delete', 'id': 45}, {'op': 'update', 'feature': _feature(12)},
                       {'op': 'delete', 'id': 46})
        self.assertEqual(fb.build_label('join', ops, 'ogc_fid'), 'Unir elementos 12+45+46')

    def test_split_label_ignores_new_fragments(self):
        ops = self.ops({'op': 'update', 'feature': _feature(7)}, {'op': 'create', 'feature': _feature()})
        self.assertEqual(fb.build_label('split', ops, 'ogc_fid'), 'Partir elemento 7')

    def test_long_label_is_cut(self):
        ops = self.ops(*[{'op': 'delete', 'id': i} for i in range(20)])
        label = fb.build_label('join', ops, 'ogc_fid')
        self.assertTrue(label.endswith('+…'))
        self.assertEqual(label.count('+'), fb.MAX_LABEL_IDS)

    def test_labels_are_translated_by_the_history_export(self):
        from gvsigol_plugin_featureapi import api_history
        texts = api_history._export_texts('en')
        self.assertEqual(api_history._translate_label('Unir elementos 12+45', texts), 'Join features 12+45')
        self.assertEqual(api_history._translate_label('Partir elemento 7', texts), 'Split feature 7')
        self.assertEqual(api_history._translate_label('Dividir elemento 7', texts), 'Divide feature 7')
        self.assertEqual(api_history._translate_label('Atributos en lote: 3+4', texts), 'Batch attributes: 3+4')
        self.assertEqual(api_history._translate_label('Copiar elementos de Parcelas', texts), 'Copy features from Parcelas')


if __name__ == '__main__':
    unittest.main()
