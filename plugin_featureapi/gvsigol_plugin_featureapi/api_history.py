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
import datetime
import logging

from django.http.response import JsonResponse
from django.utils import dateparse, timezone
from rest_framework.permissions import IsAuthenticated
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
        if w.get('date'):
            w['date'] = _iso(w['date'])
    return warnings or []


def _untracked(layer, lct):
    """Cambios que el historial no controla (para el aviso del visor); None si falla."""
    if lct is None or not lct.is_installed:
        return None
    try:
        info = lh.untracked_changes(layer)
        _serialize_warnings(info['columns'])
        return info
    except Exception:
        LOGGER.exception("Layer history: cannot check untracked changes")
        return None


def _serialize_changes(changes):
    for c in changes:
        c['date'] = _iso(c['date'])
    return changes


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
            for op in ops:
                op['date'] = _iso(op['date'])
            return JsonResponse({'total': total, 'limit': limit, 'offset': offset, 'operations': ops})
        except Exception as e:
            return _error_response(e)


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
            return JsonResponse({'txid': int(txid), 'limit': limit, 'offset': offset,
                                 'changes': _serialize_changes(changes),
                                 'columns': columns})
        except Exception as e:
            return _error_response(e)


class LayerHistoryFeatureView(APIView):
    '''GET -> versiones de un registro (también si está borrado).'''
    permission_classes = [IsAuthenticated]

    def get(self, request, lyr_id, feat_id):
        try:
            layer = _get_layer(request, lyr_id)
            return JsonResponse({'feat_id': feat_id,
                                 'versions': _serialize_changes(lh.feature_history(layer, feat_id))})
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
            return JsonResponse({'limit': limit, 'offset': offset, 'features': _serialize_changes(deleted)})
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
