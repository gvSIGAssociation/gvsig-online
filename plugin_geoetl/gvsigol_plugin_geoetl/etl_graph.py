"""Piezas del motor ETL que comparten la ejecución normal (tasks) y la vista previa (etl_preview).

- build_graph: nodos, conexiones y orden de ejecución a partir del JSON del canvas.
- apply_user_params: sustituye los @@parametro@@ en los parámetros de un nodo.
- collect_input_data: tablas que llegan a cada puerto de entrada de un nodo (parameters['data']).
"""
from . import etl_tasks


def build_graph(jsonCanvas):
    """(nodes, edges, sortedList). nodes = [[índice, json_nodo], ...]; sortedList, índices en orden."""
    nodes = []
    edges = []

    count = 0
    for i in jsonCanvas:
        if i['type'] != 'draw2d.Connection':
            nodes.append([count, i])
            count += 1
        else:
            del i['id']
            if i not in edges:
                edges.append(i)

    g = etl_tasks.Graph(len(nodes))

    for e in edges:
        source = -1
        target = -1
        for n in nodes:
            if e['source']['node'] == n[1]['id']:
                source = n[0]
            elif e['target']['node'] == n[1]['id']:
                target = n[0]
            elif source != -1 and target != -1:
                break
        g.addEdge(source, target)

    sortedList = g.topologicalSort()

    #### ordena ejecucion de salidas postgres ####
    tupleOutputOrder = []
    for s in sortedList:
        for n in nodes:
            if s == n[0]:
                if n[1]['type'].startswith('output_Postgis'):
                    if 'order' in n[1]['entities'][0]['parameters'][0]:
                        tupleOutputOrder.append((n[1]['entities'][0]['parameters'][0]['order'], n[0]))

    tupleOutputOrder.sort()

    for ord in tupleOutputOrder:
        sortedList.remove(ord[1])
        sortedList.append(ord[1])

    return nodes, edges, sortedList


def apply_user_params(parameters, json_user_params):
    """Cambia @@clave@@ por su valor en los parámetros del nodo (in situ)."""
    if not json_user_params:
        return
    for key in json_user_params:
        for key2 in parameters:
            if isinstance(parameters[key2], list):
                for x in range(0, len(parameters[key2])):
                    if '@@' + key + '@@' in parameters[key2][x]:
                        if isinstance(parameters[key2][x], list):
                            parameters[key2][x] = [
                                item.replace('@@' + key + '@@', str(json_user_params[key]))
                                if isinstance(item, str) else item
                                for item in parameters[key2][x]
                            ]
                        else:
                            parameters[key2][x] = parameters[key2][x].replace('@@' + key + '@@', str(json_user_params[key]))
            else:
                if '@@' + key + '@@' in str(parameters[key2]):
                    parameters[key2] = parameters[key2].replace('@@' + key + '@@', str(json_user_params[key]))


def input_port_names(node_json, edges):
    """Puertos de entrada del nodo + cualquier cable a este nodo cuyo puerto no esté en la lista
    (caché draw2d stale)."""
    node_id = node_json['id']
    names = [
        ip['name'] for ip in (node_json.get('ports') or [])
        if str(ip.get('name') or '').startswith('input')
    ]
    for e in edges:
        tgt = e.get('target') or {}
        if tgt.get('node') != node_id:
            continue
        tp = str(tgt.get('port') or '')
        if tp.startswith('input') and tp not in names:
            names.append(tp)
    return names


def collect_input_data(node_json, nodes, edges, parameters, tables_list_name):
    """Pone en parameters['data'] las tablas que llegan al nodo, en el orden de sus puertos.

    Varias conexiones al mismo puerto se unen con merge_tables (y la tabla unida se anota en
    tables_list_name para borrarla al final).
    """
    node_id = node_json['id']
    for targetPort in input_port_names(node_json, edges):
        targetPortRepeated = False
        for e in edges:
            if e['target']['port'] != targetPort:
                continue
            if e['target'].get('node') and e['target']['node'] != node_id:
                continue

            sourceNode = e['source']['node']
            sourcePort = e['source']['port']

            for nd in nodes:
                if nd[1]['id'] == sourceNode:

                    outputPortCounter = -1
                    for op in nd[1]['ports']:

                        if op['name'].startswith('output'):
                            outputPortCounter += 1
                        if op['name'] == sourcePort:
                            break
                    if 'data' in parameters:
                        parameters['data'].append(nd[2][outputPortCounter])
                    else:
                        parameters['data'] = [nd[2][outputPortCounter]]

                    break

            # if more than one edge have the end in the same port
            if targetPortRepeated is True:

                result = etl_tasks.merge_tables(parameters['data'])
                parameters['data'] = result
                tables_list_name.append(result)

            targetPortRepeated = True
