
from gvsigol.celery import app as celery_app
from celery.schedules import crontab
from django_celery_beat.models import CrontabSchedule, PeriodicTask, IntervalSchedule
from django.core.mail import send_mail
from django.utils.translation import gettext, override as translation_override
from celery.utils.log import get_task_logger
from gvsigol_plugin_geoetl.utils import get_ttl_hours
from .models import (ETLworkspaces, ETLstatus, cadastral_requests, SendEmails, SendEndpoint,
                     TempETLTable, ETLVisualizerSession, ETLCanvasDelivery)
from gvsigol_services.models import Connection
from gvsigol import settings

from . import etl_tasks, views, etl_raster, etl_cancel, etl_security, etl_graph, etl_history, etl_rowcount, etl_preview, etl_quality
from .settings import GEOETL_DB, ETL_CANVAS_MAX_DELIVERIES, ETL_PREVIEW_ROWS

import psycopg2
from psycopg2 import sql
import json
from datetime import date, datetime, timedelta
import copy
from django.utils import timezone
from django.db import transaction
from django.db.models import F
import requests
import re

logger = get_task_logger(__name__)


def _bump_canvas_delivery(task_id):
    """Increment and return delivery count for a Celery task id (DB-backed)."""
    if not task_id:
        return 1
    with transaction.atomic():
        obj, _created = ETLCanvasDelivery.objects.select_for_update().get_or_create(
            task_id=str(task_id),
            defaults={'deliveries': 0},
        )
        ETLCanvasDelivery.objects.filter(pk=obj.pk).update(
            deliveries=F('deliveries') + 1,
            updated_at=timezone.now(),
        )
        obj.refresh_from_db(fields=['deliveries'])
        return obj.deliveries


def _clear_canvas_delivery(task_id):
    if not task_id:
        return
    ETLCanvasDelivery.objects.filter(task_id=str(task_id)).delete()


def _mark_canvas_poison_error(kwargs, deliveries):
    """Set ETLstatus to Error so the poison message can be acked safely."""
    id_ws = kwargs.get('id_ws')
    username = kwargs.get('username') or 'unknown'
    msg = (
        'ERROR: ETL canvas aborted after %s deliveries (likely OOM / poison message). '
        'Message will be acknowledged to stop requeue. '
        'Check Excel input size/sheet params; ops may need to purge residual queue messages.'
        % deliveries
    )
    if id_ws:
        statusModel = ETLstatus.objects.filter(id_ws=id_ws).first()
        if statusModel:
            statusModel.message = msg
            statusModel.status = 'Error'
            statusModel.save()
    else:
        statusModel = ETLstatus.objects.filter(name='current_canvas.' + username).first()
        if statusModel:
            statusModel.message = msg
            statusModel.status = 'Error'
            statusModel.save()
        else:
            ETLstatus.objects.create(
                name='current_canvas.' + username,
                message=msg,
                status='Error',
                id_ws=None,
                last_exec=timezone.now(),
            )
    logger.error(msg)


def _set_etl_celery_progress(task, progress, status_text):
    if task is None:
        return
    try:
        task.update_state(
            state='PROCESSING',
            meta={'status': status_text, 'progress': int(progress)},
        )
    except Exception:
        logger.exception('Could not update ETL Celery progress')


@celery_app.task(bind=True)
def run_canvas_background(self, **kwargs):

    task_id = getattr(getattr(self, 'request', None), 'id', None)
    deliveries = _bump_canvas_delivery(task_id)
    if deliveries > ETL_CANVAS_MAX_DELIVERIES:
        _mark_canvas_poison_error(kwargs, deliveries)
        _clear_canvas_delivery(task_id)
        return

    try:
        _run_canvas_background_impl(kwargs, task=self)
    finally:
        etl_cancel.end()
        # Clean exit (success or handled exception) → ack; drop counter.
        # OOM/SIGKILL never reaches here, so the counter survives for redelivery.
        _clear_canvas_delivery(task_id)


def _status_row(id_ws, username):
    if id_ws:
        return ETLstatus.objects.filter(id_ws=id_ws).first()
    return ETLstatus.objects.filter(name='current_canvas.' + username).first()


def _mark_cancelled(status_id):
    ETLstatus.objects.filter(pk=status_id).update(
        status=etl_cancel.CANCELLED,
        message=etl_cancel.CANCELLED_MESSAGE,
        visualizer_session_id=None,
        last_end=timezone.now(),
    )
    logger.info('ETL run stopped by user (ETLstatus %s)', status_id)


def _node_start_progress(node_idx, total_nodes):
    """Porcentaje al empezar un nodo: solo cuentan los que ya han terminado."""
    return 10 + 80 * (node_idx - 1) / total_nodes


def _node_reporter(task, status_id, step_msg, node_idx, total_nodes):
    """Avance dentro de un nodo largo: «Running: n1 input_Arcgis (1/2) · 12000/448781 (3%)».

    Si no se sabe el total, «… · 12000» y el porcentaje se queda donde estaba.
    """
    pct = _node_start_progress(node_idx, total_nodes)

    def report(done, total):
        nonlocal pct
        if total:
            text = '%s · %d/%d (%d%%)' % (step_msg, done, total, int(100 * done / total))
            pct = max(pct, 10 + 80 * (node_idx - 1 + done / total) / total_nodes)
        else:
            text = '%s · %d' % (step_msg, done)
        _set_etl_celery_progress(task, pct, text)
        ETLstatus.objects.filter(pk=status_id).update(message=text)
    return report


def _run_canvas_background_impl(kwargs, task=None):

    # Vista previa de un nodo («ejecutar hasta aquí»): ver etl_preview
    preview = kwargs.get('preview') or None
    if preview:
        kwargs = dict(kwargs, concat=False)

    if kwargs["concat"]:
        listConcatIds = kwargs["jsonCanvas"]

    else:
        listConcatIds = [kwargs["id_ws"]]


    errormsg = ''
    
    # Historial y recuento de filas: uno por ejecución, también en una concatenación
    run = {'first': True, 'id': None, 'counter': None}
    try:
        for wspc in listConcatIds:
        
            if kwargs["concat"]:
                id_ws = kwargs["id_ws"]
                etl_ws  = ETLworkspaces.objects.get(id=int(wspc))
                jsonCanvas = json.loads(etl_ws.workspace)
                username = kwargs["username"]
                if etl_ws.parameters:
                    params = json.loads(etl_ws.parameters)
                else:
                    params = etl_ws.parameters
            else:
                jsonCanvas = kwargs["jsonCanvas"]
                id_ws = kwargs["id_ws"]
                username = kwargs["username"]
                params = kwargs["parameters"]

            # Detenido mientras esperaba en la cola: el Stop va ligado a este task id
            # para que un STOPPING antiguo no anule una ejecución programada posterior.
            own_task_id = getattr(getattr(task, 'request', None), 'id', None) if task else None
            previous = _status_row(id_ws, username)
            if (previous and previous.status == etl_cancel.STOPPING and own_task_id
                    and previous.celery_task_id == str(own_task_id)):
                _mark_cancelled(previous.pk)
                break

            if id_ws:
                # Obtener el nombre del workspace para usar en el status
                try:
                    etl_ws = ETLworkspaces.objects.get(id=int(wspc) if kwargs["concat"] else int(id_ws))
                    ws_name = etl_ws.name
                except:
                    ws_name = 'workspace_' + str(id_ws)
            
                celery_task_id = getattr(getattr(task, 'request', None), 'id', None) if task else None
                # Usar update_or_create para evitar duplicados (thread-safe)
                defaults = {
                    'name': ws_name,
                    'message': 'Running',
                    'status': 'Running',
                    'visualizer_session_id': None,
                }
                if run['first']:
                    # En una concatenación cada proceso vuelve a pasar por aquí: el inicio es el del primero
                    defaults['last_exec'] = timezone.now()
                    defaults['node_counts'] = None
                if celery_task_id:
                    defaults['celery_task_id'] = str(celery_task_id)
                statusModel, created = ETLstatus.objects.update_or_create(
                    id_ws=id_ws,
                    defaults=defaults,
                )
            else:
                celery_task_id = getattr(getattr(task, 'request', None), 'id', None) if task else None
                # Para canvas actuales (no guardados), usar get_or_create
                defaults = {
                    'message': 'Running',
                    'status': 'Running',
                    'id_ws': None,
                    'last_exec': timezone.now(),
                    'visualizer_session_id': None,
                    'node_counts': None,
                }
                if celery_task_id:
                    defaults['celery_task_id'] = str(celery_task_id)
                statusModel, created = ETLstatus.objects.get_or_create(
                    name='current_canvas.' + username,
                    defaults=defaults,
                )
                if not created:
                    statusModel.message = 'Running'
                    statusModel.status = 'Running'
                    statusModel.last_exec = timezone.now()
                    statusModel.visualizer_session_id = None
                    statusModel.node_counts = None
                    if celery_task_id:
                        statusModel.celery_task_id = str(celery_task_id)
                    statusModel.save()
        
            if run['first']:
                run['first'] = False
                run_name = ''
                if id_ws:
                    run_name = ETLworkspaces.objects.filter(id=id_ws).values_list('name', flat=True).first() or statusModel.name
                run['id'] = etl_history.start_run(
                    statusModel, run_name, etl_history.trigger_of(kwargs), username, concat=kwargs['concat'])
                run['counter'] = etl_rowcount.RunCounter(statusModel.pk)
            counter = run['counter']

            # Un nodo que no se ha aceptado en el editor llega como null: se avisa en lugar de romper el motor
            # (antes la tarea fallaba al instante y el editor se quedaba en "Running" para siempre).
            if any(item is None for item in jsonCanvas):
                statusModel.message = ('ERROR: Hay nodos sin configurar. Abre los nodos cuya rueda esté en rojo, '
                                       'revisa sus parámetros y pulsa Aceptar.')
                statusModel.status = 'Error'
                statusModel.save()
                logger.error('ETL canvas con nodos sin configurar (elementos null)')
                continue

            _set_etl_celery_progress(task, 5, 'Running')
            status_id = statusModel.pk
            # Avisos de los nodos «Comprobar datos» configurados para avisar (no para parar)
            etl_quality.reset_warnings()
            etl_cancel.begin(status_id)

            # Propietario de los modelos guardados: el dueño del workspace (quien lo comparte da permiso de
            # ejecución) o, en un canvas sin guardar, el usuario que ejecuta.
            models_owner = username
            if id_ws:
                try:
                    workspace_owner = ETLworkspaces.objects.filter(id=id_ws).values_list('username', flat=True).first()
                    if workspace_owner:
                        models_owner = workspace_owner
                except Exception:
                    logger.exception('No se pudo determinar el propietario del workspace %s', id_ws)

            # Permisos de conexión: quien envía el JSON desde el editor, o el dueño del workspace guardado
            # (ejecuciones desde la lista y tareas programadas).
            auth_username = kwargs.get('auth_username') or models_owner

            nodes, edges, sortedList = etl_graph.build_graph(jsonCanvas)

            tables_list_name =[]

            move = []

            loop_list = ['sin parámetro de usuario variable']

            #### Visualizer: layer order only. Session is created lazily when data
            #### actually arrives at an output_Visualizer node.
            visualizer_session = None
            visualizer_node_order = {}   # node_id -> layer_order (0-based)
            _vis_idx = 0
            for s in sortedList:
                for n in nodes:
                    if s == n[0] and n[1]['type'] == 'output_Visualizer':
                        visualizer_node_order[n[1]['id']] = _vis_idx
                        _vis_idx += 1
            #### ####

            try:

                # El JSON del canvas llega del cliente: tipos de nodo y conexiones se validan aquí,
                # no solo en el editor.
                errormsg = 'ERROR: '
                for n in nodes:
                    etl_security.resolve_node_function(etl_tasks, n[1].get('type'))
                node_params = []
                for n in nodes:
                    try:
                        node_params.append(n[1]['entities'][0]['parameters'][0])
                    except (KeyError, IndexError, TypeError):
                        pass
                etl_security.assert_connections_allowed(
                    auth_username,
                    etl_security.canvas_connection_names(
                        node_params,
                        params if params and not statusModel.name.startswith('current_canvas') else None,
                    ),
                )

                if preview:
                    preview_idx, preview_included, preview_incoming = etl_preview.plan(
                        nodes, edges, preview['node_id'])
                    sortedList = [x for x in sortedList if x in preview_included]
                    preview_tables = None

                if params and not statusModel.name.startswith('current_canvas'):
                    if len(params['sql-before']) > 0 and not preview:
                        executeSQL(params['db'], params['sql-before'])
            
                    if params['checkbox-user-params'] == 'True':

                        if params['radio-params-user'] == 'integer':
                            loop_list = [*range(params['init-loop-integer-user-params'], params['end-loop-integer-user-params']+1, 1)]
                        elif params['radio-params-user'] == 'postgres':
                            loop_list = getLoopListFromPostgres(params)

                    json_user_params = params['json-user-params']

                if preview:
                    # Con bucle de parámetros, la vista previa usa el primer valor
                    loop_list = loop_list[:1]

                for iter_value in loop_list:

                    if params and not statusModel.name.startswith('current_canvas'):
                        print('Valor del parámetro de usuario variable: '+str(iter_value))
                        if params['checkbox-user-params'] == 'True':                    
                            json_user_params[params['loop-user-params']] = iter_value

                    #going down the sorted list of tasks and executing them
                    total_nodes = max(len(sortedList), 1)
                    node_idx = 0
                    for s in sortedList:
                        for n in nodes:
                            if s == n[0]:
                            
                                #get parameters for the task
                                try:
                                    parameters_copy = n[1]['entities'][0]['parameters'][0]
                                    parameters_copy['id'] = n[1]['id']
                                    tables_list_name.append(n[1]['id'])
                                
                                except:
                                    parameters_copy = {}

                                if parameters_copy and wspc not in (None, ''):
                                    try:
                                        parameters_copy['id_ws'] = int(wspc)
                                    except (TypeError, ValueError):
                                        pass

                                parameters = copy.deepcopy(parameters_copy)
                                if n[1]['type'] in ('input_Model', 'output_ModelSave'):
                                    parameters['_models_owner'] = models_owner
                                if n[1]['type'] == 'trans_CheckData':
                                    parameters['_preview'] = bool(preview)
                                    parameters['_alias'] = n[1].get('alias') or n[1].get('name') or n[1]['id']
                                    parameters['_node_key'] = n[1].get('alias') or n[1]['id']

                                if params and not statusModel.name.startswith('current_canvas'):
                                    if json_user_params !={}:
                                        etl_graph.apply_user_params(parameters, json_user_params)

                                etl_cancel.check(force=True)
                                print('Task ' + n[1]['type'] +' ('+n[1]['id']+ ') starts.')
                                errormsg = 'ERROR: In '+n[1]['type'] +' ('+n[1]['id']+ ')' +' Node. '
                                node_idx += 1
                                pct = _node_start_progress(node_idx, total_nodes)
                                step_msg = 'Running: n%s %s (%s/%s)' % (
                                    node_idx, n[1]['type'], node_idx, total_nodes
                                )
                                _set_etl_celery_progress(task, pct, step_msg)
                                try:
                                    statusModel.message = step_msg
                                    statusModel.save(update_fields=['message'])
                                except Exception:
                                    pass
                                etl_cancel.set_reporter(
                                    _node_reporter(task, status_id, step_msg, node_idx, total_nodes))

                                #execute input task
                                if n[1]['type'].startswith('input'):

                                    if 'move' in parameters and not preview:
                                        if parameters['move'] != '':
                                            move.append(n[1])

                                    method_to_call = etl_security.resolve_node_function(etl_tasks, n[1]['type'])
                                    out_ports = etl_rowcount.output_port_names(n[1])
                                    counter.node_started(n[1]['id'], out_ports)
                                    result = method_to_call(parameters)
                                    n.append(result)
                                    tables_list_name.append(result)
                                    if preview:
                                        etl_preview.limit_tables(result, preview.get('limit'))
                                        if s == preview_idx:
                                            preview_tables = result
                                    counter.node_finished(n[1]['id'], out_ports, result)
                            
                                #execute trasnformers or outputs tasks    
                                else:
                                    etl_graph.collect_input_data(n[1], nodes, edges, parameters, tables_list_name)

                                    if preview and n[1]['type'].startswith('output'):
                                        # Una salida no escribe en la vista previa: se enseña lo que le llega
                                        if s == preview_idx:
                                            preview_tables = parameters.get('data') or []
                                        continue

                                    method_to_call = etl_security.resolve_node_function(etl_tasks, n[1]['type'])
                                    parameters['id'] = n[1]['id']

                                    if n[1]['type'] == 'output_Visualizer':
                                        if not parameters.get('data'):
                                            print('Task output_Visualizer ('+n[1]['id']+') skipped: no incoming data.')
                                            continue

                                        if visualizer_session is None:
                                            run_key = f"{id_ws}_{username}_{timezone.now().isoformat()}"
                                            visualizer_session = ETLVisualizerSession.objects.create(
                                                run_key=run_key,
                                                expires_at=timezone.now() + timedelta(hours=get_ttl_hours()),
                                            )

                                        layer_order = visualizer_node_order.get(n[1]['id'], 0)
                                        parameters['_session_id'] = str(visualizer_session.session_id)
                                        parameters['_layer_order'] = layer_order
                                        if not parameters.get('layer-name', '').strip():
                                            parameters['layer-name'] = f'Layer {layer_order + 1}'
                                        if not parameters.get('layer-group', '').strip():
                                            parameters['layer-group'] = 'Visualizer'

                                    if n[1]['type'] in ('output_RasterPublish', 'output_LayerPublish'):
                                        parameters['_username'] = username

                                    out_ports = etl_rowcount.output_port_names(n[1])
                                    counter.node_started(n[1]['id'], out_ports)
                                    result = method_to_call(parameters)
                                    tables_list_name.append(result)
                                
                                    if not n[1]['type'].startswith('output'):
                                        n.append(result)
                                        if preview:
                                            if not preview_incoming.get(s):
                                                etl_preview.limit_tables(result, preview.get('limit'))
                                            if s == preview_idx:
                                                preview_tables = result
                                        counter.node_finished(n[1]['id'], out_ports, result)
                                    
                                        for table_name in result:
                                            # Los ráster y modelos viajan como ruta de fichero: los limpia clean_old_temp_tables
                                            if etl_raster.is_artifact_ref(table_name):
                                                continue
                                            TempETLTable.objects.update_or_create(table_name=table_name)

                etl_cancel.check(force=True)

                if move:
                    for m in move:
                        parameters = m['entities'][0]['parameters'][0]
                        method_to_call = etl_tasks.move (m['type'], parameters)

                if params and not preview:
                    if len(params['sql-after']) > 0:
                        executeSQL(params['db'], params['sql-after'])

                if preview:
                    target_json = next(nd[1] for nd in nodes if nd[0] == preview_idx)
                    visualizer_session = etl_preview.publish(
                        target_json, etl_preview._tables(preview_tables or []),
                        'preview_%s_%s_%s' % (id_ws, username, timezone.now().isoformat()), get_ttl_hours())
                    done_msg = ('Preview ready: first %s rows of each input. Nothing has been written.'
                                % (preview.get('limit') or ETL_PREVIEW_ROWS))
                    if visualizer_session is None:
                        done_msg = 'Preview ready: the node produced no table to show.'
                    statusModel = _status_row(id_ws, username)
                    if statusModel:
                        statusModel.message = done_msg
                        statusModel.status = 'Success'
                        statusModel.visualizer_session_id = visualizer_session.session_id if visualizer_session else None
                        statusModel.save()
                    _set_etl_celery_progress(task, 100, done_msg)
                    delete_tables(tables_list_name)
                    continue

                done_msg = 'Process has been executed successfully'
                check_warnings = etl_quality.warnings()
                if check_warnings:
                    done_msg += '. Warnings: ' + ' '.join(check_warnings)
                _set_etl_celery_progress(task, 100, done_msg)

                if id_ws:
                    # Actualizar el status a Success (usar filter().first() por si hay duplicados residuales)
                    statusModel = ETLstatus.objects.filter(id_ws=id_ws).first()
                    if statusModel:
                        statusModel.message = done_msg
                        statusModel.status = 'Success'
                        statusModel.visualizer_session_id = visualizer_session.session_id if visualizer_session else None
                        statusModel.save()
                
                    try:
                        send_mail_params = SendEmails.objects.get(etl_ws_id = id_ws)
                        if send_mail_params.send_after:
                            em = send_mail_params.emails
                            sendEmail(id_ws, 'Process has been executed successfully', 'Success', em.split(' '))
                    except Exception as ex:
                        print('No se ha podido enviar el mail por: '+str(ex))
                    
                    try:
                        send_endpoint = SendEndpoint.objects.get(etl_ws_id = id_ws)
                        if send_endpoint.send_after:
                            requestEndpoint(id_ws)
                    except Exception as ex:
                        print('No se ha podido hacer el request por: '+str(ex))

                    if check_warnings:
                        # Los avisos de «Comprobar datos» van por el mismo camino que los errores
                        try:
                            send_mail_params = SendEmails.objects.get(etl_ws_id = id_ws)
                            if send_mail_params.send_fails:
                                sendEmail(id_ws, ' '.join(check_warnings), 'Warning', send_mail_params.emails.split(' '))
                        except Exception as ex:
                            print('No se ha podido enviar el mail por: '+str(ex))
                        try:
                            send_endpoint = SendEndpoint.objects.get(etl_ws_id = id_ws)
                            if send_endpoint.send_fails:
                                requestEndpoint(id_ws)
                        except Exception as ex:
                            print('No se ha podido hacer el request por: '+str(ex))
            
            
                else:
                    statusModel = ETLstatus.objects.filter(name='current_canvas.'+username).first()
                    if statusModel:
                        statusModel.message = done_msg
                        statusModel.status = 'Success'
                        statusModel.visualizer_session_id = visualizer_session.session_id if visualizer_session else None
                        statusModel.save()
            
                delete_tables(tables_list_name)
        
            except Exception as e:
                try:
                    counter.node_failed(n[1]['id'])
                except Exception:
                    pass
                if isinstance(e, etl_preview.PreviewError):
                    errormsg = 'ERROR: '
                # Al cancelar su consulta, el nodo falla con QueryCanceled: también es una parada
                if isinstance(e, etl_cancel.EtlCancelled) or etl_cancel.stop_requested(status_id):
                    _mark_cancelled(status_id)
                    delete_tables(tables_list_name)
                    break

                logger.exception('Error running workspace')
            
                if id_ws:
                    # Actualizar el status a Error (usar filter().first() por si hay duplicados residuales)
                    statusModel = ETLstatus.objects.filter(id_ws=id_ws).first()
                    if statusModel:
                        statusModel.message = errormsg + str(e)
                        statusModel.status = 'Error'
                        statusModel.save()
                
                    try:
                        send_mail_params = SendEmails.objects.get(etl_ws_id = id_ws)
                        if send_mail_params.send_fails and not preview:
                            em = send_mail_params.emails
                            sendEmail(id_ws, errormsg  + str(e), 'Error', em.split(' '))
                    except Exception as ex:
                        print('No se ha podido enviar el mail por: '+str(ex))
                    
                    
                    try:
                        send_endpoint = SendEndpoint.objects.get(etl_ws_id = id_ws)
                        if send_endpoint.send_fails and not preview:
                            requestEndpoint(id_ws)
                    except Exception as ex:
                        print('No se ha podido hacer el request por: '+str(ex))

                else:
                    statusModel = ETLstatus.objects.filter(name='current_canvas.'+username).first()
                    if statusModel:
                        statusModel.message = errormsg + str(e)
                        statusModel.status = 'Error'
                        statusModel.save()
            
                delete_tables(tables_list_name)
            
                logger.error('ERROR: In '+n[1]['type']+' Node. '+ str(e))
                print('ERROR: In '+n[1]['type']+' Node. '+ str(e))
                break
    finally:
        if run['counter'] is not None:
            run['counter'].close()
        etl_history.finish_run(run['id'], run['counter'].snapshot() if run['counter'] is not None else None)


def delete_tables(nodes):
    conn_ = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur_ = conn_.cursor()

    own_app = etl_cancel.current_app_name()
    if own_app:
        sqlBlocks = ("SELECT pid, query FROM pg_stat_activity WHERE state = 'active' "
                     "AND application_name = %s AND pid <> pg_backend_pid()")
        cur_.execute(sqlBlocks, [own_app])
    else:
        sqlBlocks = "SELECT pid, query FROM pg_stat_activity WHERE query != '<IDLE>' AND query NOT ILIKE '%pg_stat_activity%' ORDER BY query_start desc"
        cur_.execute(sqlBlocks)
    conn_.commit()

    pids = []

    for c in cur_:

        if own_app or 'ds_plugin_geoetl.' in c[1]:
            pids.append(c[0])

    for pid in pids:
        sqlTerm = "select pg_terminate_backend("+str(pid)+")"
        cur_.execute(sqlTerm)
        conn_.commit()

    tables = []
    for n in nodes:
        if isinstance(n, list):
            for t in n:
                if t not in tables and t != None:
                    tables.append(t)
        else:
            if n not in tables and n != None:
                tables.append(n)

    for tbl in tables:

        # Ráster y modelos viajan como ruta de fichero, no como tabla
        if etl_raster.is_artifact_ref(tbl):
            etl_raster.remove_artifact(tbl)
            continue

        sqlDrop = sql.SQL('DROP TABLE IF EXISTS {}.{}').format(
            sql.Identifier(GEOETL_DB["schema"]),
            sql.Identifier(tbl),
        )
        cur_.execute(sqlDrop)
        conn_.commit()
    conn_.close()
    cur_.close()

@celery_app.on_after_finalize.connect
def setup_periodic_clean(**kwargs):
    my_task_name = 'gvsigol_plugin_geoetl.periodic_clean'
    if not PeriodicTask.objects.filter(name=my_task_name).exists():

        schedule, _ = CrontabSchedule.objects.get_or_create(
            minute='00',
            hour='22',
            day_of_week='*',
            day_of_month='*',
            month_of_year='*'
        )
        PeriodicTask.objects.create(
            crontab=schedule,
            name=my_task_name,
            task='gvsigol_plugin_geoetl.tasks.periodic_clean',
        )

@celery_app.task   
def periodic_clean():
    statusModel  = ETLstatus.objects.all()

    response = {"run": 'false'}

    for sm in statusModel:
        if sm.status in ('Running', etl_cancel.STOPPING):
            response['run'] = 'true'
            break
    
    if response['run'] == 'false':
        connection_params = GEOETL_DB

        user = connection_params.get('user')
        schema = connection_params.get('schema')

        connection = psycopg2.connect(user = connection_params["user"], password = connection_params["password"], host = connection_params["host"], port = connection_params["port"], database = connection_params["database"])
        cursor = connection.cursor()

        drop_schema = sql.SQL("DROP SCHEMA {schema} CASCADE;").format(
            schema = sql.SQL(schema)
        )
        cursor.execute(drop_schema)
        connection.commit()

        create_schema = sql.SQL("CREATE SCHEMA IF NOT EXISTS {schema} AUTHORIZATION {user};").format(
            schema = sql.SQL(schema),
            user = sql.SQL(user)
        )
        cursor.execute(create_schema)
        connection.commit()
        
        connection.close()
        cursor.close()

    # Clean up expired ETL Visualizer sessions and their PostGIS tables
    _clean_expired_visualizer_sessions()


def _clean_expired_visualizer_sessions():
    """
    Drops PostGIS tables in etl_visualizer schema for expired sessions,
    then deletes the expired ETLVisualizerSession records (cascade deletes layers).
    """
    from .models import ETLVisualizerSession, ETLVisualizerLayer

    expired_sessions = ETLVisualizerSession.objects.filter(expires_at__lt=timezone.now())
    if not expired_sessions.exists():
        return

    table_names = list(
        ETLVisualizerLayer.objects.filter(session__in=expired_sessions).values_list('table_name', flat=True)
    )

    if table_names:
        try:
            connection = psycopg2.connect(
                user=GEOETL_DB["user"], password=GEOETL_DB["password"],
                host=GEOETL_DB["host"], port=GEOETL_DB["port"],
                database=GEOETL_DB["database"]
            )
            cursor = connection.cursor()
            for tbl in table_names:
                try:
                    cursor.execute(
                        sql.SQL("DROP TABLE IF EXISTS etl_visualizer.{} CASCADE").format(
                            sql.Identifier(tbl)
                        )
                    )
                    connection.commit()
                    logger.info("Dropped visualizer table: %s", tbl)
                except Exception as e:
                    logger.warning("Could not drop visualizer table %s: %s", tbl, e)
                    connection.rollback()
            cursor.close()
            connection.close()
        except Exception as e:
            logger.exception("Error connecting to DB to clean visualizer tables: %s", e)

    count, _ = expired_sessions.delete()
    logger.info("Deleted %d expired ETLVisualizerSession(s)", count)


def executeSQL(db, query_list):

    # Unir con saltos de línea para que los comentarios SQL (-- ...) no
    # absorban el resto de la query, y aplicar los escapes de caracteres.
    query = '\n'.join(query_list).replace('_##_', '"').replace('#--#', "'")

    # Ignorar queries que queden vacías tras eliminar comentarios/espacios
    if not query.strip():
        return

    db_model  = Connection.objects.get(name = db)

    params_str = db_model.connection_params
    connection_params = json.loads(params_str)

    # La contraseña puede estar almacenada como 'passwd' o 'password'
    password = connection_params.get("password") or connection_params.get("passwd", "")

    connection = psycopg2.connect(user = connection_params["user"], password = password, host = connection_params["host"], port = connection_params["port"], database = connection_params["database"])
    cursor = connection.cursor()

    # psycopg2 no admite múltiples sentencias en un solo execute().
    # Dividimos por ';' y ejecutamos cada sentencia no vacía por separado.
    statements = [s.strip() for s in query.split(';') if s.strip()]
    for stmt in statements:
        cursor.execute(stmt)
    connection.commit()
    
    connection.close()
    cursor.close()




def getLoopListFromPostgres(params):
    
    db_model  = Connection.objects.get(name = params['db'])

    params_str = db_model.connection_params
    connection_params = json.loads(params_str)

    # La contraseña puede estar almacenada como 'passwd' o 'password'
    password = connection_params.get("password") or connection_params.get("passwd", "")

    connection = psycopg2.connect(user = connection_params["user"], password = password, host = connection_params["host"], port = connection_params["port"], database = connection_params["database"])
    cursor = connection.cursor()

    sql_ = sql.SQL("SELECT {column} FROM {schema}.{table};").format(
        column = sql.Identifier(params['attr-name-user-params']),
        schema = sql.Identifier(params['schema-name-user-params']),
        table = sql.Identifier(params['table-name-user-params']),
    )

    loopList = []
    cursor.execute(sql_)
    connection.commit()

    for value in cursor:
        loopList.append(value[0])
    
    connection.close()
    cursor.close()

    return loopList


def sendEmail(id, msg, sub, listMails):
    if settings.EMAIL_BACKEND_ACTIVE:

        # Se envía desde Celery, sin petición: en el idioma por defecto de la instalación
        with translation_override(settings.LANGUAGE_CODE):
            if sub == 'Error':
                subject = gettext('ETL run error')
                body = gettext('You are receiving this email because the ETL workflow %(id)s has failed with the following error:') % {'id': id}
                body += '\n\n' + msg

            elif sub == 'Warning':
                subject = gettext('ETL run warning')
                body = gettext('You are receiving this email because the ETL workflow %(id)s has finished, but the data check has warned of the following:') % {'id': id}
                body += '\n\n' + msg

            else:
                subject = gettext('ETL run finished')
                body = gettext('You are receiving this email because the ETL workflow %(id)s has finished successfully.') % {'id': id}

        toAddress = listMails           
        fromAddress = settings.EMAIL_HOST_USER
        
        send_mail(subject, body, fromAddress, toAddress, False, settings.EMAIL_HOST_USER, settings.EMAIL_HOST_PASSWORD)
        
def requestEndpoint(_id):
    send_endpoint = SendEndpoint.objects.get(etl_ws_id = _id)
    
    if send_endpoint.parameters and send_endpoint.parameters.strip():
        request_options = json.loads(send_endpoint.parameters)
        
    else:
        request_options = {}
        
    kwargs = {}
    if request_options:
        if 'params' in request_options:
            kwargs['params'] = request_options['params']
        if 'data' in request_options:
            kwargs['data'] = request_options['data']
        if 'json' in request_options:
            kwargs['json'] = request_options['json']
        if 'files' in request_options:
            kwargs['files'] = request_options['files']
        if 'headers' in request_options:
            kwargs['headers'] = request_options['headers']
        if 'cookies' in request_options:
            kwargs['cookies'] = request_options['cookies']
        if 'auth' in request_options:
            kwargs['auth'] = request_options['auth']
        if 'timeout' in request_options:
            kwargs['timeout'] = request_options['timeout']
        if 'allow_redirects' in request_options:
            kwargs['allow_redirects'] = request_options['allow_redirects']
        if 'proxies' in request_options:
            kwargs['proxies'] = request_options['proxies']
        if 'verify' in request_options:
            kwargs['verify'] = request_options['verify']
        if 'stream' in request_options:
            kwargs['stream'] = request_options['stream']
        if 'format' in request_options:
            kwargs['format'] = request_options['format']
    
    method = SendEndpoint.clean_method(send_endpoint.method)

    if method == 'GET':
        response = requests.get(send_endpoint.url, **kwargs)
    elif method == 'POST':
        response = requests.post(send_endpoint.url, **kwargs)
    elif method == 'PUT':
        response = requests.put(send_endpoint.url, **kwargs)
    elif method == 'DELETE':
        response = requests.delete(send_endpoint.url, **kwargs)
        
    print('El estado de la petición del espacio de trabajo '+str(_id)+' request ha sido: '+ str(response.status_code))

    
@celery_app.on_after_finalize.connect
def setup_clean_old_temp_tables(**kwargs):
    ttl_hours = get_ttl_hours()
    
    my_task_name = 'gvsigol_plugin_geoetl.clean_old_temp_tables'

    if not PeriodicTask.objects.filter(name=my_task_name).exists():
        interval, _ = IntervalSchedule.objects.get_or_create(
            every=ttl_hours/2,
            period=IntervalSchedule.HOURS
        )
        PeriodicTask.objects.create(
            interval=interval,
            name=my_task_name,
            task='gvsigol_plugin_geoetl.tasks.clean_old_temp_tables',
            # Sin última ejecución, cada recarga del planificador reinicia la cuenta (ver views._initial_last_run_at)
            last_run_at=timezone.now(),
        )

@celery_app.task
def clean_old_temp_tables():
    try:
        conn_ = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
        conn_.autocommit = True
        cursor = conn_.cursor()

        ttl_hours = get_ttl_hours()
        expiration_threshold = timezone.now() - timedelta(hours=ttl_hours)

        old_tables = TempETLTable.objects.filter(created_at__lt=expiration_threshold)

        for table in old_tables:
            table_name = table.table_name
            drop_sql = f'DROP TABLE IF EXISTS ds_plugin_geoetl."{table_name}" CASCADE;'
            try:
                cursor.execute(drop_sql)
                print(f"Tabla eliminada: {table_name}")
                table.delete()
            except Exception as e:
                print(f"Error al eliminar la tabla {table_name}: {e}")

        cursor.close()
        conn_.close()

        try:
            removed = etl_raster.clean_old_artifacts(ttl_hours)
            if removed:
                print(f"Artefactos ráster/modelo eliminados: {removed}")
        except Exception as e:
            print(f"Error al limpiar artefactos: {e}")

    except Exception as e:
        print(f"Error en la tarea clean_old_temp_tables: {e}")

# ============================================================================
# ASISTENTE DEL EDITOR ETL EN UN WORKER (ETL_ASSISTANT_EXECUTION=celery)
# ============================================================================

from .assistant.execution import task_time_limits as _assistant_time_limits  # noqa: E402


def _assistant_emitter(events_queue):
    """Entrega los eventos del turno a la cola de RabbitMQ del proceso web.

    Un fallo al publicar no interrumpe el turno: se registra y el web acaba
    por tiempo con un error claro.
    """
    def log_event(event):
        logger.info('etl_assistant: evento %s', event.get('type'))

    if not events_queue:
        return log_event

    from gvsigol_plugin_geocopilot.services.event_bus import publish

    def publish_event(event):
        try:
            publish(events_queue, event)
        except Exception:
            logger.exception('etl_assistant: no se pudo publicar el evento %s en %s',
                             event.get('type'), events_queue)
    return publish_event


@celery_app.task(
    bind=True,
    name='geoetl.run_assistant',
    # Sin reintentos: repetir un turno cuesta tokens, y si el worker cae el
    # usuario recibe un error claro. Sobrescribe CELERY_TASK_ACKS_LATE.
    acks_late=False,
    # El resultado viaja como evento por RabbitMQ: no se guarda en la BD
    ignore_result=True,
    **_assistant_time_limits()
)
def run_assistant_task(self, data, events_queue=None):
    """Ejecuta un turno del asistente ETL (ver assistant/execution.execute)."""
    from .assistant.execution import execute
    execute(data, _assistant_emitter(events_queue))
