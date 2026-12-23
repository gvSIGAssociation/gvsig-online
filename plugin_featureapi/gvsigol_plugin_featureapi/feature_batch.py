# -*- coding: utf-8 -*-
'''
Guardado por lotes de la edición (F2): partir, unir y dividir elementos en UNA transacción.

POST /api/v1/layers/<lyr_id>/features/batch/?epsg=<n>
{
  "kind": "split" | "join" | "divide",
  "operations": [
    {"op": "delete", "id": 45, "version": 3},
    {"op": "update", "feature": {GeoJSON con la clave primaria y feat_version_gvol},
     "conflicts": "override", "version": 7},                    # opcionales, como el PUT
    {"op": "create", "ref": "f2", "feature": {GeoJSON}}
  ],
  "resources": {"keep": 12 | "f2", "move_from": [45, 46]}       # opcional (unir)
}

- Todo o nada: si una operación falla no se guarda ninguna.
- El servidor aplica siempre borrados -> modificaciones -> altas (así la topología de
  «no solapar» no salta al unir) y, con el histórico activo, todo queda como una sola
  operación con su etiqueta (Partir elemento 12, Unir elementos 12+45, ...).
- Cada operación pasa las mismas validaciones y permisos que su endpoint suelto.

Atributos en lote (F5g): mismo valor en varios elementos, sin tocar su geometría.

{"kind": "attributes", "ids": [12, 45, 46], "properties": {"uso": "Residencial"}}

- Como mucho MAX_OPERATIONS elementos; solo cambian los campos enviados (ni la clave
  primaria, ni la geometría, ni los de versión). El servidor lee la versión de cada
  elemento y la comprueba al modificarlo (409 si alguien lo ha cambiado entretanto).

Copiar de otra capa (F5h): solo altas, con el nombre de la capa de origen para la etiqueta.

{"kind": "copy", "source": "Parcelas", "operations": [{"op": "create", "feature": {GeoJSON}}, ...]}

Respuesta 200: {"txid", "label", "results": [{"index", "op", "id", "ref"?, "feature"?}],
                "resources": {"moved", "errors"}, "cache_task_id"?}
Errores (no se aplica nada): 409 conflicto, 400 topología/trigger/validación (con
"error_code", como los endpoints sueltos), 403, 404, 413; con "index" (posición en
"operations") si el fallo es de una operación.

Compatible con Python 3.6 / Django 2.2 (LIBRA en PRO).
'''
import json
import logging

from django.db import transaction
from django.http import JsonResponse

from gvsigol_plugin_baseapi.validation import HttpException
from gvsigol_plugin_featureapi import serializers, util
from gvsigol_plugin_featureapi.edit_tx import FeatureEditTransaction
from gvsigol_services.models import Layer

logger = logging.getLogger('gvsigol')

MAX_OPERATIONS = 500
KINDS = ('split', 'join', 'divide', 'attributes', 'copy')
# Etiquetas del histórico (en castellano, como las de la calculadora; api_history las traduce)
LABELS = {
    'split': 'Partir elemento {x}',
    'join': 'Unir elementos {x}',
    'divide': 'Dividir elemento {x}',
    'attributes': 'Atributos en lote: {x}',
    'copy': 'Copiar elementos de {x}',
}
# Largo máximo del nombre de la capa de origen en la etiqueta
MAX_SOURCE_LEN = 80
# Orden fijo de aplicación
OP_ORDER = {'delete': 0, 'update': 1, 'create': 2}
MAX_LABEL_IDS = 10


class BatchError(Exception):
    """Fallo de una operación del lote: la HttpException original y su posición."""

    def __init__(self, index, error):
        super(BatchError, self).__init__(getattr(error, 'msg', str(error)))
        self.index = index
        self.error = error


def _bad(msg, code=400):
    return HttpException(code, msg)


def parse_batch(content):
    """Valida la forma del lote. Devuelve (kind, ops, resources) u HttpException."""
    if not isinstance(content, dict):
        raise _bad('Batch malformed: a JSON object is needed')
    kind = content.get('kind')
    if kind not in KINDS:
        raise _bad('Batch malformed: kind must be one of ' + ', '.join(KINDS))
    if kind == 'attributes':
        return kind, parse_attributes(content), None
    operations = content.get('operations')
    if not isinstance(operations, list) or not operations:
        raise _bad('Batch malformed: operations must be a non-empty list')
    if len(operations) > MAX_OPERATIONS:
        raise _bad('Too many operations in the batch (max %d)' % MAX_OPERATIONS, 413)
    ops = []
    refs = set()
    for index, raw in enumerate(operations):
        if not isinstance(raw, dict) or raw.get('op') not in OP_ORDER:
            raise _bad('Batch malformed: operation %d needs op = create, update or delete' % index)
        op = dict(raw, index=index)
        if op['op'] == 'delete':
            try:
                op['id'] = int(raw.get('id'))
            except (TypeError, ValueError):
                raise _bad('Batch malformed: operation %d needs a numeric id' % index)
            if raw.get('version') is not None:
                try:
                    op['version'] = int(raw.get('version'))
                except (TypeError, ValueError):
                    raise _bad('Batch malformed: operation %d has a bad version' % index)
        else:
            feature = raw.get('feature')
            while isinstance(feature, str):
                feature = json.loads(feature)
            if not isinstance(feature, dict):
                raise _bad('Batch malformed: operation %d needs a feature' % index)
            feature.setdefault('type', 'Feature')
            if feature.get('properties') is None:
                feature['properties'] = {}
            feature.setdefault('geometry', None)
            op['feature'] = feature
            if op['op'] == 'create' and raw.get('ref') is not None:
                ref = str(raw.get('ref'))
                if ref in refs:
                    raise _bad('Batch malformed: repeated ref ' + ref)
                refs.add(ref)
                op['ref'] = ref
        ops.append(op)
    if kind == 'copy':
        if any(op['op'] != 'create' for op in ops):
            raise _bad('Batch malformed: a copy only creates features')
        if content.get('resources'):
            raise _bad('Batch malformed: a copy has no resources')
    resources = content.get('resources') or None
    if resources is not None:
        if not isinstance(resources, dict) or resources.get('keep') is None:
            raise _bad('Batch malformed: resources needs keep')
        try:
            resources = {'keep': resources.get('keep'),
                         'move_from': [int(pk) for pk in (resources.get('move_from') or [])]}
        except (TypeError, ValueError):
            raise _bad('Batch malformed: resources.move_from must be a list of ids')
    return kind, ops, resources


# Campos que nunca se cambian en lote (además de la clave primaria y las geometrías)
PROTECTED_FIELDS = ('feat_version_gvol', 'feat_date_gvol')


def parse_attributes(content):
    """
    Atributos en lote: una modificación sin geometría por elemento. La clave primaria y la
    versión se añaden después (prepare_attributes), que necesita la BD.
    """
    ids = content.get('ids')
    properties = content.get('properties')
    if not isinstance(ids, list) or not ids:
        raise _bad('Batch malformed: ids must be a non-empty list')
    if len(ids) > MAX_OPERATIONS:
        raise _bad('Too many features in the batch (max %d)' % MAX_OPERATIONS, 413)
    try:
        ids = [int(pk) for pk in ids]
    except (TypeError, ValueError):
        raise _bad('Batch malformed: ids must be numeric')
    if len(set(ids)) != len(ids):
        raise _bad('Batch malformed: repeated ids')
    if not isinstance(properties, dict) or not properties:
        raise _bad('Batch malformed: properties must be a non-empty object')
    for name in properties:
        if not isinstance(name, str) or not name or name.lower() in PROTECTED_FIELDS:
            raise _bad('Batch malformed: field %s cannot be changed in a batch' % name)
    return [{'op': 'update', 'index': index, 'id': pk,
             'feature': {'type': 'Feature', 'geometry': None, 'properties': dict(properties)}}
            for index, pk in enumerate(ids)]


def prepare_attributes(lyr_id, ops):
    """
    Completa las modificaciones de un lote de atributos con la clave primaria y la versión
    actual de cada elemento (una sola consulta). Comprueba que los campos existen y se
    pueden cambiar. HttpException 400 / BatchError 404 si falta un elemento.
    """
    from psycopg2 import sql as sqlbuilder
    from gvsigol_services import utils as services_utils
    i, table, schema = services_utils.get_db_connect_from_layer(lyr_id)
    with i as con:
        table_info = con.get_table_info(table, schema=schema)
        pk_field = util.get_default_pk_name(table_info)
        columns = set(table_info.get_columns())
        geom_cols = set(con.get_geometry_columns(table, schema=schema) or [])
        names = set(ops[0]['feature']['properties'].keys()) if ops else set()
        for name in sorted(names):
            if name not in columns:
                raise _bad('Batch malformed: the layer has no field %s' % name)
            if name == pk_field or name in geom_cols:
                raise _bad('Batch malformed: field %s cannot be changed in a batch' % name)
        has_version = PROTECTED_FIELDS[0] in columns
        ids = [op['id'] for op in ops]
        query = sqlbuilder.SQL('SELECT {pk}, {ver} FROM {schema}.{table} WHERE {pk} = ANY(%s)').format(
            pk=sqlbuilder.Identifier(pk_field),
            ver=sqlbuilder.Identifier(PROTECTED_FIELDS[0]) if has_version else sqlbuilder.SQL('1'),
            schema=sqlbuilder.Identifier(schema),
            table=sqlbuilder.Identifier(table))
        con.cursor.execute(query, [ids])
        versions = dict((int(row[0]), row[1]) for row in con.cursor.fetchall())
    for op in ops:
        if op['id'] not in versions:
            raise BatchError(op['index'], HttpException(404, 'Feature %s not found' % op['id']))
        props = op['feature']['properties']
        props[pk_field] = op['id']
        version = versions[op['id']]
        # Sin columna de versión la modificación la crea con 1
        props[PROTECTED_FIELDS[0]] = int(version) if version is not None else 1
    return ops


def copy_source(content):
    """Nombre de la capa de origen de una copia, en una línea y recortado (para la etiqueta)."""
    source = content.get('source') if isinstance(content, dict) else None
    if not isinstance(source, str):
        return None
    source = ' '.join(source.split())
    if len(source) > MAX_SOURCE_LEN:
        source = source[:MAX_SOURCE_LEN - 1] + '…'
    return source or None


def build_label(kind, ops, pk_field, source=None):
    """Etiqueta del histórico a partir de las claves que toca el lote (las primeras)."""
    if kind == 'copy':
        return LABELS[kind].format(x=source or '-')
    ids = []
    for op in sorted(ops, key=lambda o: (OP_ORDER[o['op']] != 1, o['index'])):
        if op['op'] == 'create':
            continue
        pk = op['id'] if op['op'] == 'delete' else op['feature']['properties'].get(pk_field)
        if pk is not None and str(pk) not in ids:
            ids.append(str(pk))
    shown = '+'.join(ids[:MAX_LABEL_IDS]) + ('+…' if len(ids) > MAX_LABEL_IDS else '')
    return LABELS[kind].format(x=shown or '-')


def validate_operations(validation, lyr_id, ops):
    """Los mismos permisos y comprobaciones que los endpoints sueltos, antes de abrir la transacción."""
    for op in ops:
        try:
            if op['op'] == 'create':
                validation.check_create_feature(lyr_id, op['feature'])
            elif op['op'] == 'update':
                validation.check_update_feature(lyr_id, op['feature'])
            else:
                validation.check_delete_feature(lyr_id, op['id'])
        except HttpException as e:
            raise BatchError(op['index'], e)


def _feature_epsg(feature, default):
    try:
        name = feature['geometry']['crs']['properties']['name']
        if name.startswith('EPSG:'):
            return int(name.split(':')[1])
    except (KeyError, TypeError, AttributeError, ValueError):
        pass
    return default


def run_batch(validation, lyr_id, kind, ops, resources, username, epsg, source=None):
    """
    Aplica el lote en una transacción. Devuelve el cuerpo de la respuesta (dict) o lanza
    BatchError / HttpException (sin haber guardado nada).
    """
    layer = Layer.objects.get(id=int(lyr_id))
    serializer = serializers.FeatureSerializer()
    pk_field = _pk_field(lyr_id)
    label = build_label(kind, ops, pk_field, source)
    ordered = sorted(ops, key=lambda o: (OP_ORDER[o['op']], o['index']))
    results = []
    refs = {}
    touched_ids = set()
    moved = 0
    resource_errors = []
    txid = None

    with FeatureEditTransaction(lyr_id, label=label) as tx:
        for op in ordered:
            try:
                if op['op'] == 'delete':
                    serializer.delete(validation, lyr_id, op['id'], op.get('version'), tx=tx)
                    results.append({'index': op['index'], 'op': 'delete', 'id': op['id']})
                    continue
                op_epsg = _feature_epsg(op['feature'], epsg)
                if op['op'] == 'update':
                    override = op.get('conflicts') == 'override'
                    version = int(op.get('version', -1)) if override else -1
                    feat = serializer.update(validation, lyr_id, op['feature'], override, version,
                                             username, op_epsg, tx=tx)
                else:
                    feat = serializer.create(validation, lyr_id, op['feature'], username, op_epsg, tx=tx)
            except HttpException as e:
                raise BatchError(op['index'], e)
            except Exception as e:
                logger.exception('Feature batch: operation %s failed (layer %s)', op['index'], lyr_id)
                raise BatchError(op['index'], HttpException(400, 'Unexpected error: ' + format(e)))
            fid = _feature_id(feat, pk_field)
            item = {'index': op['index'], 'op': op['op'], 'id': fid, 'feature': feat}
            if op.get('ref'):
                item['ref'] = op['ref']
                refs[op['ref']] = fid
            touched_ids.add(str(fid))
            results.append(item)

        if resources and resources['move_from']:
            keep = resources['keep']
            keep_id = refs.get(str(keep), keep)
            deleted = set(str(r['id']) for r in results if r['op'] == 'delete')
            # Solo entre elementos de este lote: el que se conserva y los borrados
            if str(keep_id) not in touched_ids:
                raise HttpException(400, 'Batch malformed: resources.keep is not a feature of the batch')
            if not set(str(pk) for pk in resources['move_from']) <= deleted:
                raise HttpException(400, 'Batch malformed: resources.move_from must be deleted in the batch')
            from gvsigol_services import layer_history
            # El movimiento (BD de Django) envuelve el COMMIT de la edición: si este falla,
            # Django lo deshace. Solo queda el hueco de que falle el COMMIT de Django después.
            try:
                with transaction.atomic():
                    moved = layer_history.move_resources(tx.con.cursor, layer, resources['move_from'],
                                                         int(keep_id), label=label)
                    txid = tx.commit()
            except Exception as e:
                if tx.open:
                    raise  # no se ha confirmado nada: falla el lote entero
                logger.exception('Feature batch: resources not moved after commit (layer %s)', lyr_id)
                moved = 0
                resource_errors.append(format(e))
        else:
            txid = tx.commit()

    history_active = util.handled_by_layer_history(lyr_id, 2)
    body = {
        'txid': txid if history_active else None,
        'label': label,
        'results': sorted(results, key=lambda r: r['index']),
        'resources': {'moved': moved, 'errors': resource_errors},
    }
    return body


def _pk_field(lyr_id):
    from gvsigol_services import utils as services_utils
    i, table, schema = services_utils.get_db_connect_from_layer(lyr_id)
    with i as con:
        return util.get_default_pk_name(con.get_table_info(table, schema=schema))


def _feature_id(feat, pk_field):
    props = (feat or {}).get('properties') or {}
    if props.get(pk_field) is not None:
        return props.get(pk_field)
    return (feat or {}).get('id')


def error_response(batch_error, lyr_id, epsg, handle_feature_error):
    """Respuesta de error de una operación: el formato de siempre más su «index»."""
    e = batch_error.error
    response = handle_feature_error(e, lyr_id, epsg) if isinstance(e, HttpException) else None
    if response is not None:
        data = json.loads(response.content.decode('utf-8'))
        status = response.status_code
    else:
        # Sin error_code: la SPA lo trata como sus errores genéricos (409 = conflicto por el código)
        status = getattr(e, 'code', 400) or 400
        data = {'message': getattr(e, 'msg', str(e))}
    data['index'] = batch_error.index
    return JsonResponse(data, status=status)
