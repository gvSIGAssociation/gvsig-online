'''
    gvSIG Online.
    Copyright (C) 2010-2026 SCOLAB.

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU Affero General Public License as
    published by the Free Software Foundation, either version 3 of the
    License, or (at your option) any later version.

    Histórico de cambios de las capas (ver gvsigol_services.layer_history):
    consulta de operaciones y versiones, restauración a una fecha y deshacer.
    Todo requiere permiso de EDICIÓN en la capa.
'''
import csv
import datetime
import json
import logging
import re

from django.http import StreamingHttpResponse
from django.http.response import JsonResponse
from django.utils import dateparse, timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import BaseRenderer, JSONRenderer
from rest_framework.views import APIView

from gvsigol_plugin_baseapi.validation import Validation, HttpException
from gvsigol_services import layer_history as lh
from gvsigol_services import utils as services_utils
from gvsigol_services.models import Layer

LOGGER = logging.getLogger(__name__)

MAX_LIMIT = 500
MAX_RESTORE_PKS = 10000


def parse_datetime_param(value, name='date'):
    """ISO 8601 (2026-12-09T10:30[:00][+01:00]) o d/m/Y H:M[:S]. Sin zona: hora local."""
    if value in (None, ''):
        return None
    value = str(value).strip()
    parsed = None
    try:
        parsed = dateparse.parse_datetime(value)
    except ValueError:
        parsed = None
    if parsed is None:
        for fmt in ('%d/%m/%Y %H:%M:%S', '%d/%m/%Y %H:%M', '%d/%m/%Y'):
            try:
                parsed = datetime.datetime.strptime(value, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        d = dateparse.parse_date(value) if len(value) == 10 else None
        if d:
            parsed = datetime.datetime(d.year, d.month, d.day)
    if parsed is None:
        raise HttpException(400, "Bad parameter {}. Use ISO 8601 (YYYY-MM-DDTHH:MM:SS) or d/m/Y H:M".format(name))
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return parsed


def _int_param(params, name, default, maximum=None):
    try:
        value = int(params.get(name, default))
    except (TypeError, ValueError):
        raise HttpException(400, "Bad parameter {}. The value must be an integer".format(name))
    if value < 0:
        raise HttpException(400, "Bad parameter {}".format(name))
    return min(value, maximum) if maximum else value


def _bool(value):
    return value in (True, 'true', 'True', '1', 1, 'yes')


def _iso(value):
    return timezone.localtime(value).isoformat() if value else None


def _serialize_warnings(warnings):
    """Avisos de cambios no controlados por el historial, con las fechas en hora local."""
    for w in warnings or []:
        for key in ('date', 'date_from', 'date_to'):
            if w.get(key):
                w[key] = _iso(w[key])
    return warnings or []


def _untracked(layer, lct):
    """Cambios que el historial no controla (para el aviso del visor); None si falla."""
    if lct is None or not lct.is_installed:
        return None
    try:
        info = lh.untracked_changes(layer)
        _serialize_warnings(info['columns'])
        _serialize_warnings(info.get('gaps'))
        return info
    except Exception:
        LOGGER.exception("Layer history: cannot check untracked changes")
        return None


def _serialize_changes(changes, texts=None):
    for c in changes:
        c['date'] = _iso(c['date'])
        if texts is not None:
            c['label'] = _translate_label(c.get('label'), texts) or c.get('label')
    return changes


def _request_texts(request):
    """Textos en el idioma del visor (?lang=), para traducir las etiquetas de operación."""
    return _export_texts(request.GET.get('lang') or getattr(request, 'LANGUAGE_CODE', None))


def _get_layer(request, lyr_id, need_active=True):
    """Capa con permiso de edición y (opcionalmente) histórico activo."""
    validation = Validation(request)
    layer = Layer.objects.select_related('datastore', 'layer_group').filter(id=int(lyr_id)).first()
    if layer is None:
        raise HttpException(404, "Layer NOT found")
    validation.layer_type_postgis(layer)
    validation.check_edit_permission(layer)
    if need_active and lh.get_layer_history(layer) is None:
        raise HttpException(404, "The layer has no change history")
    return layer


def _clear_layer_cache(layer):
    """Tras restaurar, la caché de teselas de la capa deja de ser válida."""
    try:
        if layer.cached or (layer.layer_group and layer.layer_group.cached):
            from gvsigol_services.views import _layer_cache_clear
            _layer_cache_clear(layer.id)
    except Exception:
        LOGGER.exception("Error clearing cache after restoring layer history")


def _error_response(e):
    if isinstance(e, HttpException):
        return JsonResponse({'error': e.msg}, status=e.code)
    if isinstance(e, lh.RestoreConflict):
        return JsonResponse({'error': str(e), 'conflicts': e.pks}, status=409)
    if isinstance(e, lh.LayerHistoryError):
        return JsonResponse({'error': str(e)}, status=400)
    if isinstance(e, Layer.DoesNotExist):
        return JsonResponse({'error': "Layer NOT found"}, status=404)
    LOGGER.exception("Layer history error")
    return JsonResponse({'error': "Unexpected error"}, status=500)


class LayerHistoryStatusView(APIView):
    '''GET -> si la capa tiene histórico y si el usuario puede consultarlo/restaurar.'''
    permission_classes = [IsAuthenticated]

    def get(self, request, lyr_id):
        try:
            layer = Layer.objects.select_related('datastore').get(id=int(lyr_id))
            if not services_utils.can_read_layer(request, layer):
                raise HttpException(403, "The user does not have permission to read this layer")
            lct = lh.get_layer_history(layer)
            return JsonResponse({
                'layer_id': layer.id,
                'available': lct is not None,
                'active': bool(lct and lct.is_enabled),
                'since': _iso(lh.history_since(lct)) if lct else None,
                'retention_days': lct.retention_days if lct else None,
                'can_restore': lct is not None and services_utils.can_write_layer(request, layer),
                'can_export': lct is not None and request.user.is_superuser,
                'untracked': _untracked(layer, lct),
            })
        except Exception as e:
            return _error_response(e)


class LayerHistoryView(APIView):
    '''GET ?from&to&user&limit&offset -> operaciones (transacciones), de la más reciente a la más antigua.'''
    permission_classes = [IsAuthenticated]

    def get(self, request, lyr_id):
        try:
            layer = _get_layer(request, lyr_id)
            limit = _int_param(request.GET, 'limit', 50, MAX_LIMIT)
            offset = _int_param(request.GET, 'offset', 0)
            total, ops = lh.list_operations(
                layer,
                date_from=parse_datetime_param(request.GET.get('from'), 'from'),
                date_to=parse_datetime_param(request.GET.get('to'), 'to'),
                user=request.GET.get('user') or None,
                limit=limit, offset=offset)
            texts = _request_texts(request)
            for op in ops:
                op['date'] = _iso(op['date'])
                op['label'] = _translate_label(op['label'], texts) or op['label']
            return JsonResponse({'total': total, 'limit': limit, 'offset': offset, 'operations': ops})
        except Exception as e:
            return _error_response(e)


# Textos del CSV en el idioma del visor (?lang=). La etiqueta de la operación
# ("Calculadora: campo X"...) se guarda al hacer el cambio y sale tal cual.
EXPORT_TEXTS = {
    'es': {
        'columns': ('fecha', 'usuario', 'operacion', 'transaccion', 'cambio', 'registro',
                    'campo', 'valor_anterior', 'valor_nuevo', 'fuera_de_gvsigol'),
        'changes': {'insert': 'alta', 'update': 'modificacion', 'delete': 'borrado',
                    'geometry': 'geometria', 'column_values': 'valores_columna_borrada',
                    'column_added': 'columna_anadida', 'column_removed': 'columna_borrada'},
        'yes': 'si', 'error': 'La exportación se ha interrumpido',
    },
    'en': {
        'columns': ('date', 'user', 'operation', 'transaction', 'change', 'record',
                    'field', 'previous_value', 'new_value', 'outside_gvsigol'),
        'changes': {'insert': 'insert', 'update': 'update', 'delete': 'delete',
                    'geometry': 'geometry', 'column_values': 'deleted_column_values',
                    'column_added': 'column_added', 'column_removed': 'column_removed'},
        'yes': 'yes', 'error': 'The export was interrupted',
    },
    'ca': {
        'columns': ('data', 'usuari', 'operacio', 'transaccio', 'canvi', 'registre',
                    'camp', 'valor_anterior', 'valor_nou', 'fora_de_gvsigol'),
        'changes': {'insert': 'alta', 'update': 'modificacio', 'delete': 'esborrat',
                    'geometry': 'geometria', 'column_values': 'valors_columna_esborrada',
                    'column_added': 'columna_afegida', 'column_removed': 'columna_esborrada'},
        'yes': 'si', 'error': "L'exportació s'ha interromput",
    },
    'pt-pt': {
        'columns': ('data', 'utilizador', 'operacao', 'transacao', 'alteracao', 'registo',
                    'campo', 'valor_anterior', 'valor_novo', 'fora_do_gvsigol'),
        'changes': {'insert': 'insercao', 'update': 'modificacao', 'delete': 'eliminacao',
                    'geometry': 'geometria', 'column_values': 'valores_coluna_eliminada',
                    'column_added': 'coluna_adicionada', 'column_removed': 'coluna_eliminada'},
        'yes': 'sim', 'error': 'A exportação foi interrompida',
    },
    'pt-br': {
        'columns': ('data', 'usuario', 'operacao', 'transacao', 'alteracao', 'registro',
                    'campo', 'valor_anterior', 'valor_novo', 'fora_do_gvsigol'),
        'changes': {'insert': 'inclusao', 'update': 'alteracao', 'delete': 'exclusao',
                    'geometry': 'geometria', 'column_values': 'valores_coluna_excluida',
                    'column_added': 'coluna_adicionada', 'column_removed': 'coluna_excluida'},
        'yes': 'sim', 'error': 'A exportação foi interrompida',
    },
}


# Etiquetas de operación que guarda gvSIG Online: unas van siempre en español y
# otras en el idioma del servidor al hacer el cambio. Se reconocen en cualquiera
# de ellos y se escriben en el idioma de la exportación.
LABEL_PATTERNS = (
    ('calculator', re.compile(r'^Calculadora: campo (?P<x>.+)$')),
    ('restore', re.compile(r'^Restauración a (?P<x>.+)$')),
    ('undo', re.compile(r'^Deshacer operación (?P<x>\d+)$')),
    ('delete_field', re.compile(r'^(?:Delete field|Borrar campo|Esborrar camp|Excluir campo): (?P<x>.+)$')),
    ('resource_added', re.compile(r'^Recurso multimedia añadido: (?P<x>.*)$')),
    ('resource_deleted', re.compile(r'^Recurso multimedia eliminado: (?P<x>.*)$')),
    # Operaciones de la edición guardadas por lotes (api_feature.FeaturesBatchView)
    ('split', re.compile(r'^Partir elemento (?P<x>.+)$')),
    ('join', re.compile(r'^Unir elementos (?P<x>.+)$')),
    ('divide', re.compile(r'^Dividir elemento (?P<x>.+)$')),
    ('attributes', re.compile(r'^Atributos en lote: (?P<x>.+)$')),
    ('copy', re.compile(r'^Copiar elementos de (?P<x>.+)$')),
    ('outside', re.compile(r'^(?:Column changes made outside gvSIG Online|Cambios de columnas hechos fuera de gvSIG Online|'
                           r'Canvis de columnes fets fora de gvSIG Online|Alterações de colunas feitas fora do gvSIG Online)$')),
)
LABEL_TEXTS = {
    'es': {'split': 'Partir elemento {x}', 'join': 'Unir elementos {x}', 'divide': 'Dividir elemento {x}',
           'attributes': 'Atributos en lote: {x}', 'copy': 'Copiar elementos de {x}',
           'calculator': 'Calculadora: campo {x}', 'restore': 'Restauración a {x}',
           'undo': 'Deshacer operación {x}', 'delete_field': 'Borrar campo: {x}',
           'resource_added': 'Recurso multimedia añadido: {x}', 'resource_deleted': 'Recurso multimedia eliminado: {x}',
           'outside': 'Cambios de columnas hechos fuera de gvSIG Online'},
    'en': {'split': 'Split feature {x}', 'join': 'Join features {x}', 'divide': 'Divide feature {x}',
           'attributes': 'Batch attributes: {x}', 'copy': 'Copy features from {x}',
           'calculator': 'Calculator: field {x}', 'restore': 'Restore to {x}',
           'undo': 'Undo operation {x}', 'delete_field': 'Delete field: {x}',
           'resource_added': 'Multimedia resource added: {x}', 'resource_deleted': 'Multimedia resource removed: {x}',
           'outside': 'Column changes made outside gvSIG Online'},
    'ca': {'split': 'Partir element {x}', 'join': 'Unir elements {x}', 'divide': 'Dividir element {x}',
           'attributes': 'Atributs en lot: {x}', 'copy': 'Copiar elements de {x}',
           'calculator': 'Calculadora: camp {x}', 'restore': 'Restauració a {x}',
           'undo': 'Desfer operació {x}', 'delete_field': 'Esborrar camp: {x}',
           'resource_added': 'Recurs multimèdia afegit: {x}', 'resource_deleted': 'Recurs multimèdia eliminat: {x}',
           'outside': 'Canvis de columnes fets fora de gvSIG Online'},
    'pt-pt': {'split': 'Partir elemento {x}', 'join': 'Unir elementos {x}', 'divide': 'Dividir elemento {x}',
              'attributes': 'Atributos em lote: {x}', 'copy': 'Copiar elementos de {x}',
              'calculator': 'Calculadora: campo {x}', 'restore': 'Restauro para {x}',
           'undo': 'Anular operação {x}', 'delete_field': 'Eliminar campo: {x}',
           'resource_added': 'Recurso multimédia adicionado: {x}', 'resource_deleted': 'Recurso multimédia eliminado: {x}',
           'outside': 'Alterações de colunas feitas fora do gvSIG Online'},
    'pt-br': {'split': 'Dividir feição {x}', 'join': 'Unir feições {x}', 'divide': 'Separar feição {x}',
              'attributes': 'Atributos em lote: {x}', 'copy': 'Copiar feições de {x}',
              'calculator': 'Calculadora: campo {x}', 'restore': 'Restauração para {x}',
              'undo': 'Desfazer operação {x}', 'delete_field': 'Excluir campo: {x}',
              'resource_added': 'Recurso multimídia adicionado: {x}', 'resource_deleted': 'Recurso multimídia removido: {x}',
           'outside': 'Alterações de colunas feitas fora do gvSIG Online'},
}


def _translate_label(label, texts):
    """Etiqueta de operación en el idioma de la exportación (las desconocidas, tal cual)."""
    if not label:
        return ''
    templates = texts['labels']
    parts = []
    for part in str(label).split(', '):
        for kind, pattern in LABEL_PATTERNS:
            match = pattern.match(part)
            if match:
                part = templates[kind].format(x=match.groupdict().get('x', ''))
                break
        parts.append(part)
    return ', '.join(parts)


def _export_texts(lang):
    lang = (lang or 'es').lower().replace('_', '-')
    if lang in EXPORT_TEXTS:
        key = lang
    elif lang.startswith('ca'):
        key = 'ca'
    elif lang.startswith('pt'):
        # El portugués del visor es el de Brasil
        key = 'pt-pt' if lang.endswith('pt') and lang != 'pt' else 'pt-br'
    else:
        key = lang[:2] if lang[:2] in EXPORT_TEXTS else 'es'
    return dict(EXPORT_TEXTS[key], labels=LABEL_TEXTS[key])


def _export_value(value):
    if value is None:
        return ''
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


class _Echo(object):
    def write(self, value):
        return value


class _CsvRenderer(BaseRenderer):
    '''Para que DRF acepte peticiones con Accept: text/csv (si no, responde 406).'''
    media_type = 'text/csv'
    format = 'csv'
    charset = 'utf-8'

    def render(self, data, accepted_media_type=None, renderer_context=None):
        return data


class LayerHistoryExportView(APIView):
    '''GET ?from&to&user -> historial de cambios de la capa en CSV, para auditoría.
    Solo superusuarios: ni staff ni quien tiene permisos sobre la capa.'''
    permission_classes = [IsAuthenticated]
    renderer_classes = [_CsvRenderer, JSONRenderer]

    def get(self, request, lyr_id):
        try:
            if not request.user.is_superuser:
                raise HttpException(403, "Only superusers can export the change history")
            layer = Layer.objects.select_related('datastore', 'datastore__workspace').filter(id=int(lyr_id)).first()
            if layer is None:
                raise HttpException(404, "Layer NOT found")
            if lh.get_layer_history(layer) is None:
                raise HttpException(404, "The layer has no change history")
            date_from = parse_datetime_param(request.GET.get('from'), 'from')
            date_to = parse_datetime_param(request.GET.get('to'), 'to')
            user = request.GET.get('user') or None
        except Exception as e:
            return _error_response(e)

        writer = csv.writer(_Echo(), delimiter=';')
        texts = _export_texts(request.GET.get('lang') or request.LANGUAGE_CODE)

        def rows():
            # BOM: Excel abre el CSV en UTF-8 con los acentos bien
            yield '\ufeff' + writer.writerow(texts['columns'])
            try:
                for row in lh.iter_export_rows(layer, date_from, date_to, user):
                    yield writer.writerow((
                        timezone.localtime(row['date']).strftime('%Y-%m-%d %H:%M:%S'),
                        row['usr'] or '', _translate_label(row['label'], texts), row['txid'],
                        texts['changes'].get(row['change'], row['change']),
                        row['pk'] or '', row['field'] or '',
                        _export_value(row['before']), _export_value(row['after']),
                        texts['yes'] if row.get('outside') else '',
                    ))
            except Exception:
                LOGGER.exception("Layer history export error")
                yield writer.writerow(('ERROR', texts['error']))

        name = '{0}_export_{1}.csv'.format(
            layer.name, timezone.localtime().strftime('%Y%m%d_%H%M'))
        response = StreamingHttpResponse(rows(), content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="{0}"'.format(name)
        return response


class LayerHistoryOperationView(APIView):
    '''GET -> cambios de una operación, con el estado anterior y el posterior de cada registro.'''
    permission_classes = [IsAuthenticated]

    def get(self, request, lyr_id, txid):
        try:
            layer = _get_layer(request, lyr_id)
            limit = _int_param(request.GET, 'limit', 100, MAX_LIMIT)
            offset = _int_param(request.GET, 'offset', 0)
            changes = lh.operation_changes(layer, txid, limit=limit, offset=offset)
            columns = lh.operation_columns(layer, txid)
            if columns and columns.get('outside'):
                _serialize_warnings(columns['outside'])
            resources = lh.operation_resources(layer, txid)
            for r in resources:
                r['date'] = _iso(r['date'])
            return JsonResponse({'txid': int(txid), 'limit': limit, 'offset': offset,
                                 'changes': _serialize_changes(changes, _request_texts(request)),
                                 'columns': columns, 'resources': resources})
        except Exception as e:
            return _error_response(e)


class LayerHistoryFeatureView(APIView):
    '''GET -> versiones de un registro (también si está borrado).'''
    permission_classes = [IsAuthenticated]

    def get(self, request, lyr_id, feat_id):
        try:
            layer = _get_layer(request, lyr_id)
            return JsonResponse({'feat_id': feat_id,
                                 'versions': _serialize_changes(lh.feature_history(layer, feat_id), _request_texts(request))})
        except Exception as e:
            return _error_response(e)


class LayerHistoryDeletedView(APIView):
    '''GET ?from&limit&offset -> registros borrados que se pueden recuperar.'''
    permission_classes = [IsAuthenticated]

    def get(self, request, lyr_id):
        try:
            layer = _get_layer(request, lyr_id)
            limit = _int_param(request.GET, 'limit', 100, MAX_LIMIT)
            offset = _int_param(request.GET, 'offset', 0)
            deleted = lh.deleted_features(
                layer, date_from=parse_datetime_param(request.GET.get('from'), 'from'),
                limit=limit, offset=offset)
            return JsonResponse({'limit': limit, 'offset': offset, 'features': _serialize_changes(deleted, _request_texts(request))})
        except Exception as e:
            return _error_response(e)


class LayerHistoryRestoreView(APIView):
    '''
    POST {date, pks?, dry_run?} -> deja la capa (o los registros pks) como estaba en date.
    Con dry_run solo devuelve cuántos registros se modificarían, recuperarían y eliminarían.
    '''
    permission_classes = [IsAuthenticated]

    def post(self, request, lyr_id):
        try:
            layer = _get_layer(request, lyr_id)
            data = request.data if isinstance(request.data, dict) else {}
            date = parse_datetime_param(data.get('date'))
            if date is None:
                raise HttpException(400, "The parameter date is required")
            if date > timezone.now():
                raise HttpException(400, "The date cannot be in the future")
            pks = data.get('pks') or None
            if pks is not None:
                if not isinstance(pks, list) or len(pks) > MAX_RESTORE_PKS:
                    raise HttpException(400, "Bad parameter pks")
                pks = [str(p) for p in pks]
            dry_run = _bool(data.get('dry_run'))
            result = lh.restore_to_date(layer, date, pks=pks, dry_run=dry_run,
                                        username=request.user.username)
            if not dry_run and (result['deleted'] or result['updated'] or result['inserted']):
                _clear_layer_cache(layer)
            result['date'] = _iso(date)
            _serialize_warnings(result.get('warnings'))
            return JsonResponse(result)
        except Exception as e:
            return _error_response(e)


class LayerHistoryUndoView(APIView):
    '''
    POST {txid, dry_run?, force?} -> deshace una operación. Si algún registro se cambió
    después responde 409 con los registros en conflicto (con force se deshace igualmente).
    '''
    permission_classes = [IsAuthenticated]

    def post(self, request, lyr_id):
        try:
            layer = _get_layer(request, lyr_id)
            data = request.data if isinstance(request.data, dict) else {}
            try:
                txid = int(data.get('txid'))
            except (TypeError, ValueError):
                raise HttpException(400, "The parameter txid is required")
            dry_run = _bool(data.get('dry_run'))
            result = lh.undo_operation(layer, txid, dry_run=dry_run, username=request.user.username,
                                       force=_bool(data.get('force')))
            if not dry_run and (result['deleted'] or result['updated'] or result['inserted']):
                _clear_layer_cache(layer)
            result['txid'] = txid
            _serialize_warnings(result.get('warnings'))
            return JsonResponse(result)
        except Exception as e:
            return _error_response(e)
