# -*- coding: utf-8 -*-

from copy import deepcopy
from gvsigol import settings
from .settings import (
    URL_GEOCODER,
    GEOETL_DB,
    ETL_EXCEL_SQL_CHUNKSIZE,
    ETL_EXCEL_READ_CHUNKSIZE,
    ETL_EXCEL_MAX_ROWS,
    ETL_EXCEL_MAX_COLS,
)

import pandas as pd
import psycopg2
from psycopg2 import sql
import json
from collections import defaultdict
#from dateutil.parser import parse
import mgrs
import gdaltools
import os, shutil, tempfile

import cx_Oracle
import pymssql
from .models import segex_FechaFinGarantizada, cadastral_requests, enterapi_LastDownload
from .utils import refresh_layers_by_params
import requests
import base64
from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from sqlalchemy import create_engine, false, true
from django.utils import timezone as dj_timezone
from django.db import transaction
from django.contrib.gis.gdal import DataSource
import re
from zipfile import ZipFile
import time
import math
import numpy as np
from . import etl_schema
from . import etl_json
from . import etl_cancel
from . import etl_progress
# Nodos predictivos / ráster (el motor los resuelve con getattr(etl_tasks, tipo))
from .etl_raster import input_Raster, trans_RasterSample, trans_RandomForest, trans_RasterPredict, trans_RasterPolygonize, trans_RasterMajority, trans_RasterIndex, trans_ClassAssess, trans_RasterStack, trans_TablePredict, trans_RasterClip, trans_StratifiedSample, trans_AreaEstimate  # noqa: F401
from .etl_raster_publish import output_RasterPublish  # noqa: F401
from .etl_layer_publish import output_LayerPublish  # noqa: F401
from .etl_models import input_Model, output_ModelSave  # noqa: F401
from .etl_ai import trans_AIText  # noqa: F401
# Plataformas de sensores (FIWARE, SensorThings, Sentilo)
from .etl_sensor_nodes import input_Fiware, input_SensorThings, input_Sentilo  # noqa: F401
# Capas de servicios ArcGIS REST (FeatureServer y MapServer)
from .etl_arcgis import input_Arcgis  # noqa: F401
from .etl_ai_action import trans_AIAction  # noqa: F401
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from celery.utils.log import get_task_logger
from gvsigol_services.models import Layer, Datastore, Connection

logger = get_task_logger(__name__)

# Python class to print topological sorting of a DAG 
class Graph: 
	def __init__(self, vertices): 
        # dictionary containing adjacency List 
		self.graph = defaultdict(list) 
        # No. of vertices 
		self.V = vertices 

	# function to add an edge to graph 
	def addEdge(self, u, v): 
		self.graph[u].append(v) 

	# A recursive function used by topologicalSort 
	def topologicalSortUtil(self, v, visited, stack): 

		# Mark the current node as visited. 
		visited[v] = True

		# Recur for all the vertices adjacent to this vertex 
		for i in self.graph[v]: 
			if visited[i] == False: 
				self.topologicalSortUtil(i, visited, stack) 

		# Push current vertex to stack which stores result 
		stack.append(v) 

	# The function to do Topological Sort.
	def topologicalSort(self): 
		# Mark all the vertices as not visited 
		visited = [False]*self.V 
		stack = [] 

		# Call the recursive helper function to store Topological 
		# Sort starting from all vertices one by one 
		for i in range(self.V): 
			if visited[i] == False: 
				self.topologicalSortUtil(i, visited, stack) 

		# Print contents of the stack 
        # return list in reverse order
		return stack[::-1] 

def get_temp_dir():
    """
    Creates a unique, temporary directory under os.path.join(settings.TEMP_ROOT, 'plugin_geoetl')
    and returns the absolute path to the temporary directory.
    The created directory is NOT automatically removed.
    Falls back to system temp directory if TEMP_ROOT is not defined.
    """
    # Use TEMP_ROOT if defined, otherwise fall back to system temp
    temp_root = getattr(settings, 'TEMP_ROOT', None) or tempfile.gettempdir()
    base_temp = os.path.join(temp_root, 'plugin_geoetl')
    if not os.path.exists(base_temp):
        os.makedirs(base_temp)
    return tempfile.mkdtemp(dir=base_temp)

#functions associated to tasks. 
#All of them receive a dictionary with the parameters for the task
#and the name of a table postgres -if task is not an input task-
#The output for each function must be the name of a table postgres/postgis in an array.
#Name must be the identifier of the task 
#Array will be as longer as outputs has the task. e.g filter has two outputs True and False
#so output array will be [idTrue, idFalse]


def getXpath(child, list_):

    parentTag = ['.']

    for x in range (0, len(list_)):
        r = list_[x]

        if r[1].strip() == child:

            if r[0].split('-')[0] == 0:
                break
            else:
                parentTag.insert(1, r[0].split('-')[1])
                child = r[0].split('-')[1]
                x = 0

    return '/'.join(parentTag)

def input_Xml(dicc):

    table_name = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name))
    cur.execute(sqlDrop)
    conn.commit()
    
    if dicc['reading'] == 'single':

        listXmlFile = [dicc['xml-file'].split('//')[1]]

    else:
        listXmlFile = []
        for file in os.listdir(dicc['xml-file']):
            if file.endswith(".xml"):
                listXmlFile.append(dicc['xml-file'] +'//'+ file)
        
    for xmlFile in listXmlFile:
        
        print(xmlFile)

        root = ET.parse(xmlFile)

        schemaList = dicc['selected-schema'].split(',')

        sqlCreate = "CREATE TABLE IF NOT EXISTS {schema}.{table_name} ("

        for s in schemaList:
            sqlCreate = sqlCreate + '{} TEXT, '

        sqlCreate = sqlCreate[:-2]+')'

        _sqlCreate = sql.SQL(sqlCreate).format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            table_name = sql.Identifier(table_name),
            *[sql.Identifier(field) for field in schemaList])
        cur.execute(_sqlCreate)
        conn.commit()

        child = schemaList[0]

        xpath = getXpath(child, dicc["get_tag-list"])

        for i in root.findall(xpath):
            p = [i.find(n).text for n in schemaList]

            sqlInsert = "INSERT INTO {schema}.{table_name} ("
            for s in schemaList:
                sqlInsert = sqlInsert + '{}, '

            sqlInsert = sqlInsert[:-2]+') VALUES ('

            for s in schemaList:
                sqlInsert = sqlInsert + '%s, '

            sqlInsert = sqlInsert[:-2]+')'

            _sqlInsert = sql.SQL(sqlInsert).format(
                schema = sql.Identifier(GEOETL_DB["schema"]),
                table_name = sql.Identifier(table_name),
                *[sql.Identifier(field) for field in schemaList])
            cur.execute(_sqlInsert, p)
            conn.commit()

        if dicc['other-tags'] != '':

            colAd = dicc['other-tags'].split(',')

            sqlAlter = 'ALTER TABLE {schema}.{table_name} '
            for s in colAd:
                sqlAlter = sqlAlter + 'ADD COLUMN IF NOT EXISTS {} TEXT, '

            _sqlAlter = sql.SQL(sqlAlter[:-2]).format(
                schema = sql.Identifier(GEOETL_DB["schema"]),
                table_name = sql.Identifier(table_name),
                *[sql.Identifier(field) for field in colAd])

            cur.execute(_sqlAlter, colAd)
            conn.commit()

            for col in colAd:
                xpath = getXpath(col, dicc["get_tag-list"])

                for val in root.findall(xpath+'/'+col):

                    sqlUpdate = sql.SQL('UPDATE {schema}.{table_name} SET {attr} = %s').format(
                        schema = sql.Identifier(GEOETL_DB["schema"]),
                        table_name = sql.Identifier(table_name),
                        attr = sql.Identifier(col))

                    cur.execute(sqlUpdate, [val.text])
                    conn.commit()

    
    return[table_name]



def excel_fs_path(path):
    """Strip file:// prefix used by the ETL file manager UI."""
    if path and isinstance(path, str) and path.startswith('file://'):
        return path[7:]
    return path


def normalize_excel_read_params(dicc):
    """
    Normalize sheet-name / usecols so pandas never gets sheet_name=None
    (which means 'read all sheets') or usecols=''.
    """
    sheet_name = dicc.get("sheet-name")
    if sheet_name is None or sheet_name == "":
        sheet_name = 0

    usecols = dicc.get("usecols")
    if usecols == "" or usecols is None:
        usecols = None

    header = int(dicc.get("header", 0) or 0)
    return sheet_name, usecols, header


def resolve_excel_sheet(local_file, sheet_name):
    """Match sheet name against workbook sheets; fall back to first sheet."""
    xl_file = pd.ExcelFile(local_file)
    available_sheets = xl_file.sheet_names

    if isinstance(sheet_name, str) and sheet_name not in available_sheets:
        sheet_name_clean = sheet_name.strip()
        found = False
        for available in available_sheets:
            if available.strip() == sheet_name_clean:
                sheet_name = available
                found = True
                break
        if not found:
            sheet_name = 0

    return sheet_name, xl_file


def preflight_excel_dimensions(local_file, sheet_name):
    """
    Check worksheet dimensions with openpyxl read_only before a full pandas load.
    Raises ValueError if rows/cols exceed configured caps (pathological xlsx / OOM guard).
    Returns the last used row, or None if it cannot be known (.xls).
    """
    path = excel_fs_path(local_file)
    if not path:
        return

    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    if size > 200 * 1024 * 1024:
        raise ValueError(
            "Excel file is too large for ETL (%s bytes; max 200 MiB on disk)." % size
        )

    try:
        from openpyxl import load_workbook
    except ImportError:
        return

    if not str(path).lower().endswith(('.xlsx', '.xlsm')):
        return

    wb = load_workbook(filename=path, read_only=True, data_only=True)
    try:
        if isinstance(sheet_name, int):
            ws = wb.worksheets[sheet_name]
        else:
            ws = wb[sheet_name]

        max_row = ws.max_row or 0
        max_col = ws.max_column or 0

        if max_row > ETL_EXCEL_MAX_ROWS or max_col > ETL_EXCEL_MAX_COLS:
            raise ValueError(
                "Excel sheet dimensions too large for ETL "
                "(rows=%s, cols=%s; max rows=%s, max cols=%s). "
                "File may be corrupt or have an inflated used range."
                % (max_row, max_col, ETL_EXCEL_MAX_ROWS, ETL_EXCEL_MAX_COLS)
            )
        return max_row or None
    finally:
        wb.close()


def clean_excel_dataframe(df):
    """Normalize whitespace in string cells without whole-frame regex copy chains."""
    for col in df.select_dtypes(['object']).columns:
        series = df[col]
        mask = series.map(lambda v: isinstance(v, str))
        if not mask.any():
            continue
        cleaned = series.loc[mask]
        cleaned = cleaned.str.replace('\n', ' ').str.replace('\r', '').str.replace('\t', '')
        cleaned = cleaned.str.lstrip(' ')
        df.loc[mask, col] = cleaned
    return df


def read_excel_dataframe(file_path, dicc, nrows=None):
    """
    Safe Excel read used by input tasks and by get_schema_excel (nrows=0).
    Never passes sheet_name=None to pandas.
    Full ETL loads should use iter_excel_chunks().
    """
    import warnings

    warnings.filterwarnings('ignore', category=UserWarning, module='openpyxl')

    path = excel_fs_path(file_path)
    sheet_name, usecols, header = normalize_excel_read_params(dicc)
    sheet_name, _xl = resolve_excel_sheet(path, sheet_name)
    preflight_excel_dimensions(path, sheet_name)

    read_kwargs = {
        'sheet_name': sheet_name,
        'header': header,
        'usecols': usecols,
    }
    if nrows is not None:
        read_kwargs['nrows'] = nrows

    df = pd.read_excel(path, **read_kwargs)
    if isinstance(df, dict):
        raise ValueError(
            "Excel read returned multiple sheets; a single sheet-name is required."
        )
    return clean_excel_dataframe(df)


def excel_rows(paths, dicc):
    """Filas de datos de los Excel, para enseñar el avance. None si no se puede saber."""
    try:
        total = 0
        for file_path in paths:
            path = excel_fs_path(file_path)
            sheet_name, _usecols, header = normalize_excel_read_params(dicc)
            sheet_name, _xl = resolve_excel_sheet(path, sheet_name)
            last_row = preflight_excel_dimensions(path, sheet_name)
            if last_row is None:
                return None
            total += max(0, last_row - header - 1)
        return total
    except Exception as e:
        # Si el fichero está mal, el error claro lo da la lectura
        logger.info('No se han podido contar las filas del Excel: %s' % e)
        return None


def iter_excel_chunks(file_path, dicc, chunksize=None):
    """
    Yield cleaned DataFrames of at most `chunksize` rows (same pattern as input_Csv).
    Bounds peak RAM: never materializes the whole sheet in one DataFrame.
    """
    import warnings

    warnings.filterwarnings('ignore', category=UserWarning, module='openpyxl')

    if chunksize is None:
        chunksize = ETL_EXCEL_READ_CHUNKSIZE

    path = excel_fs_path(file_path)
    sheet_name, usecols, header = normalize_excel_read_params(dicc)
    sheet_name, _xl = resolve_excel_sheet(path, sheet_name)
    preflight_excel_dimensions(path, sheet_name)

    column_names = None
    chunk_number = 0
    rows_yielded = 0

    while True:
        if chunk_number == 0:
            df = pd.read_excel(
                path,
                sheet_name=sheet_name,
                header=header,
                usecols=usecols,
                nrows=chunksize,
            )
            if isinstance(df, dict):
                raise ValueError(
                    "Excel read returned multiple sheets; a single sheet-name is required."
                )
            column_names = list(df.columns)
        else:
            rows_to_skip = header + 1 + (chunk_number * chunksize)
            df = pd.read_excel(
                path,
                sheet_name=sheet_name,
                header=None,
                names=column_names,
                usecols=usecols,
                skiprows=rows_to_skip,
                nrows=chunksize,
            )

        n = df.shape[0]
        if n == 0:
            break

        yield clean_excel_dataframe(df)

        rows_yielded += n
        if n < chunksize:
            break
        if rows_yielded >= ETL_EXCEL_MAX_ROWS:
            raise ValueError(
                "Excel row limit exceeded while reading in chunks "
                "(max rows=%s)." % ETL_EXCEL_MAX_ROWS
            )
        chunk_number += 1


def _excel_df_to_sql(df, table_name, if_exists='replace'):
    """Write a DataFrame to the ETL temp schema using chunked to_sql."""
    conn_string = (
        'postgresql://' + GEOETL_DB['user'] + ':' + GEOETL_DB['password']
        + '@' + GEOETL_DB['host'] + ':' + GEOETL_DB['port'] + '/' + GEOETL_DB['database']
    )
    db = create_engine(conn_string)
    conn = db.connect()
    try:
        df.to_sql(
            table_name,
            con=conn,
            schema=GEOETL_DB['schema'],
            if_exists=if_exists,
            index=False,
            chunksize=ETL_EXCEL_SQL_CHUNKSIZE,
        )
    finally:
        conn.close()
        db.dispose()


def input_Excel(dicc):

    table_name = dicc['id']
    rows_read = 0

    if dicc['reading'] == 'single':
        written = False
        rows_total = excel_rows([dicc["excel-file"]], dicc)
        for df in iter_excel_chunks(dicc["excel-file"], dicc):
            _excel_df_to_sql(
                df,
                table_name,
                if_exists='replace' if not written else 'append',
            )
            written = True
            rows_read += len(df)
            etl_cancel.report(rows_read, rows_total)
        if not written:
            df = read_excel_dataframe(dicc["excel-file"], dicc, nrows=0)
            _excel_df_to_sql(df, table_name, if_exists='replace')

    else:
        folder = excel_fs_path(dicc["excel-file"])
        if not os.listdir(folder):
            raise Exception("No Excel files in folder " + dicc["excel-file"])

        written = False
        rows_total = excel_rows([os.path.join(folder, f) for f in os.listdir(folder)
                                 if f.endswith((".xls", ".xlsx"))], dicc)
        for file in os.listdir(folder):
            if file.endswith(".xls") or file.endswith(".xlsx"):
                for df in iter_excel_chunks(os.path.join(folder, file), dicc):
                    df['_filename'] = file
                    _excel_df_to_sql(
                        df,
                        table_name,
                        if_exists='replace' if not written else 'append',
                    )
                    written = True
                    rows_read += len(df)
                    etl_cancel.report(rows_read, rows_total)

        if not written:
            raise Exception("No Excel files in folder " + dicc["excel-file"])

    return [table_name]

def input_Sharepoint(dicc):
    """
    Input que descarga archivos desde SharePoint y los procesa según el formato.
    Soporta múltiples archivos que se combinan en una sola tabla.
    Soporta Excel (xls, xlsx), y preparado para futuros formatos (CSV, JSON).
    """
    import warnings
    from . import etl_schema
    
    warnings.filterwarnings('ignore', category=UserWarning, module='openpyxl')
    
    # Obtener parámetros de conexión SharePoint
    db = Connection.objects.get(name=dicc['api'])
    params = json.loads(db.connection_params)
    
    # Crear directorio temporal
    temp_dir = get_temp_dir()
    
    # Obtener formato (por defecto Excel para retrocompatibilidad)
    file_format = dicc.get('format', 'excel')
    
    # Obtener lista de archivos (soporta el antiguo file-path para retrocompatibilidad)
    file_paths = dicc.get('file-paths', [])
    if not file_paths:
        # Retrocompatibilidad: si viene file-path (singular), usarlo
        single_path = dicc.get('file-path')
        if single_path:
            file_paths = [single_path]
    
    if not file_paths:
        raise ValueError("No files specified for SharePoint input")
    
    try:
        all_dataframes = []
        source_files = []  # Para guardar el nombre del archivo de cada fila
        
        for file_path in file_paths:
            # Descargar archivo de SharePoint
            download_params = {
                'api': dicc['api'],
                'drive-id': dicc['drive-id'],
                'file-path': file_path
            }
            local_file = etl_schema.download_sharepoint_file(download_params, temp_dir)
            
            # Procesar según el formato
            if file_format == 'excel':
                df = _process_sharepoint_excel(dicc, local_file)
            # Future: CSV format
            # elif file_format == 'csv':
            #     df = _process_sharepoint_csv(dicc, local_file)
            # Future: JSON format
            # elif file_format == 'json':
            #     df = _process_sharepoint_json(dicc, local_file)
            else:
                # Default a Excel si el formato no es reconocido
                df = _process_sharepoint_excel(dicc, local_file)
            
            # Guardar el nombre del archivo para cada fila (se añadirá al final)
            file_name = file_path.split('/')[-1]
            source_files.extend([file_name] * len(df))
            
            all_dataframes.append(df)
        
        # Combinar todos los DataFrames
        # Las columnas que no existan en algunos archivos quedarán como NaN
        if len(all_dataframes) == 1:
            combined_df = all_dataframes[0]
        else:
            combined_df = pd.concat(all_dataframes, ignore_index=True, sort=False)
        
        # Añadir _source_file como ÚLTIMA columna (después de combinar)
        combined_df['_source_file'] = source_files
        
        # Guardar en base de datos temporal
        table_name = dicc['id']
        
        conn_string = 'postgresql://'+GEOETL_DB['user']+':'+GEOETL_DB['password']+'@'+GEOETL_DB['host']+':'+GEOETL_DB['port']+'/'+GEOETL_DB['database']
        
        db_engine = create_engine(conn_string)
        conn = db_engine.connect()
        
        combined_df.to_sql(table_name, con=conn, schema=GEOETL_DB['schema'], if_exists='replace', index=False)
        
        conn.close()
        db_engine.dispose()
        
        return [table_name]
        
    finally:
        # Limpiar directorio temporal
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir)


def _process_sharepoint_excel(dicc, local_file):
    """Procesa un archivo Excel descargado de SharePoint."""
    return read_excel_dataframe(local_file, dicc)


# Future: CSV processor
# def _process_sharepoint_csv(dicc, local_file):
#     """Procesa un archivo CSV descargado de SharePoint."""
#     delimiter = dicc.get("delimiter", ",")
#     encoding = dicc.get("encoding", "utf-8")
#     header = int(dicc.get("header", 0))
#     
#     df = pd.read_csv(local_file, delimiter=delimiter, encoding=encoding, header=header)
#     return df


# Future: JSON processor
# def _process_sharepoint_json(dicc, local_file):
#     """Procesa un archivo JSON descargado de SharePoint."""
#     json_path = dicc.get("json-path", None)
#     
#     df = pd.read_json(local_file)
#     return df

def input_Shp(dicc):

    table_name = dicc['id'].replace('-','_')

    shp = dicc['shp-file'][7:]
  
    dataSource = DataSource(shp)
            
    layer = dataSource[0]

    epsg = str(dicc['epsg'])
    
    if epsg == '':
        try:
            epsg = layer.srs['AUTHORITY', 1]
        except:
            pass
    
    srs = "EPSG:"+str(epsg)
    schema = GEOETL_DB['schema']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name))
    cur.execute(sqlDrop)
    conn.commit()

    encoding = dicc['encode']
    
    _ogr = gdaltools.ogr2ogr()
    _ogr.set_encoding(encoding)
    _ogr.set_input(shp, srs=srs)
    _conn = gdaltools.PgConnectionString(host=GEOETL_DB["host"], port=GEOETL_DB["port"], dbname=GEOETL_DB["database"], schema=schema, user=GEOETL_DB["user"], password=GEOETL_DB["password"])
    _ogr.set_output(_conn, table_name=table_name)
    _ogr.set_output_mode(layer_mode=_ogr.MODE_DS_CREATE_OR_UPDATE, data_source_mode=_ogr.MODE_DS_UPDATE)

    _ogr.layer_creation_options = {
        "LAUNDER": "YES",
        "precision": "NO"
    }
    _ogr.config_options = {
        "OGR_TRUNCATE": "NO"
    }
    _ogr.set_dim("2")
    _ogr.geom_type = "PROMOTE_TO_MULTI"
    _ogr.execute()
    
    return [table_name]


def input_Gpkg(dicc):

    table_name = dicc['id'].replace('-', '_')

    gpkg = dicc['gpkg-file'][7:]
    layer_name = (dicc.get('gpkg-layer') or '').strip()

    dataSource = DataSource(gpkg)
    layer = dataSource[0]
    if layer_name:
        for lyr in dataSource:
            if lyr.name == layer_name:
                layer = lyr
                break
    else:
        layer_name = layer.name

    epsg = str(dicc.get('epsg') or '')
    if epsg == '':
        try:
            epsg = layer.srs['AUTHORITY', 1]
        except Exception:
            pass

    srs = "EPSG:" + str(epsg)
    schema = GEOETL_DB['schema']

    conn = psycopg2.connect(
        user=GEOETL_DB["user"], password=GEOETL_DB["password"],
        host=GEOETL_DB["host"], port=GEOETL_DB["port"], database=GEOETL_DB["database"]
    )
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name))
    cur.execute(sqlDrop)
    conn.commit()

    encoding = dicc.get('encode') or 'UTF-8'

    # Many GPKGs declare Geometry: Unknown; PROMOTE_TO_MULTI alone leaves
    # PostGIS geometry(Geometry,srid). Prefer a concrete Multi* when detectable.
    from gvsigol_services.shp2postgis import detect_gpkg_output_geom_type
    nlt = detect_gpkg_output_geom_type(gpkg, layer_name)

    _ogr = gdaltools.ogr2ogr()
    _ogr.set_encoding(encoding)
    _ogr.set_input(gpkg, srs=srs, table_name=layer_name)
    _conn = gdaltools.PgConnectionString(
        host=GEOETL_DB["host"], port=GEOETL_DB["port"], dbname=GEOETL_DB["database"],
        schema=schema, user=GEOETL_DB["user"], password=GEOETL_DB["password"]
    )
    _ogr.set_output(_conn, table_name=table_name)
    _ogr.set_output_mode(layer_mode=_ogr.MODE_DS_CREATE_OR_UPDATE, data_source_mode=_ogr.MODE_DS_UPDATE)

    # GPKG geometry columns are often named "geom"; ETL nodes and LayerPublish
    # expect wkb_geometry (same convention as SHP/KML inputs).
    _ogr.layer_creation_options = {
        "LAUNDER": "YES",
        "precision": "NO",
        "GEOMETRY_NAME": "wkb_geometry",
    }
    _ogr.config_options = {
        "OGR_TRUNCATE": "NO"
    }
    _ogr.set_dim("2")
    _ogr.geom_type = nlt
    _ogr.execute()

    # Belt-and-suspenders: rename any leftover geometry column to wkb_geometry
    # (GDAL may keep the source name if GEOMETRY_NAME is ignored).
    sqlDatetype = (
        'SELECT column_name, data_type FROM information_schema.columns '
        'WHERE table_schema = %s AND table_name = %s'
    )
    cur.execute(sqlDatetype, [GEOETL_DB["schema"], table_name])
    for row in cur.fetchall():
        if row[1] in ('USER-DEFINED', 'geometry') and row[0] != 'wkb_geometry':
            cur.execute(sql.SQL(
                'ALTER TABLE {sch}.{tbl} RENAME COLUMN {attr} TO wkb_geometry'
            ).format(
                sch=sql.Identifier(GEOETL_DB["schema"]),
                tbl=sql.Identifier(table_name),
                attr=sql.Identifier(row[0]),
            ))
            conn.commit()
            break

    # Narrow geometry(Geometry,srid) → concrete Multi* when ogr2ogr left it generic.
    srid, type_geom = get_type_n_srid(table_name)
    if type_geom and str(type_geom).upper() in ('GEOMETRY', 'GEOM', ''):
        from gvsigol_services.backend_postgis import force_multi_geometry_subtype
        cur.execute(sql.SQL(
            'SELECT DISTINCT upper(GeometryType({g})) FROM {s}.{t} WHERE {g} IS NOT NULL'
        ).format(
            g=sql.Identifier('wkb_geometry'),
            s=sql.Identifier(GEOETL_DB["schema"]),
            t=sql.Identifier(table_name),
        ))
        kinds = [r[0] for r in cur.fetchall() if r and r[0]]
        concrete = None
        mapped = {force_multi_geometry_subtype(k) for k in kinds}
        mapped.discard(None)
        if len(mapped) == 1:
            concrete = next(iter(mapped))
        elif mapped:
            for preferred in ('MULTIPOLYGON', 'MULTILINESTRING', 'MULTIPOINT'):
                if preferred in mapped:
                    concrete = preferred
                    break
        if concrete and srid:
            cur.execute(sql.SQL(
                'ALTER TABLE {s}.{t} ALTER COLUMN {g} TYPE geometry(%s, %s) USING ST_Multi({g})'
                % (concrete, int(srid))
            ).format(
                s=sql.Identifier(GEOETL_DB["schema"]),
                t=sql.Identifier(table_name),
                g=sql.Identifier('wkb_geometry'),
            ))
            conn.commit()
    elif type_geom and srid:
        from gvsigol_services.backend_postgis import force_multi_geometry_subtype
        concrete = force_multi_geometry_subtype(type_geom) or type_geom
        if concrete and str(concrete).upper() != str(type_geom).upper():
            cur.execute(sql.SQL(
                'ALTER TABLE {s}.{t} ALTER COLUMN {g} TYPE geometry(%s, %s) USING ST_Multi({g})'
                % (concrete, int(srid))
            ).format(
                s=sql.Identifier(GEOETL_DB["schema"]),
                t=sql.Identifier(table_name),
                g=sql.Identifier('wkb_geometry'),
            ))
            conn.commit()

    conn.close()
    cur.close()

    return [table_name]
    

def trans_RemoveAttr(dicc):

    attrList = dicc['attr']
    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('create table {schema}.{tbl_target} as (select * from {schema}.{tbl_source})').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        tbl_source = sql.Identifier(table_name_source)
    )
    cur.execute(sqlDup)
    conn.commit()

    sqlRemov = 'ALTER TABLE {}.{}'

    for attr in attrList:
        sqlRemov += ' DROP COLUMN {},'

    cur.execute(sql.SQL(sqlRemov[:-1]).format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target),
        *[sql.Identifier(field) for field in attrList]
        ))

    conn.commit()
    conn.close()
    cur.close()

    return [table_name_target]
    

def trans_KeepAttr(dicc):

    attrList = dicc['attr']
    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDatetype = 'SELECT column_name from information_schema.columns '
    sqlDatetype += 'where table_schema = %s and table_name = %s '
    cur.execute(sql.SQL(sqlDatetype).format(
    ),[GEOETL_DB["schema"], table_name_source])
    conn.commit()
    
    for row in cur:
        if row[0] == 'wkb_geometry':
            attrList.append('wkb_geometry')
            break

    sqlDup = 'create table {schema}.{tbl_target} as (select '

    for attr in attrList:
        sqlDup += ' {} ,'

    sqlDup = sqlDup[:-1]+' from {schema}.{tbl_source})'

    cur.execute(sql.SQL(sqlDup).format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        tbl_source = sql.Identifier(table_name_source),
        *[sql.Identifier(field) for field in attrList]
    ))

    conn.commit()
    conn.close()
    cur.close()

    return [table_name_target]

def trans_RenameAttr(dicc):

    oldAttr = dicc['old-attr']
    newAttr = dicc['new-attr'].split(" ")
    
    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('create table {schema}.{tbl_target} as (select * from {schema}.{tbl_source})').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        tbl_source = sql.Identifier(table_name_source)
    )
    cur.execute(sqlDup)
    conn.commit()

    sqlRename_ = 'ALTER TABLE {}.{}'

    for x in range (0, len(oldAttr)):
        sqlRename = sqlRename_ + ' RENAME COLUMN {} TO {};'
        cur.execute(sql.SQL(sqlRename).format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target),
        sql.Identifier(oldAttr[x]),
        sql.Identifier(newAttr[x])
        ))

        conn.commit()
    
    conn.close()
    cur.close()

    return [table_name_target]

def trans_Join(dicc):

    attr1 = dicc['attr-1'].split(" ")
    attr2 = dicc['attr-2'].split(" ")

    onAttr =[]

    on =''
    for pos in range (0, len(attr1)):
        onAttr.append(attr1[pos])
        onAttr.append(attr2[pos])
        on += 'A0.{}::TEXT = A1.{}::TEXT AND '

    on = on[:-5]

    table_name_source_0 = dicc['data'][0]
    table_name_source_1 = dicc['data'][1]

    table_name_target_join = dicc['id']+'_0'
    table_name_target_0_not_used = dicc['id']+'_1'
    table_name_target_1_not_used = dicc['id']+'_2'

    output = [table_name_target_join, table_name_target_0_not_used, table_name_target_1_not_used]

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    schemas =[]

    for table_name in dicc['data']:
        sqlDatetype = 'SELECT column_name from information_schema.columns '
        sqlDatetype += 'where table_schema = %s and table_name = %s '
        cur.execute(sql.SQL(sqlDatetype).format(
        ),[GEOETL_DB["schema"], table_name])
        conn.commit()

        sc =[]
        for row in cur:
            sc.append(row[0])
        schemas.append(sc)

    schemaList =[]
    schema = ''

    for name in schemas[0]:
        schemaList.append(name)
        if schema == '':
            schema = 'A0.{}'
        else:
            schema = schema + ', A0.{}'

    for name in schemas[1]:
        if name not in schemaList:
            schemaList.append(name)
            schema = schema + ', A1.{}'

    for out in output:

        sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
            sql.Identifier(GEOETL_DB["schema"]),
            sql.Identifier(out))
        
        cur.execute(sqlDrop)
        conn.commit()

    sqlJoin_ = 'create table {sch}.{tbl_join} as (select '+schema +' from {sch}.{tbl_source_0} AS A0 INNER JOIN {sch}.{tbl_source_1} AS A1 ON '+ on + ');'

    sqlJoin = sql.SQL(sqlJoin_).format(
            sch = sql.Identifier(GEOETL_DB["schema"]),
            tbl_join = sql.Identifier(table_name_target_join),
            *[sql.Identifier(field) for field in schemaList],
            tbl_source_0 = sql.Identifier(table_name_source_0),
            tbl_source_1 = sql.Identifier(table_name_source_1),
            *[sql.Identifier(field) for field in onAttr],
        )

    cur.execute(sqlJoin)
    conn.commit()

    sqlNotJoin1_ = 'create table {sch}.{tbl_not_0} as (select A0.* from {sch}.{tbl_source_0} AS A0 LEFT OUTER JOIN {sch}.{tbl_source_1} AS A1 ON '+on + ' WHERE A1.{attr} IS NULL)'

    sqlNotJoin1 = sql.SQL(sqlNotJoin1_).format(
            sch = sql.Identifier(GEOETL_DB["schema"]),
            tbl_not_0 = sql.Identifier(table_name_target_0_not_used),
            tbl_source_0 = sql.Identifier(table_name_source_0),
            tbl_source_1 = sql.Identifier(table_name_source_1),
            *[sql.Identifier(field) for field in onAttr],
            attr = sql.Identifier(schemas[1][0])
        )
    
    cur.execute(sqlNotJoin1)
    conn.commit()

    sqlNotJoin2_ = 'create table {sch}.{tbl_not_1} as (select A1.* from {sch}.{tbl_source_0} AS A0 RIGHT OUTER JOIN {sch}.{tbl_source_1} AS A1 ON '+on + ' WHERE A0.{attr} IS NULL)'

    sqlNotJoin2 = sql.SQL(sqlNotJoin2_).format(
            sch = sql.Identifier(GEOETL_DB["schema"]),
            tbl_not_1 = sql.Identifier(table_name_target_1_not_used),
            tbl_source_0 = sql.Identifier(table_name_source_0),
            tbl_source_1 = sql.Identifier(table_name_source_1),
            *[sql.Identifier(field) for field in onAttr],
            attr = sql.Identifier(schemas[0][0])
        )

    cur.execute(sqlNotJoin2)
    conn.commit()

    return output

def trans_ModifyValue(dicc):
    
    attr = dicc['attr']
    
    value = dicc['value']

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('create table {schema}.{tbl_target} as (select * from {schema}.{tbl_source})').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        tbl_source = sql.Identifier(table_name_source)
    )
    cur.execute(sqlDup)
    conn.commit()

    sqlUpdate = sql.SQL('UPDATE {}.{} SET {} = %s').format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target),
        sql.Identifier(attr)
    )

    cur.execute(sqlUpdate,[value])
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]

def trans_CreateAttr(dicc):

    attr = dicc['attr']
    value = dicc['value']
    data_type = dicc['data-type']

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('create table {schema}.{tbl_target} as (select * from {schema}.{tbl_source})').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        tbl_source = sql.Identifier(table_name_source)
    )

    cur.execute(sqlDup)
    conn.commit()

    if value != '':
        sqlSET = ' DEFAULT %s'
    else:
        sqlSET = ''

    sqlAdd = sql.SQL('ALTER TABLE {}.{} ADD COLUMN {} {}').format(
            sql.Identifier(GEOETL_DB["schema"]),
            sql.Identifier(table_name_target),
            sql.Identifier(attr),
            sql.SQL(data_type+sqlSET)
        )

    if value != '':
        cur.execute(sqlAdd,[value])
    else:
        cur.execute(sqlAdd)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]

def trans_Filter(dicc):

    attr = dicc['attr']
    
    value = dicc['value']
    
    operator = dicc['option']

    expression = dicc['filter-expression']

    table_name_source = dicc['data'][0]
    table_name_target_passed = dicc['id']+'_0'
    table_name_target_failed = dicc['id']+'_1'

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target_passed))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target_failed))
    cur.execute(sqlDrop)
    conn.commit()

    if expression == "":

        sqlDatetype = 'SELECT  data_type from information_schema.columns '
        sqlDatetype += "where table_schema = %s and table_name = %s and column_name = %s "
        
        cur.execute(sql.SQL(sqlDatetype).format(),[GEOETL_DB["schema"],table_name_source, attr])
        conn.commit()

        data_type = ''
        toVar = ''

        for row in cur:
            data_type = row[0]

        if operator == 'starts-with':
            operator = 'LIKE'
            value = value + '%'
        elif operator == 'ends-with':
            operator = 'LIKE'
            value = '%' + value
        elif operator == 'contains':
            operator = 'LIKE'
            value = '%' + value + '%'

        if 'char' in data_type or data_type == 'text':
            pass
        elif operator == 'LIKE':
            toVar = "::varchar"

        sqlFilPassed = 'create table {schema}.{tbl_passed} as (select * from {schema}.{tbl_source} WHERE {attr}{tovar} {oper} %s)'
        
        sqlFilPassed_ = sql.SQL(sqlFilPassed).format(
                    schema = sql.Identifier(GEOETL_DB["schema"]),
                    tbl_passed = sql.Identifier(table_name_target_passed),
                    tbl_source = sql.Identifier(table_name_source),
                    attr = sql.Identifier(attr),
                    tovar = sql.SQL(toVar),
                    oper = sql.SQL(operator))
        
        cur.execute(sqlFilPassed_,[value])
        conn.commit()

        sqlFilFailed = 'create table {schema}.{tbl_failed} as (select * from {schema}.{tbl_source} WHERE NOT {attr}{tovar} {oper} %s)'

        sqlFilFailed_ = sql.SQL(sqlFilFailed).format(
                    schema = sql.Identifier(GEOETL_DB["schema"]),
                    tbl_failed = sql.Identifier(table_name_target_failed),
                    tbl_source = sql.Identifier(table_name_source),
                    attr = sql.Identifier(attr),
                    tovar = sql.SQL(toVar),
                    oper = sql.SQL(operator))

        cur.execute(sqlFilFailed_,[value])
        conn.commit()

        conn.close()
        cur.close()

    else:

        sqlFilPassed = 'create table {schema}.{tbl_passed} as (select * from {schema}.{tbl_source} WHERE ( {expres} ))'
        
        sqlFilPassed_ = sql.SQL(sqlFilPassed).format(
                    schema = sql.Identifier(GEOETL_DB["schema"]),
                    tbl_passed = sql.Identifier(table_name_target_passed),
                    tbl_source = sql.Identifier(table_name_source),
                    expres = sql.SQL(expression))

        
        cur.execute(sqlFilPassed_)
        conn.commit()

        sqlFilFailed = 'create table {schema}.{tbl_failed} as (select * from {schema}.{tbl_source} WHERE NOT ( {expres} ))'

        sqlFilFailed_ = sql.SQL(sqlFilFailed).format(
                    schema = sql.Identifier(GEOETL_DB["schema"]),
                    tbl_failed = sql.Identifier(table_name_target_failed),
                    tbl_source = sql.Identifier(table_name_source),
                    expres = sql.SQL(expression))

        cur.execute(sqlFilFailed_)
        conn.commit()

        conn.close()
        cur.close()


    return [table_name_target_passed, table_name_target_failed]


def isInSamedb(params):

    if (GEOETL_DB['host'] == params['host'] and 
        str(GEOETL_DB["port"]) == str(params['port']) and 
        GEOETL_DB["database"] == params['database'] and
        GEOETL_DB["user"] == params['user'] and
        GEOETL_DB["password"] == params['passwd']):
        
        return True
    else:
        return False


def add_gvsigol_fields(cursor, schema, table_name):
    """
    Añade los campos estándar de gvSIG Online a una tabla:
    - feat_date_gvol: timestamp with time zone para fecha de creación/modificación
    - feat_version_gvol: integer para control de versiones
    """
    try:
        # Agregar campo de fecha
        sql_add_date = sql.SQL('ALTER TABLE {sch}.{tbl} ADD COLUMN IF NOT EXISTS feat_date_gvol TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP').format(
            sch=sql.Identifier(schema),
            tbl=sql.Identifier(table_name)
        )
        cursor.execute(sql_add_date)
        
        # Agregar campo de versión
        sql_add_version = sql.SQL('ALTER TABLE {sch}.{tbl} ADD COLUMN IF NOT EXISTS feat_version_gvol INTEGER DEFAULT 1').format(
            sch=sql.Identifier(schema),
            tbl=sql.Identifier(table_name)
        )
        cursor.execute(sql_add_version)
        
        print(f"Se han añadido los campos gvSIG Online a la tabla {schema}.{table_name}")
        
    except Exception as e:
        print(f"Error al agregar campos gvSIG Online: {str(e)}")


def _ensure_ogc_fid_serial(cur, con, esq, tab):
    """
    Ensures ogc_fid is a proper SERIAL (sequence-backed) primary key column.

    When a table is created via CREATE TABLE ... AS SELECT *, any existing
    ogc_fid column is copied as a plain integer with no DEFAULT/sequence.
    This function detects that situation and repairs it by creating the
    sequence and wiring it up.  If ogc_fid does not exist yet, it is added
    as a standard SERIAL.  If the column exists but is not an integer type
    (e.g. text, uuid) the sequence cannot be created and the call is a no-op.
    """
    INTEGER_TYPES = ('integer', 'bigint', 'smallint', 'int2', 'int4', 'int8')

    cur.execute(
        "SELECT data_type FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s AND column_name = 'ogc_fid'",
        [esq, tab]
    )
    row = cur.fetchone()

    if row is None:
        # Column does not exist – add it as SERIAL
        cur.execute(
            sql.SQL('ALTER TABLE {s}.{t} ADD COLUMN ogc_fid SERIAL').format(
                s=sql.Identifier(esq), t=sql.Identifier(tab)
            )
        )
        con.commit()
    elif row[0].lower() in INTEGER_TYPES:
        # Column exists as integer but has no sequence – create and attach one
        seq_name = '{}_ogc_fid_seq'.format(tab)
        cur.execute(
            sql.SQL('CREATE SEQUENCE IF NOT EXISTS {s}.{seq}').format(
                s=sql.Identifier(esq),
                seq=sql.Identifier(seq_name)
            )
        )
        cur.execute(
            sql.SQL(
                'ALTER TABLE {s}.{t} ALTER COLUMN ogc_fid '
                'SET DEFAULT nextval({seq_full})'
            ).format(
                s=sql.Identifier(esq),
                t=sql.Identifier(tab),
                seq_full=sql.Literal('{}.{}'.format(esq, seq_name))
            )
        )
        cur.execute(
            sql.SQL('ALTER SEQUENCE {s}.{seq} OWNED BY {s}.{t}.ogc_fid').format(
                s=sql.Identifier(esq),
                seq=sql.Identifier(seq_name),
                t=sql.Identifier(tab)
            )
        )
        # Advance the sequence past the highest existing value to avoid PK conflicts
        cur.execute(
            sql.SQL(
                "SELECT setval({seq_full}, COALESCE((SELECT MAX(ogc_fid) FROM {s}.{t}), 0) + 1, false)"
            ).format(
                seq_full=sql.Literal('{}.{}'.format(esq, seq_name)),
                s=sql.Identifier(esq),
                t=sql.Identifier(tab)
            )
        )
        con.commit()
    else:
        print("ogc_fid exists but is of type '{}' – skipping sequence creation.".format(row[0]))


def _param_true(value):
    return value is True or str(value).lower() == 'true'


def _column_has_default(cur, schema, table, column):
    """¿La columna de la tabla tiene valor por defecto (p. ej. la secuencia de ogc_fid)?"""
    cur.execute('SELECT column_default FROM information_schema.columns '
                'WHERE table_schema = %s AND table_name = %s AND column_name = %s', [schema, table, column])
    row = cur.fetchone()
    return bool(row and row[0])


def _apply_retention(dicc, params):
    """
    Opción «Conservar solo los últimos N días» de APPEND: tras añadir, borra del destino las filas cuyo
    campo de fecha es anterior a N días. Sin días indicados no hace nada (APPEND de siempre).
    Devuelve las filas borradas o None.
    """
    days = str(dicc.get('retention-days') or '').strip()
    if not days:
        return None
    try:
        days = int(days)
    except ValueError:
        days = 0
    if days < 1:
        raise Exception('Conservar: el número de días debe ser un entero mayor que 0.')
    field = (dicc.get('retention-field') or '').strip()
    if not field:
        raise Exception('Conservar: indica el campo de fecha por el que se borran las filas antiguas.')
    esq, tab = dicc['schema-name-option'], dicc['tablename']
    con = psycopg2.connect(user=params["user"], password=params["passwd"], host=params["host"],
                           port=params["port"], database=params["database"])
    try:
        cur = con.cursor()
        cur.execute('SELECT data_type FROM information_schema.columns '
                    'WHERE table_schema = %s AND table_name = %s AND column_name = %s', [esq, tab, field])
        row = cur.fetchone()
        if not row:
            raise Exception('Conservar: el campo "%s" no existe en %s.%s.' % (field, esq, tab))
        if row[0] not in ('date', 'timestamp without time zone', 'timestamp with time zone'):
            raise Exception('Conservar: el campo "%s" no es de fecha (es %s).' % (field, row[0]))
        cur.execute(sql.SQL('DELETE FROM {sch}.{tbl} WHERE {field} < now() - make_interval(days => %s)').format(
            sch=sql.Identifier(esq), tbl=sql.Identifier(tab), field=sql.Identifier(field)), [days])
        deleted = cur.rowcount
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    print('Conservar %d días en %s.%s (campo %s): %d filas antiguas borradas.' % (days, esq, tab, field, deleted))
    return deleted


def _upsert_postgis(dicc, table_name_source, params):
    """
    Operación UPSERT («Actualizar o insertar») de output_Postgis.

    Para cada fila de la tabla temporal: si en la tabla de destino ya hay una fila con el mismo valor
    en la columna de cruce (match), la actualiza; si no, la inserta. Toda la lectura va en una sola
    transacción: si algo falla, el destino queda como estaba.

    - La tabla de destino debe existir (créala antes, por ejemplo con CREATE).
    - No copia ogc_fid: la tabla de destino numera sus filas (salvo que ogc_fid sea la columna de cruce).
    - Solo escribe las columnas que existen en el destino; las demás se ignoran y se avisa en el log.
    - Las filas sin valor en la columna de cruce se omiten (se insertarían de nuevo en cada ejecución).
    No cambia ninguna otra operación.
    """
    esq = dicc['schema-name-option']
    tab = dicc['tablename']
    match = (dicc.get('match') or '').strip()
    if not match:
        raise Exception('UPSERT: indica la columna de cruce (match).')

    con_source = psycopg2.connect(user=GEOETL_DB["user"], password=GEOETL_DB["password"], host=GEOETL_DB["host"],
                                  port=GEOETL_DB["port"], database=GEOETL_DB["database"])
    con_target = psycopg2.connect(user=params["user"], password=params["passwd"], host=params["host"],
                                  port=params["port"], database=params["database"])
    try:
        cur_s = con_source.cursor()
        cur_t = con_target.cursor()

        cur_s.execute('SELECT column_name FROM information_schema.columns '
                      'WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position',
                      [GEOETL_DB["schema"], table_name_source])
        source_cols = [r[0] for r in cur_s.fetchall()]

        cur_t.execute('SELECT column_name, data_type FROM information_schema.columns '
                      'WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position', [esq, tab])
        target = cur_t.fetchall()
        if not target:
            raise Exception('UPSERT: no existe la tabla de destino %s.%s. Créala antes (por ejemplo, con CREATE).'
                            % (esq, tab))
        target_cols = [r[0] for r in target]
        target_geom = next((r[0] for r in target if r[1] in ('USER-DEFINED', 'geometry')), None)

        if match not in source_cols:
            raise Exception('UPSERT: la columna de cruce "%s" no está en los datos de entrada.' % match)
        if match not in target_cols:
            raise Exception('UPSERT: la columna de cruce "%s" no está en la tabla %s.%s.' % (match, esq, tab))

        # (columna en la tabla temporal, columna en el destino)
        pairs, ignored = [], []
        for col in source_cols:
            if col == 'ogc_fid' and match != 'ogc_fid':
                continue
            if col == 'wkb_geometry':
                if target_geom:
                    pairs.append((col, target_geom))
                else:
                    ignored.append(col)
            elif col in target_cols:
                pairs.append((col, col))
            else:
                ignored.append(col)
        set_pairs = [p for p in pairs if p[0] != match]

        update_sql = None
        if set_pairs:
            update_sql = sql.SQL('UPDATE {sch}.{tbl} SET {sets} WHERE {match} = %s').format(
                sch=sql.Identifier(esq), tbl=sql.Identifier(tab),
                sets=sql.SQL(', ').join(sql.SQL('{} = %s').format(sql.Identifier(t)) for _, t in set_pairs),
                match=sql.Identifier(match))
        exists_sql = sql.SQL('SELECT 1 FROM {sch}.{tbl} WHERE {match} = %s LIMIT 1').format(
            sch=sql.Identifier(esq), tbl=sql.Identifier(tab), match=sql.Identifier(match))
        insert_sql = sql.SQL('INSERT INTO {sch}.{tbl} ({cols}) VALUES ({vals})').format(
            sch=sql.Identifier(esq), tbl=sql.Identifier(tab),
            cols=sql.SQL(', ').join(sql.Identifier(t) for _, t in pairs),
            vals=sql.SQL(', ').join(sql.Placeholder() for _ in pairs))

        cur_s.execute(sql.SQL('SELECT {cols} FROM {sch}.{tbl}').format(
            cols=sql.SQL(', ').join(sql.Identifier(c) for c in source_cols),
            sch=sql.Identifier(GEOETL_DB["schema"]), tbl=sql.Identifier(table_name_source)))
        idx = {c: i for i, c in enumerate(source_cols)}

        updated = inserted = no_key = 0
        for row in cur_s:
            key = row[idx[match]]
            if key is None:
                no_key += 1
                continue
            if update_sql is not None:
                cur_t.execute(update_sql, [row[idx[s]] for s, _ in set_pairs] + [key])
                found = cur_t.rowcount > 0
            else:
                cur_t.execute(exists_sql, [key])
                found = cur_t.fetchone() is not None
            if found:
                updated += 1
            else:
                cur_t.execute(insert_sql, [row[idx[s]] for s, _ in pairs])
                inserted += 1
        con_target.commit()
    except Exception:
        con_target.rollback()
        raise
    finally:
        con_source.close()
        con_target.close()

    print('UPSERT en %s.%s: %d actualizadas, %d insertadas.' % (esq, tab, updated, inserted))
    if no_key:
        print('UPSERT: %d filas sin valor en "%s" se han omitido.' % (no_key, match))
    if ignored:
        print('UPSERT: columnas que no existen en %s.%s y se ignoran: %s' % (esq, tab, ', '.join(ignored)))
    return {'updated': updated, 'inserted': inserted, 'without_key': no_key, 'ignored': ignored}


def output_Postgis(dicc):

    table_name_source = dicc['data'][0]

    db  = Connection.objects.get(name = dicc['db-option'])

    params = json.loads(db.connection_params)

    inSame = isInSamedb(params)

    print("Is in same server and database: "+str(inSame))

    esq = dicc['schema-name-option']
    tab = dicc['tablename']
    try:
        preservefid = dicc['preserve-fid']
    except:
        preservefid = False
    # Opción de APPEND «Numerar las filas en destino»: no se conserva el identificador de la entrada
    renumber = dicc.get('operation') == 'APPEND' and _param_true(dicc.get('renumber'))
    if renumber:
        preservefid = False
    
    # Verificar si se deben crear los campos de gvSIG Online
    try:
        create_gvsigol_fields = dicc['create-gvsigol-fields']
        if isinstance(create_gvsigol_fields, bool):
            create_gvsigol_fields = create_gvsigol_fields
        else:
            create_gvsigol_fields = create_gvsigol_fields == True or create_gvsigol_fields == 'true'
    except:
        create_gvsigol_fields = False

    con_source = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = con_source.cursor()
    cur_2 = con_source.cursor()

    sqlCount = sql.SQL("SELECT COUNT(*) FROM {sch_source}.{tbl_source}").format(
            sch_source = sql.Identifier(GEOETL_DB["schema"]),
            tbl_source = sql.Identifier(table_name_source))
    
    cur.execute(sqlCount)
    con_source.commit()
    for row in cur:
        count = row[0]
        break

    if count == 0 and dicc['operation'] != 'CREATE' and dicc['operation'] != 'OVERWRITE':
        print('There is no features in output')

    else:

        if dicc['operation'] == 'CREATE':

            if inSame:

                if count != 0:
                
                    sqlCreate = sql.SQL('create table {sch_target}.{tbl_target} as (select * from {sch_source}.{tbl_source})').format(
                        sch_target = sql.Identifier(esq),
                        tbl_target = sql.Identifier(tab),
                        sch_source = sql.Identifier(GEOETL_DB["schema"]),
                        tbl_source = sql.Identifier(table_name_source))
                    
                    cur.execute(sqlCreate)
                    con_source.commit()
                else:
                    sqlCreate = sql.SQL('create table IF NOT EXISTS {sch_target}.{tbl_target} as (select * from {sch_source}.{tbl_source})').format(
                        sch_target = sql.Identifier(esq),
                        tbl_target = sql.Identifier(tab),
                        sch_source = sql.Identifier(GEOETL_DB["schema"]),
                        tbl_source = sql.Identifier(table_name_source))
                    
                    cur.execute(sqlCreate)
                    con_source.commit()                    

                _ensure_ogc_fid_serial(cur, con_source, esq, tab)

                sqlAlter_ =  sql.SQL('ALTER TABLE {sch_target}.{tbl_target} ADD PRIMARY KEY (ogc_fid)').format(
                    sch_target = sql.Identifier(esq),
                    tbl_target = sql.Identifier(tab))
                try:
                    cur.execute(sqlAlter_)
                    con_source.commit()
                except:
                    pass

                try:

                    sqlIndex = sql.SQL('CREATE INDEX "{tbl}_wkb_geometry_geom_idx" on {sch_target}.{tbl_target} USING gist (wkb_geometry);').format(
                        tbl = sql.SQL(tab),
                        sch_target = sql.Identifier(esq),
                        tbl_target = sql.Identifier(tab))
                    
                    cur.execute(sqlIndex)
                    con_source.commit()

                except:
                    
                    print("No se ha podido crear el índice espacial")

                # Agregar campos de gvSIG Online si está marcada la opción
                if create_gvsigol_fields:
                    add_gvsigol_fields(cur, esq, tab)
                    con_source.commit()

                con_source.close()
                cur.close()

            #Create en diferente servidor o bbdd
            else:
                try:
                    srid, type_geom = get_type_n_srid(table_name_source)
                except:
                    type_geom = ''

                _conn_source = gdaltools.PgConnectionString(host=GEOETL_DB["host"], port=GEOETL_DB["port"], dbname=GEOETL_DB["database"], schema=GEOETL_DB["schema"], user=GEOETL_DB["user"], password=GEOETL_DB["password"])
                _conn_target = gdaltools.PgConnectionString(user = params["user"], password = params["passwd"], host = params["host"], port = params["port"], dbname = params["database"],  schema=esq)

                _ogr = gdaltools.ogr2ogr()
                _ogr.set_input(_conn_source, table_name=table_name_source)
                _ogr.set_output(_conn_target, table_name=tab)

                if count == 0:
                    _ogr.set_output_mode(layer_mode=_ogr.MODE_LAYER_APPEND, data_source_mode=_ogr.MODE_DS_UPDATE)
                else:
                    _ogr.set_output_mode(layer_mode=_ogr.MODE_DS_CREATE_OR_UPDATE, data_source_mode=_ogr.MODE_DS_UPDATE)

                _ogr.layer_creation_options = {
                    "LAUNDER": "YES",
                    "precision": "NO"
                }
                _ogr.config_options = {
                    "OGR_TRUNCATE": "NO"
                }
                _ogr.set_dim("2")

                _ogr.geom_type = type_geom

                _ogr.execute()
                
                # Agregar campos de gvSIG Online si está marcada la opción (servidor remoto)
                if create_gvsigol_fields:
                    try:
                        con_target = psycopg2.connect(user=params["user"], password=params["passwd"], 
                                                     host=params["host"], port=params["port"], 
                                                     database=params["database"])
                        cur_target = con_target.cursor()
                        add_gvsigol_fields(cur_target, esq, tab)
                        con_target.commit()
                        con_target.close()
                        cur_target.close()
                    except Exception as e:
                        print(f"Error al agregar campos gvSIG Online en servidor remoto: {str(e)}")
                
        elif dicc['operation'] == 'DROPANDCREATE':
            if inSame:
                sqlDrop = sql.SQL('DROP TABLE IF EXISTS {sch_target}.{tbl_target} CASCADE').format(
                    sch_target = sql.Identifier(esq),
                    tbl_target = sql.Identifier(tab)
                )
                cur.execute(sqlDrop)
                con_source.commit()

                sqlCreate = sql.SQL('CREATE TABLE {sch_target}.{tbl_target} AS SELECT * FROM {sch_source}.{tbl_source}').format(
                    sch_target = sql.Identifier(esq),
                    tbl_target = sql.Identifier(tab),
                    sch_source = sql.Identifier(GEOETL_DB["schema"]),
                    tbl_source = sql.Identifier(table_name_source)
                )
                cur.execute(sqlCreate)
                con_source.commit()

                _ensure_ogc_fid_serial(cur, con_source, esq, tab)

                sqlPK = sql.SQL('ALTER TABLE {sch_target}.{tbl_target} ADD PRIMARY KEY (ogc_fid)').format(
                    sch_target = sql.Identifier(esq),
                    tbl_target = sql.Identifier(tab)
                )
                try:
                    cur.execute(sqlPK)
                    con_source.commit()
                except:
                    pass

                try:
                    sqlIndex = sql.SQL('CREATE INDEX "{tbl}_wkb_geometry_geom_idx" ON {sch_target}.{tbl_target} USING gist (wkb_geometry)').format(
                        tbl = sql.SQL(tab),
                        sch_target = sql.Identifier(esq),
                        tbl_target = sql.Identifier(tab)
                    )
                    cur.execute(sqlIndex)
                    con_source.commit()
                except:
                    print("No se ha podido crear el índice espacial.")

                # Agregar campos de gvSIG Online si está marcada la opción
                if create_gvsigol_fields:
                    add_gvsigol_fields(cur, esq, tab)
                    con_source.commit()

                con_source.close()
                cur.close()
            else:
                try:
                    srid, type_geom = get_type_n_srid(table_name_source)
                except:
                    type_geom = ''

                _conn_source = gdaltools.PgConnectionString(
                    host=GEOETL_DB["host"], port=GEOETL_DB["port"], dbname=GEOETL_DB["database"],
                    schema=GEOETL_DB["schema"], user=GEOETL_DB["user"], password=GEOETL_DB["password"]
                )
                _conn_target = gdaltools.PgConnectionString(
                    user=params["user"], password=params["passwd"], host=params["host"],
                    port=params["port"], dbname=params["database"], schema=esq
                )

                _ogr = gdaltools.ogr2ogr()
                _ogr.set_input(_conn_source, table_name=table_name_source)
                _ogr.set_output(_conn_target, table_name=tab)

                _ogr.set_output_mode(layer_mode=_ogr.MODE_LAYER_OVERWRITE, data_source_mode=_ogr.MODE_DS_UPDATE)
                _ogr.config_options = {
                    "OGR_TRUNCATE": "NO"
                }
                _ogr.layer_creation_options = {
                    "LAUNDER": "YES",
                    "precision": "NO"
                 }
                _ogr.set_dim("2")
                _ogr.geom_type = type_geom

                _ogr.execute()
                
                # Agregar campos de gvSIG Online si está marcada la opción (servidor remoto)
                if create_gvsigol_fields:
                    try:
                        con_target = psycopg2.connect(user=params["user"], password=params["passwd"], 
                                                     host=params["host"], port=params["port"], 
                                                     database=params["database"])
                        cur_target = con_target.cursor()
                        add_gvsigol_fields(cur_target, esq, tab)
                        con_target.commit()
                        con_target.close()
                        cur_target.close()
                    except Exception as e:
                        print(f"Error al agregar campos gvSIG Online en servidor remoto: {str(e)}")
                
            refresh_layers_by_params(esq, tab, params)


        elif dicc['operation'] == 'APPEND' or dicc['operation'] == 'OVERWRITE':

            if inSame:

                if dicc['operation'] == 'OVERWRITE':

                    sqlTruncate = sql.SQL('TRUNCATE TABLE {sch_target}.{tbl_target} ').format(
                            sch_target = sql.Identifier(esq),
                            tbl_target = sql.Identifier(tab)
                            )
                    cur.execute(sqlTruncate)
                    con_source.commit()
                    
                elif dicc['operation'] == 'APPEND':
                    sqlCreate = sql.SQL('create table IF NOT EXISTS  {sch_target}.{tbl_target} as (select * from {sch_source}.{tbl_source})').format(
                        sch_target = sql.Identifier(esq),
                        tbl_target = sql.Identifier(tab),
                        sch_source = sql.Identifier(GEOETL_DB["schema"]),
                        tbl_source = sql.Identifier(table_name_source))

                    cur.execute(sqlCreate)
                    con_source.commit()

                sqlDatetype = 'SELECT column_name from information_schema.columns '
                sqlDatetype += "where table_schema = %s and table_name = %s "

                cur.execute(sql.SQL(sqlDatetype).format(),[GEOETL_DB["schema"], table_name_source])
                con_source.commit()

                attr_source = '('

                attrSourceList = []
                attrTargetList = []


                for row in cur:
                    attr_source = attr_source + ' {}, '
                    attrSourceList.append(row[0])
                    
                    if 'wkb_geometry' == row[0]:

                        sqlDatetype = 'SELECT column_name, data_type from information_schema.columns '
                        sqlDatetype += "where table_schema = %s and table_name = %s "

                        cur_2.execute(sql.SQL(sqlDatetype).format(),[esq, tab])
                        #con_source.commit()

                        for r in cur_2:
                            if  r[1] == 'USER-DEFINED' or r[1] == 'geometry':
                                if 'wkb_geometry' == r[0]:
                                    attrTargetList.append(row[0])
                                else:
                                    attrTargetList.append(r[0])
                                break

                    else:
                        attrTargetList.append(row[0])
                
                attr_source = attr_source[:-2] + ')'

                cur_2.close()

                # «Numerar las filas en destino»: sin ogc_fid, la tabla de destino numera las filas nuevas
                if renumber and 'ogc_fid' in attrSourceList and 'ogc_fid' in attrTargetList:
                    if _column_has_default(cur, esq, tab, 'ogc_fid'):
                        attrSourceList.remove('ogc_fid')
                        attrTargetList.remove('ogc_fid')
                        attr_source = '(' + ', '.join(['{}'] * len(attrSourceList)) + ')'
                    else:
                        print('Numerar: ogc_fid de %s.%s no tiene secuencia; se copia el de la entrada.' % (esq, tab))

                sqlInsert_ = 'INSERT INTO {sch_target}.{tbl_target} {attrs_target} SELECT {attrs_source} FROM {sch_source}.{tbl_source} '
                
                sqlInsert = sql.SQL(sqlInsert_).format(
                        sch_target = sql.Identifier(esq),
                        tbl_target = sql.Identifier(tab),
                        attrs_source = sql.SQL(attr_source[1:-1]).format(
                            *[sql.Identifier(field) for field in attrSourceList],
                        ),
                        attrs_target = sql.SQL(attr_source).format(
                            *[sql.Identifier(field) for field in attrTargetList],
                        ),
                        sch_source = sql.Identifier(GEOETL_DB["schema"]),
                        tbl_source = sql.Identifier(table_name_source)
                        )

                cur.execute(sqlInsert)
                con_source.commit()

                con_source.close()
                cur.close()
                

            #insert en diferente servidor o bddd
            else:

                try:
                    srid, type_geom = get_type_n_srid(table_name_source)
                except:
                    type_geom = ''

                _conn_source = gdaltools.PgConnectionString(host=GEOETL_DB["host"], port=GEOETL_DB["port"], dbname=GEOETL_DB["database"], schema=GEOETL_DB["schema"], user=GEOETL_DB["user"], password=GEOETL_DB["password"])
                _conn_target = gdaltools.PgConnectionString(user = params["user"], password = params["passwd"], host = params["host"], port = params["port"], dbname = params["database"],  schema=esq)
                _ogr = gdaltools.ogr2ogr()
                _ogr.set_input(_conn_source, table_name=table_name_source)
                _ogr.set_output(_conn_target, table_name=tab)
                
                if preservefid == True or preservefid == "true":
                    _ogr.set_preserve_fid(True)

                if dicc['operation'] == 'OVERWRITE':
                    _ogr.set_output_mode(layer_mode=_ogr.MODE_LAYER_OVERWRITE, data_source_mode=_ogr.MODE_DS_UPDATE)
                    _ogr.config_options = {
                        "OGR_TRUNCATE": "YES"
                    }
                else:
                    _ogr.set_output_mode(layer_mode=_ogr.MODE_LAYER_APPEND, data_source_mode=_ogr.MODE_DS_UPDATE)
                    _ogr.config_options = {
                        "OGR_TRUNCATE": "NO"
                    }

                _ogr.layer_creation_options = {
                    "LAUNDER": "YES",
                    "precision": "NO"
                }

                _ogr.set_dim("2")
                _ogr.geom_type = type_geom
                _ogr.execute()

            # Opción de APPEND «Conservar solo los últimos N días» (sin días, no hace nada)
            if dicc['operation'] == 'APPEND':
                _apply_retention(dicc, params)

        elif dicc['operation'] == 'UPDATE':
           
            sqlDatetype = 'SELECT column_name from information_schema.columns '
            sqlDatetype += "where table_schema = %s and table_name = %s "

            cur.execute(sql.SQL(sqlDatetype).format(),[GEOETL_DB["schema"], table_name_source])
            con_source.commit()

            attr_source = []

            geometry = False

            for row in cur:
                attr_source.append(row[0])
                if 'wkb_geometry' == row[0]:
                    geometry = True

            if inSame:

                cur_2 = con_source.cursor()

            else:

                con_target = psycopg2.connect(user = params["user"], password = params["passwd"], host = params["host"], port = params["port"], database = params["database"])
                cur_2 = con_target.cursor()

            if geometry:

                sqlDatetype = 'SELECT column_name, data_type from information_schema.columns '
                sqlDatetype += "where table_schema = %s and table_name = %s "

                if inSame:

                    cur.execute(sql.SQL(sqlDatetype).format(),[esq, tab])
                    con_source.commit()

                    for row in cur:
                        if  row[1] == 'USER-DEFINED' or row[1] == 'geometry':
                            if 'wkb_geometry' == row[0]:
                                attr_target = 'wkb_geometry'
                            else:
                                attr_target = row[0]
                            break
                else:

                    cur_2.execute(sql.SQL(sqlDatetype).format(),[esq, tab])
                    con_target.commit()

                    for row in cur_2:
                        if  row[1] == 'USER-DEFINED' or row[1] == 'geometry':
                            if 'wkb_geometry' == row[0]:
                                attr_target = 'wkb_geometry'
                            else:
                                attr_target = row[0]
                            break


            cur.execute(sql.SQL('SELECT * FROM {sch_source}.{tbl_source}').format(
                sch_source = sql.Identifier(GEOETL_DB["schema"]),
                tbl_source = sql.Identifier(table_name_source)
            ))

            con_source.commit()

            for row in cur:
                attrs_update ='UPDATE {sch_target}.{tbl_target} SET '
                attrList =[]
                valueList =[]

                for i in range (0, len(attr_source)):
                    if dicc['match'] == attr_source[i]:
                        value = row[i]
                        
                    elif attr_source[i] == 'wkb_geometry':
                        attrList.append(attr_target)
                        valueList.append(row[i])
                        attrs_update = attrs_update + '{} = %s, '
                        
                    else:
                        attrList.append(attr_source[i])
                        valueList.append(row[i])
                        attrs_update = attrs_update + '{} = %s, '

                valueList.append(value)
                attrs_update = attrs_update[:-2] + ' WHERE {match} = %s'

                sqlUpdate = sql.SQL(attrs_update).format(
                        sch_target = sql.Identifier(esq),
                        tbl_target = sql.Identifier(tab),
                        *[sql.Identifier(field) for field in attrList],
                        match = sql.Identifier(dicc['match'])
                        
                    )

                cur_2.execute(sqlUpdate,valueList)

                if inSame:

                    con_source.commit()

                else:
                    con_target.commit()

            con_source.close()
            cur.close()

            try:
                con_target.close()
            except:
                pass
            cur_2.close()
                    

        elif dicc['operation'] == 'UPSERT':
            # Actualizar o insertar (operación nueva): ver _upsert_postgis
            con_source.close()
            _upsert_postgis(dicc, table_name_source, params)

        elif dicc['operation'] == 'DELETE':

            sqlDatetype = 'SELECT column_name from information_schema.columns '
            sqlDatetype += "where table_schema = %s and table_name = %s "

            cur.execute(sql.SQL(sqlDatetype).format(),[GEOETL_DB["schema"], table_name_source])
            con_source.commit()

            attr_source = []

            geometry = False

            for row in cur:
                attr_source.append(row[0])
                if 'wkb_geometry' == row[0]:
                    geometry = True

            if geometry:

                sqlDatetype = 'SELECT column_name, data_type from information_schema.columns '
                sqlDatetype += "where table_schema = %s and table_name = %s "

                cur.execute(sql.SQL(sqlDatetype).format(),[esq, tab])
                con_source.commit()

                for row in cur:
                    if  row[1] == 'USER-DEFINED' or row[1] == 'geometry':
                        if 'wkb_geometry' == row[0]:
                            attr_target = 'wkb_geometry'
                        else:
                            attr_target = row[0]
                        break

            cur.execute(sql.SQL('SELECT * FROM {sch_source}.{tbl_source}').format(
                sch_source = sql.Identifier(GEOETL_DB["schema"]),
                tbl_source = sql.Identifier(table_name_source)
            ))

            con_source.commit()

            if inSame:

                cur_2 = con_source.cursor()

            else:

                con_target = psycopg2.connect(user = params["user"], password = params["passwd"], host = params["host"], port = params["port"], database = params["database"])
                cur_2 = con_target.cursor()

            for row in cur:

                for i in range (0, len(attr_source)):
                    if dicc['match'] == attr_source[i]:
                        value = row[i]

                sqlDelete = sql.SQL('DELETE FROM {sch_target}.{tbl_target} WHERE {match} = %s').format(
                        sch_target = sql.Identifier(esq),
                        tbl_target = sql.Identifier(tab),
                        match = sql.Identifier(dicc['match'])
                    )

                cur_2.execute(sqlDelete,[value])

                if inSame:

                    con_source.commit()

                else:
                    con_target.commit()

            con_source.close()
            cur.close()

            try:
                con_target.close()
            except:
                pass
            cur_2.close()


def input_Csv(dicc):

    table_name = dicc['id']
    
    # Determine header parameter for pandas
    base_skiprows = int(dicc.get("header", 0))  # Always respect skip header value
    if dicc.get('schema-option') == 'no-schema':
        header_param = None  # No schema row - pandas will use integer indices
    else:
        header_param = 0  # First row after skipped rows contains schema
    no_data_lines = base_skiprows + (1 if header_param == 0 else 0)
    rows_read = 0

    if dicc.get('reading') == 'multiple':
        # Handle multiple CSV files from folder
        x = 0
        if not os.listdir(dicc["csv-file"]):
            raise Exception("No CSV/TXT files in folder "+dicc["csv-file"])
        
        global_column_names = None
        rows_total = etl_progress.csv_rows(
            [dicc["csv-file"]+'/'+f for f in os.listdir(dicc["csv-file"])
             if f.endswith((".csv", ".txt", ".CSV", ".TXT"))], no_data_lines)
        
        for file in os.listdir(dicc["csv-file"]):
            if file.endswith((".csv", ".txt", ".CSV", ".TXT")):
                file_path = dicc["csv-file"]+'/'+file
                
                # Process this file in chunks
                first_file_first_chunk = (x == 0)
                chunk_counter = 10000
                file_first_chunk = True
                chunk_number = 0

                while chunk_counter == 10000:
                    if file_first_chunk:
                        # First chunk: read header row after skipping base_skiprows
                        df = pd.read_csv(file_path, sep=dicc["separator"], encoding=etl_schema.csv_codec(dicc), 
                                       skiprows=base_skiprows, nrows=10000, 
                                       header=header_param)
                    else:
                        # Subsequent chunks: skip header row + base_skiprows + already read data
                        # If header_param is 0, we need to account for the header row (1 row)
                        # plus all data rows already read (chunk_number * 10000)
                        header_offset = 1 if header_param == 0 else 0
                        rows_to_skip = base_skiprows + header_offset + (chunk_number * 10000)
                        df = pd.read_csv(file_path, sep=dicc["separator"], encoding=etl_schema.csv_codec(dicc), 
                                       skiprows=rows_to_skip, nrows=10000, 
                                       header=None, names=global_column_names)
                    
                    chunk_counter = df.shape[0]
                    
                    if chunk_counter > 0:
                        # Generate automatic column names if no schema (only for first chunk of first file)
                        if dicc.get('schema-option') == 'no-schema' and file_first_chunk:
                            import string
                            num_cols = len(df.columns)
                            df.columns = [string.ascii_uppercase[i] if i < 26 else f"Column{i+1}" for i in range(num_cols)]
                            if global_column_names is None:
                                global_column_names = list(df.columns)
                        elif file_first_chunk and global_column_names is None:
                            # First chunk with schema - save column names
                            global_column_names = list(df.columns)
                        elif file_first_chunk and global_column_names is not None:
                            # First chunk of subsequent files - use established names
                            df.columns = global_column_names
                        
                        df['_filename'] = file
                        df_obj = df.select_dtypes(['object'])
                        df[df_obj.columns] = df_obj.apply(lambda x: x.str.lstrip(' '))
                        
                        conn_string = 'postgresql://'+GEOETL_DB['user']+':'+GEOETL_DB['password']+'@'+GEOETL_DB['host']+':'+GEOETL_DB['port']+'/'+GEOETL_DB['database']
                        db = create_engine(conn_string)
                        conn = db.connect()
                        
                        if first_file_first_chunk:
                            df.to_sql(table_name, con=conn, schema= GEOETL_DB['schema'], if_exists='replace', index=False)
                            first_file_first_chunk = False
                        else:
                            df.to_sql(table_name, con=conn, schema= GEOETL_DB['schema'], if_exists='append', index=False)
                        
                        conn.close()
                        db.dispose()
                        
                        file_first_chunk = False
                        rows_read += chunk_counter
                        etl_cancel.report(rows_read, rows_total)
                    
                    chunk_number += 1
                
                x += 1
    else:
        # Handle single CSV file (original logic)
        first = True
        counter = 10000
        chunk_number = 0
        column_names = None
        rows_total = etl_progress.csv_rows([dicc["csv-file"]], no_data_lines)

        while counter == 10000:

            if first:
                # First chunk: read header row after skipping base_skiprows
                df = pd.read_csv(dicc["csv-file"], sep=dicc["separator"], encoding=etl_schema.csv_codec(dicc), 
                                skiprows=base_skiprows, nrows=10000, 
                                header=header_param)
            else:
                # Subsequent chunks: skip header row + base_skiprows + already read data
                # If header_param is 0, we need to account for the header row (1 row)
                # plus all data rows already read (chunk_number * 10000)
                header_offset = 1 if header_param == 0 else 0
                rows_to_skip = base_skiprows + header_offset + (chunk_number * 10000)
                df = pd.read_csv(dicc["csv-file"], sep=dicc["separator"], encoding=etl_schema.csv_codec(dicc), 
                                skiprows=rows_to_skip, nrows=10000, 
                                header=None, names=column_names)

            counter = df.shape[0]

            conn_string = 'postgresql://'+GEOETL_DB['user']+':'+GEOETL_DB['password']+'@'+GEOETL_DB['host']+':'+GEOETL_DB['port']+'/'+GEOETL_DB['database']
        
            db = create_engine(conn_string)
            conn = db.connect()

            if first:
                    
                # Generate automatic column names if no schema
                if dicc.get('schema-option') == 'no-schema':
                    import string
                    num_cols = len(df.columns)
                    df.columns = [string.ascii_uppercase[i] if i < 26 else f"Column{i+1}" for i in range(num_cols)]

                column_names = list(df.columns)

                df_obj = df.select_dtypes(['object'])
                df[df_obj.columns] = df_obj.apply(lambda x: x.str.lstrip(' '))

                df.to_sql(table_name, con=conn, schema= GEOETL_DB['schema'], if_exists='replace', index=False)
                first = False
                
            else:

                df_obj = df.select_dtypes(['object'])
                df[df_obj.columns] = df_obj.apply(lambda x: x.str.lstrip(' '))

                df.to_sql(table_name, con=conn, schema= GEOETL_DB['schema'], if_exists='append', index=False)

            chunk_number += 1

            conn.close()
            db.dispose()

            rows_read += counter
            etl_cancel.report(rows_read, rows_total)
        
    return [table_name]

def trans_Reproject(dicc):

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    sourceepsg = str(dicc['source-epsg'])
    targetepsg = str(dicc['target-epsg'])

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('create table {schema}.{tbl_target} as (select * from {schema}.{tbl_source})').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        tbl_source = sql.Identifier(table_name_source))
    cur.execute(sqlDup)
    conn.commit()

    try:
        srid, type_geom = get_type_n_srid(table_name_source)
    except:
        type_geom = ''

    if sourceepsg == '':
        pass
    else:
        sqlAlter_ = 'ALTER TABLE {schema}.{tbl_target} ALTER COLUMN wkb_geometry TYPE geometry({type_geom},{epsg}) USING ST_SetSRID(wkb_geometry, {epsg})'
        sqlAlter = sql.SQL(sqlAlter_).format(
                    schema = sql.Identifier(GEOETL_DB["schema"]),
                    tbl_target = sql.Identifier(table_name_target),
                    type_geom = sql.SQL(type_geom),
                    epsg = sql.SQL(sourceepsg))
      
        cur.execute(sqlAlter)
        conn.commit()

    sqlTransf_ = 'ALTER TABLE {schema}.{tbl_target} ALTER COLUMN wkb_geometry TYPE geometry({type_geom},{epsg}) USING ST_Transform(wkb_geometry, {epsg})'
    
    sqlTransf = sql.SQL(sqlTransf_).format(
                schema = sql.Identifier(GEOETL_DB["schema"]),
                tbl_target = sql.Identifier(table_name_target),
                type_geom = sql.SQL(type_geom),
                epsg = sql.SQL(targetepsg))

    cur.execute(sqlTransf)
    conn.commit()
    
    return[table_name_target]

def trans_Counter(dicc):

    attr = dicc['attr']
    
    gbAttr= dicc['group-by-attr']
    
    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    if gbAttr == '-':

        sqlDup = sql.SQL('create table {schema}.{tbl_target} as (select * from {schema}.{tbl_source})').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            tbl_source = sql.Identifier(table_name_source))
        cur.execute(sqlDup)
        conn.commit()

        sqlAdd_ = 'ALTER TABLE {schema}.{tbl_target} ADD COLUMN {attr} SERIAL; '  
        sqlAdd = sql.SQL(sqlAdd_).format(
                    schema = sql.Identifier(GEOETL_DB["schema"]),
                    tbl_target = sql.Identifier(table_name_target),
                    attr = sql.Identifier(attr))

        cur.execute(sqlAdd)
        conn.commit()
    else:
        sqlDup = 'create table {schema}.{tbl_target} as (select *, row_number() OVER (PARTITION BY {attr}) from {schema}.{tbl_source}  ORDER BY {attr});'

        cur.execute(sql.SQL(sqlDup).format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            tbl_source = sql.Identifier(table_name_source),
            attr = sql.Identifier(gbAttr)
        ))
        conn.commit()
        
        sqlRename = 'ALTER TABLE {schema}.{tbl_target} RENAME COLUMN "row_number" TO {attr};'

        cur.execute(sql.SQL(sqlRename).format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            attr = sql.Identifier(attr)
        ))
        conn.commit()

    conn.close()
    cur.close()
 
    return [table_name_target]

def trans_Calculator(dicc):

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']
    attr = dicc['attr']
    expression= dicc['expression']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('create table {schema}.{tbl_target} as (select * from {schema}.{tbl_source})').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        tbl_source = sql.Identifier(table_name_source))
    cur.execute(sqlDup)
    conn.commit()

    sqlCount = sql.SQL('SELECT count(*) FROM {}.{}').format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target)) 
    cur.execute(sqlCount)

    run = False
    for row in cur:
        if row[0] != 0:
            run = True

    if run:
        srid = _geometry_srid(cur, table_name_target, attr)
        if srid is not None:
            _set_geometry_type(cur, table_name_target, attr, 'Geometry', srid)

        sqlInsert = sql.SQL('UPDATE {schema}.{tbl_target} SET {attr} = {expres} ').format(
                schema = sql.Identifier(GEOETL_DB["schema"]),
                tbl_target = sql.Identifier(table_name_target),
                attr = sql.Identifier(attr),
                expres = sql.SQL(expression))
             

        cur.execute(sqlInsert)
        conn.commit()

        if srid is not None:
            cur.execute(sql.SQL('SELECT DISTINCT GeometryType({attr}) FROM {schema}.{tbl} WHERE {attr} IS NOT NULL').format(
                attr = sql.Identifier(attr),
                schema = sql.Identifier(GEOETL_DB["schema"]),
                tbl = sql.Identifier(table_name_target)))
            types = [row[0] for row in cur.fetchall()]
            if len(types) == 1:
                _set_geometry_type(cur, table_name_target, attr, types[0], srid)
            conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]


def _geometry_srid(cur, table, column):
    """SRID si la columna es una geometría de la tabla temporal; None si es un atributo normal."""
    cur.execute('SELECT srid FROM geometry_columns WHERE f_table_schema = %s AND f_table_name = %s '
                'AND f_geometry_column = %s', [GEOETL_DB["schema"], table, column])
    row = cur.fetchone()
    return (row[0] or 0) if row else None


def _set_geometry_type(cur, table, column, geometry_type, srid):
    """Cambia el tipo de la geometría: una columna MultiPolygon no admite, por ejemplo, el resultado de ST_Centroid."""
    target = sql.SQL('geometry({}, {})').format(sql.SQL(geometry_type), sql.Literal(int(srid))) if srid else sql.SQL('geometry')
    cur.execute(sql.SQL('ALTER TABLE {schema}.{tbl} ALTER COLUMN {col} TYPE {target} USING {col}').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl = sql.Identifier(table),
        col = sql.Identifier(column),
        target = target))

CADASTRAL_WINDOW_SECONDS = 3600.0
CADASTRAL_MAX_REQUESTS = 3600
CADASTRAL_MAX_WAITS_PER_ROW = 2


def _seconds_since(moment):
    """
    Segundos transcurridos desde 'moment', tolerando que venga naive o aware.
    Un valor naive procedente de la BD se interpreta como UTC, que es como lo
    almacena Django con USE_TZ activo. Puede ser negativo si 'moment' está en el
    futuro por un desajuste de relojes.
    """
    now = dj_timezone.now()

    if moment is None:
        return CADASTRAL_WINDOW_SECONDS

    if dj_timezone.is_aware(now) and dj_timezone.is_naive(moment):
        moment = dj_timezone.make_aware(moment, dt_timezone.utc)
    elif dj_timezone.is_naive(now) and dj_timezone.is_aware(moment):
        moment = dj_timezone.localtime(moment).replace(tzinfo=None)

    return (now - moment).total_seconds()


def _is_cadastral_window_expired(elapsed):
    """
    La ventana se considera agotada si ha pasado más de una hora o si la marca de
    tiempo guardada no es fiable por estar en el futuro.
    """
    return elapsed < 0 or elapsed >= CADASTRAL_WINDOW_SECONDS


def check_and_reset_cadastral_requests():
    """
    Verifica y resetea el contador de peticiones cadastrales si ha pasado 1 hora
    """
    try:
        cr_model = cadastral_requests.objects.get(name='cadastral_requests')
    except cadastral_requests.DoesNotExist:
        # Si no existe el registro, no hacer nada (se creará cuando sea necesario)
        return

    if _is_cadastral_window_expired(_seconds_since(cr_model.lastRequest)):
        cr_model.requests = 0
        cr_model.lastRequest = dj_timezone.now()
        cr_model.save()


def reserve_cadastral_request():
    """
    Reserva una petición a catastro dentro de la ventana horaria vigente.

    'lastRequest' marca el inicio de la ventana, no la última petición, para que
    la ventana pueda expirar aunque se estén lanzando peticiones sin pausa.

    Devuelve los segundos que faltan para poder pedir (0.0 si ya se ha reservado).
    """
    # El lock de fila se libera al salir del bloque, antes de cualquier espera,
    # para no bloquear a otros workers mientras se agota la ventana.
    with transaction.atomic():
        cadastral_requests.objects.get_or_create(
            name='cadastral_requests',
            defaults={'requests': 0})

        cr_model = cadastral_requests.objects.select_for_update().filter(
            name='cadastral_requests').first()

        elapsed = _seconds_since(cr_model.lastRequest)

        if _is_cadastral_window_expired(elapsed):
            cr_model.requests = 0
            cr_model.lastRequest = dj_timezone.now()
            elapsed = 0.0

        if cr_model.requests >= CADASTRAL_MAX_REQUESTS:
            return max(0.0, CADASTRAL_WINDOW_SECONDS - elapsed)

        if cr_model.requests == 0:
            cr_model.lastRequest = dj_timezone.now()

        cr_model.requests += 1
        cr_model.save()

    return 0.0

def trans_CadastralGeom(dicc):

    from gvsigol_plugin_catastro.views import get_rc_polygon
    
    # Verificar y resetear contador de peticiones cadastrales si es necesario
    check_and_reset_cadastral_requests()
    
    attr = dicc['attr']

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()
    cur2 = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()


    # Definición de la columna de texto
    refcat_column = sql.Identifier("refcat")
    text_column = sql.SQL("{} TEXT").format(refcat_column)

    # Definición de la columna de geometría multipolígono
    geom_column = sql.Identifier("wkb_geometry")
    geometry_column = sql.SQL("{} GEOMETRY(MULTIPOLYGON, 4326)").format(geom_column)

    # Crear la tabla
    create_table_query = sql.SQL("CREATE TABLE IF NOT EXISTS {}.{} ({});").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier("geometriacatastral"),
        sql.SQL(', ').join([text_column, geometry_column])
    )

    # Ejecutar la consulta para crear la tabla
    cur.execute(create_table_query)
    conn.commit()


    sqlJoin_ = 'create table {sch}.{tbl_target} as (select A0.*, A1.wkb_geometry from {sch}.{tbl_source} AS A0 LEFT JOIN {sch}."geometriacatastral" AS A1 ON A0.{attr} = A1."refcat");'

    sqlJoin = sql.SQL(sqlJoin_).format(
        sch = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        tbl_source = sql.Identifier(table_name_source),
        attr = sql.Identifier(attr))
        
    cur.execute(sqlJoin)
    conn.commit()    


    sqlAdd = sql.SQL('ALTER TABLE {schema}.{tbl_target} ADD COLUMN "_id_temp" SERIAL; ').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target)
    )

    cur.execute(sqlAdd)
    conn.commit()

    sqlSel = sql.SQL('SELECT {attr}, "_id_temp" FROM {schema}.{tbl_target} WHERE wkb_geometry is NULL').format(
        attr = sql.Identifier(attr),
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target)
    )
    cur.execute(sqlSel)
    # Sin transacción abierta: si se para el nodo a mitad, no deja bloqueada la tabla
    conn.commit()
    
    for done, row in enumerate(cur):

        etl_cancel.report(done, cur.rowcount)

        wait = reserve_cadastral_request()
        waits = 0

        while wait > 0 and waits < CADASTRAL_MAX_WAITS_PER_ROW:
            wait = min(wait, CADASTRAL_WINDOW_SECONDS)
            logger.info('trans_CadastralGeom: cuota horaria de catastro alcanzada, esperando ' + str(round(wait / 60.0, 1)) + ' minutos.')
            print("Take a coffee. The maximum number of requests to cadastre has been reached. The process will continue in "+str(round(wait / 60.0, 1))+" minutes.")

            etl_cancel.sleep(wait)
            waits += 1
            wait = reserve_cadastral_request()

        if wait > 0:
            logger.error('trans_CadastralGeom: cuota horaria de catastro agotada, se omite la referencia ' + str(row[0]))
            continue

        try:
            features = get_rc_polygon(row[0].replace(' ', ''))

            if not features:
                logger.warning('trans_CadastralGeom: catastro no devuelve geometria para la referencia ' + str(row[0]))
                continue

            i ={}
            coordinates =[]
            srs = None

            for feature in features:
                edgeCoord = []

                coords = feature['coords'].split(" ")
                srs = feature['srs'].split(":")[1]

                pairCoord = []
                for j in range (0, len(coords)):
                    pairCoord.insert(0, float(coords[j]))

                    if j != 0 and j % 2!=0:

                        edgeCoord.append(pairCoord)
                        pairCoord =[]

                coordinates.append(edgeCoord)

            if len(coordinates) >= 1:

                i['geometry'] = {"type": 'MultiPolygon',
                                'coordinates': [coordinates]
                                }

            if 'geometry' not in i or srs is None:
                logger.warning('trans_CadastralGeom: geometria vacia para la referencia ' + str(row[0]))
                continue

            sqlUpdate = sql.SQL('UPDATE {schema}.{tbl_target} SET wkb_geometry = ST_SetSRID(ST_GeomFromGeoJSON( %s), %s) WHERE "_id_temp" = %s').format(
                    schema = sql.Identifier(GEOETL_DB["schema"]),
                    tbl_target = sql.Identifier(table_name_target)
                )

            cur2.execute(sqlUpdate,[str(json.dumps(i["geometry"])), srs, str(row[1])])
            conn.commit()

            insert = True

            sqlSelDup = sql.SQL('SELECT count(*) FROM {schema}.geometriacatastral WHERE refcat = %s').format(
                    schema = sql.Identifier(GEOETL_DB["schema"])
                )

            cur2.execute(sqlSelDup, [row[0]])
            conn.commit()

            for d in cur2:
                if int(d[0]) > 0:
                    insert = False

            if insert:

                sqlInsert = sql.SQL('INSERT INTO {schema}.geometriacatastral(refcat, wkb_geometry) VALUES (%s, ST_SetSRID(ST_GeomFromGeoJSON( %s), %s))').format(
                        schema = sql.Identifier(GEOETL_DB["schema"])
                    )

                cur2.execute(sqlInsert, [row[0], str(json.dumps(i["geometry"])), srs])
                conn.commit()


        except Exception as e:
            logger.error('trans_CadastralGeom: error procesando la referencia ' + str(row[0]) + ': ' + str(e))
            print(str(e))
            conn.rollback()

    sqlDropCol = sql.SQL('ALTER TABLE {schema}.{tbl_target} DROP COLUMN _id_temp;').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target)
    )

    cur.execute(sqlDropCol)
    conn.commit()

    conn.close()
    cur.close()
    cur2.close()

    return [table_name_target]

def _reserve_cadastral_slot(node, ref):
    """Espera turno en el límite horario de Catastro (como trans_CadastralGeom). False si se agota."""
    wait = reserve_cadastral_request()
    waits = 0
    while wait > 0 and waits < CADASTRAL_MAX_WAITS_PER_ROW:
        wait = min(wait, CADASTRAL_WINDOW_SECONDS)
        logger.info('%s: cuota horaria de catastro alcanzada, esperando %s minutos.' % (node, round(wait / 60.0, 1)))
        print("The maximum number of requests to cadastre has been reached. The process will continue in "
              + str(round(wait / 60.0, 1)) + " minutes.")
        etl_cancel.sleep(wait)
        waits += 1
        wait = reserve_cadastral_request()
    if wait > 0:
        logger.error('%s: cuota horaria de catastro agotada, se omite la referencia %s' % (node, ref))
        return False
    return True


def trans_CadastralData(dicc):
    """
    «Datos catastrales»: añade a cada fila los datos de Catastro (Consulta_DNPRC) que elige el usuario
    a partir de la columna con la referencia catastral. Ver catastro_data.py.

    - Una petición por referencia distinta. Si una fila trae varias, o la referencia es de parcela con
      varios inmuebles, los números se suman y los textos se unen con «; ». Los datos de parcela
      (suelo, construcciones, cultivos) cuentan una vez por parcela, y una referencia de 20 cuya parcela
      también viene con la de 14 no se suma dos veces (catastro_data.combine).
    - Referencia vacía o errónea, o error de Catastro: columnas vacías y aviso en el log; el proceso sigue.
    - Si ya llega una columna con el mismo nombre, se sustituye.
    """
    from . import catastro_data

    attr = dicc['attr']
    fields = catastro_data.normalize_fields(dicc.get('fields'))

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']
    schema = GEOETL_DB["schema"]

    check_and_reset_cadastral_requests()

    conn = psycopg2.connect(user=GEOETL_DB["user"], password=GEOETL_DB["password"], host=GEOETL_DB["host"],
                            port=GEOETL_DB["port"], database=GEOETL_DB["database"])
    try:
        cur = conn.cursor()
        cur.execute(sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
            sql.Identifier(schema), sql.Identifier(table_name_target)))
        cur.execute(sql.SQL("CREATE TABLE {sch}.{tgt} AS (SELECT * FROM {sch}.{src})").format(
            sch=sql.Identifier(schema), tgt=sql.Identifier(table_name_target),
            src=sql.Identifier(table_name_source)))

        cur.execute('SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s',
                    [schema, table_name_target])
        existing = [r[0] for r in cur.fetchall()]
        if attr not in existing:
            raise Exception('Datos catastrales: la columna "%s" no está en los datos de entrada.' % attr)

        for field in fields:
            col_type = 'double precision' if field['type'] == catastro_data.NUMBER else 'text'
            if field['column'] in existing:
                if field['column'] == attr:
                    raise Exception('Datos catastrales: la columna "%s" es la de la referencia; elige otro nombre.'
                                    % attr)
                logger.info('trans_CadastralData: se sustituye la columna %s' % field['column'])
                cur.execute(sql.SQL("ALTER TABLE {}.{} DROP COLUMN {}").format(
                    sql.Identifier(schema), sql.Identifier(table_name_target), sql.Identifier(field['column'])))
            cur.execute(sql.SQL("ALTER TABLE {}.{} ADD COLUMN {} " + col_type).format(
                sql.Identifier(schema), sql.Identifier(table_name_target), sql.Identifier(field['column'])))

        cur.execute(sql.SQL('ALTER TABLE {}.{} ADD COLUMN "_id_temp" SERIAL').format(
            sql.Identifier(schema), sql.Identifier(table_name_target)))
        conn.commit()

        cur.execute(sql.SQL('SELECT "_id_temp", {attr} FROM {sch}.{tgt}').format(
            attr=sql.Identifier(attr), sch=sql.Identifier(schema), tgt=sql.Identifier(table_name_target)))
        rows = cur.fetchall()

        update_sql = sql.SQL('UPDATE {sch}.{tgt} SET {sets} WHERE "_id_temp" = %s').format(
            sch=sql.Identifier(schema), tgt=sql.Identifier(table_name_target),
            sets=sql.SQL(', ').join(sql.SQL('{} = %s').format(sql.Identifier(f['column'])) for f in fields))

        cache = {}
        session = requests.Session()
        without_ref = failed = 0
        for done, (id_temp, value) in enumerate(rows):
            etl_cancel.report(done, len(rows))
            refs = catastro_data.extract_refs(value)
            if not refs:
                without_ref += 1
                continue
            results = []
            result_refs = []
            for ref in refs:
                if ref not in cache:
                    if not _reserve_cadastral_slot('trans_CadastralData', ref):
                        cache[ref] = None
                    else:
                        try:
                            root = catastro_data.fetch(ref, session=session)
                            error = catastro_data.error_of(root)
                            if error:
                                logger.warning('trans_CadastralData: %s: %s' % (ref, error))
                            cache[ref] = catastro_data.extract(root, fields)
                        except Exception as e:
                            logger.error('trans_CadastralData: error consultando %s: %s' % (ref, e))
                            print('Cadastre error for %s: %s' % (ref, e))
                            cache[ref] = None
                if cache[ref] is None:
                    failed += 1
                else:
                    results.append(cache[ref])
                    result_refs.append(ref)
            values = catastro_data.combine(results, fields, refs=result_refs)
            cur.execute(update_sql, [values.get(f['column']) for f in fields] + [id_temp])
        conn.commit()

        cur.execute(sql.SQL('ALTER TABLE {}.{} DROP COLUMN "_id_temp"').format(
            sql.Identifier(schema), sql.Identifier(table_name_target)))
        conn.commit()
    finally:
        conn.close()

    print('Cadastral data: %d rows, %d references queried, %d without reference, %d failed.'
          % (len(rows), len(cache), without_ref, failed))
    return [table_name_target]


def trans_MGRS(dicc):
    
    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()
    cur_2 = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('create table {schema}.{tbl_target} as (select * from {schema}.{tbl_source});').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        tbl_source = sql.Identifier(table_name_source))
    cur.execute(sqlDup)
    conn.commit()
    
    select = dicc['select']

    m = mgrs.MGRS()
    
    if select == 'mgrstolatlon':
        grid = dicc['mgrs']

        sqlAdd = sql.SQL('ALTER TABLE {schema}.{tbl_target} ADD COLUMN _lat FLOAT DEFAULT NULL, ADD COLUMN _lon FLOAT DEFAULT NULL').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target))
        
        cur.execute(sqlAdd)
        conn.commit()

        sqlSelect = sql.SQL('SELECT {grid} FROM {schema}.{tbl_target}').format(
            grid = sql.Identifier(grid),
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target)
        )
        cur.execute(sqlSelect)
        conn.commit()
        
        for done, row in enumerate(cur):
            etl_cancel.report(done, cur.rowcount)
            try:
                lat, lon = m.toLatLon(row[0].replace(" ", ""))

                sqlUpdate = sql.SQL('UPDATE {schema}.{tbl_target}  SET _lat = %s, _lon = %s WHERE {grid} = %s ').format(
                    grid = sql.Identifier(grid),
                    schema = sql.Identifier(GEOETL_DB["schema"]),
                    tbl_target = sql.Identifier(table_name_target)
                )
                cur_2.execute(sqlUpdate,[lat, lon, row[0]])
                conn.commit()

            except Exception as e:
                logger.error('GRID: '+row[0] + ' ERROR: '+ str(e))
                print('GRID: '+row[0] + ' ERROR: '+ str(e))

    else:
        lat = dicc['lat']
        lon = dicc['lon']

        sqlAdd = sql.SQL('ALTER TABLE {schema}.{tbl_target} ADD COLUMN _grid TEXT DEFAULT NULL').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target))

        cur.execute(sqlAdd)
        conn.commit()

        sqlSelect = sql.SQL('SELECT {lat}, {lon} FROM {schema}.{tbl_target}').format(
            lat = sql.Identifier(lat),
            lon = sql.Identifier(lon),
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target))

        cur.execute(sqlSelect)
        conn.commit()
        
        for done, row in enumerate(cur):
            etl_cancel.report(done, cur.rowcount)
            try:
                grid = m.toMGRS(row[0], row[1])

                sqlUpdate = sql.SQL('UPDATE {schema}.{tbl_target} SET _grid = %s WHERE {lat} = %s AND {lon} = %s ').format(
                    lat = sql.Identifier(lat),
                    lon = sql.Identifier(lon),
                    schema = sql.Identifier(GEOETL_DB["schema"]),
                    tbl_target = sql.Identifier(table_name_target))
                
                cur_2.execute(sqlUpdate,[grid, row[0], row[1]])
                conn.commit()

            except Exception as e:
                logger.error("latitud: "+str(row[0])+" longitud: "+ str(row[1])+" ERROR: "+ str(e))
                print("latitud: "+str(row[0])+" longitud: "+ str(row[1])+" ERROR: "+ str(e))

    conn.close()
    cur.close()
    cur_2.close()

    return [table_name_target]

def trans_TextToPoint(dicc):
    
    lat = dicc['lat']
    lon = dicc['lon']
    epsg = dicc['epsg']

    print(dicc)

    try:
        text_to_point = dicc['txt-to-point']
    except:
        text_to_point = 'txt-to-point'


    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    if text_to_point == 'txt-to-point':

        sqlDup = sql.SQL('CREATE TABLE {schema}.{tbl_target} AS (SELECT *, ST_SetSRID(ST_MakePoint({lon}::float, {lat}::float), {epsg}) AS wkb_geometry FROM {schema}.{tbl_source} );').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            tbl_source = sql.Identifier(table_name_source),
            lon = sql.Identifier(lon),
            lat = sql.Identifier(lat),
            epsg = sql.SQL(epsg)
        )
        cur.execute(sqlDup)
        conn.commit()

        sqlAlter = sql.SQL('ALTER TABLE {schema}.{table_name} ALTER COLUMN wkb_geometry TYPE Geometry(Point, {srid})').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            table_name = sql.Identifier(table_name_target),
            srid = sql.SQL(str(epsg))
        )

        cur.execute(sqlAlter)
        conn.commit()
    
    elif text_to_point == 'point-to-txt':
        sqlDup = sql.SQL('CREATE TABLE {schema}.{tbl_target} AS (SELECT *, ST_X(ST_CENTROID(wkb_geometry)) as _xlon, ST_Y(ST_CENTROID(wkb_geometry)) as _ylat FROM {schema}.{tbl_source} );').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            tbl_source = sql.Identifier(table_name_source)
        )
        cur.execute(sqlDup)
        conn.commit()
    
    return[table_name_target]

def input_Oracle(dicc):

    table_name = dicc['id']
    db = Connection.objects.get(name=dicc['db'])
    params = json.loads(db.connection_params)
    # Soportar tanto 'username' (ETL antiguo) como 'user' (Connection nuevo)
    username = params.get('username', params.get('user', ''))

    dsn = params['dsn'].split('/')
    conn_string_source = f"oracle+cx_oracle://{username}:{params['password']}@{dsn[0]}/?service_name={dsn[1]}"
    db_source = create_engine(conn_string_source)

    # SQL query
    sql = dicc['sql'] if dicc['checkbox'] == "true" else f"SELECT * FROM {dicc['owner-name']}.{dicc['table-name']}"

    # Conexión PostgreSQL
    conn_string_target = f"postgresql://{GEOETL_DB['user']}:{GEOETL_DB['password']}@{GEOETL_DB['host']}:{GEOETL_DB['port']}/{GEOETL_DB['database']}"
    db_target = create_engine(conn_string_target)

    # Obtener columnas para el DataFrame (minúsculas: coherente con get_schema_oracle)
    df_sample = pd.read_sql(f"SELECT * FROM ({sql}) WHERE ROWNUM = 1", con=db_source.connect())
    df_sample.columns = [str(c).lower() for c in df_sample.columns]
    columns = list(df_sample.columns)

    # Crear la tabla temporal vacía antes de los lotes. Con vistas anchas,
    # replace+append y method='multi' puede hacer INSERT sin que la tabla exista
    # (o superar el límite de 65535 parámetros de PostgreSQL).
    df_sample.head(0).to_sql(
        table_name,
        con=db_target,
        schema=GEOETL_DB['schema'],
        if_exists='replace',
        index=False,
    )

    # Conexión directa con Oracle
    conn_ora = cx_Oracle.connect(username, params['password'], params['dsn'])
    cursor = conn_ora.cursor()
    cursor.execute(sql)

    ncols = max(len(columns), 1)
    batch_size = max(1, min(1000, 30000 // ncols))
    rows_total = etl_progress.oracle_rows(username, params['password'], params['dsn'], sql)
    rows_read = 0

    while True:
        rows = cursor.fetchmany(batch_size)
        if not rows:
            break

        # Convertir a DataFrame
        df = pd.DataFrame(rows, columns=columns)

        # Procesar LOBs
        for col in df.select_dtypes(include=[object]).columns:
            df[col] = df[col].apply(lambda x: x.read().replace("\x00", "\uFFFD") if isinstance(x, cx_Oracle.LOB) else x)

        # Limpiar espacios iniciales solo en columnas tipo object
        df_obj = df.select_dtypes(['object'])

        try:
            df[df_obj.columns] = df_obj.apply(lambda x: x.str.lstrip(' '))
        except Exception as e:
            print("Error aplicando .str.lstrip(' ') a columnas tipo 'object'")
            print(f"Detalle del error: {e}")
            print("Columnas involucradas:", list(df_obj.columns))
            print("Tipos de datos detectados por columna:")
            print(df_obj.dtypes)
            pass

        df.to_sql(
            table_name,
            con=db_target,
            schema=GEOETL_DB['schema'],
            if_exists='append',
            index=False,
            method='multi',
        )
        rows_read += len(rows)
        etl_cancel.report(rows_read, rows_total)

    cursor.close()
    conn_ora.close()
    db_source.dispose()
    db_target.dispose()

    return [table_name]

def trans_WktGeom(dicc):
    
    attr = dicc['attr']
    epsg = dicc['epsg']
    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    if epsg =='':
        sqlDup = sql.SQL('create table {schema}.{tbl_target}  as (SELECT *, ST_GeomFromText({attr}) as wkb_geometry  FROM {schema}.{tbl_source});').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            attr = sql.Identifier(attr),
            tbl_source = sql.Identifier(table_name_source))

        cur.execute(sqlDup)
        conn.commit()
    else:
        sqlDup = sql.SQL('create table {schema}.{tbl_target}  as (SELECT *, ST_SetSRID ( ST_GeomFromText({attr}), {epsg} ) as wkb_geometry  FROM {schema}.{tbl_source});').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            attr = sql.Identifier(attr),
            epsg = sql.SQL(epsg),
            tbl_source = sql.Identifier(table_name_source))

        cur.execute(sqlDup)
        conn.commit()

        srid, type_geom = get_type_n_srid(table_name_target)

        sqlSet = sql.SQL('ALTER TABLE {schema}.{tbl_target}  ALTER COLUMN wkb_geometry TYPE geometry({type}, {epsg}) USING ST_SetSRID(wkb_geometry,{epsg});').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            type = sql.Identifier(type_geom),
            epsg = sql.SQL(epsg))
        
        cur.execute(sqlSet)
        conn.commit()

    sqlRemov = sql.SQL('ALTER TABLE {schema}.{tbl_target}  DROP COLUMN {attr}').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        attr = sql.Identifier(attr))

    cur.execute(sqlRemov)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]

    
def trans_SplitAttr(dicc):

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    attr = dicc['attr']
    _list = dicc['list']
    _split = dicc['split']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('create table {schema}.{tbl_target} as (select *, string_to_array({attr}, %s) as {list} from {schema}.{tbl_source});').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        attr = sql.Identifier(attr),
        list = sql.SQL(_list),
        tbl_source = sql.Identifier(table_name_source))
    
    cur.execute(sqlDup, [_split])
    conn.commit()

    sqlDropCol = sql.SQL('ALTER TABLE {schema}.{tbl_target} DROP COLUMN {attr}; ').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        attr = sql.Identifier(attr),
    )
    cur.execute(sqlDropCol)
    conn.commit()

    conn.close()
    cur.close()
    
    return [table_name_target]

def trans_ExplodeList(dicc):
    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    attr = dicc['attr']
    list_name = dicc['list']
    
    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlCreate = sql.SQL('CREATE TABLE {schema}.{tbl_target} as (SELECT * FROM {schema}.{tbl_source}); TRUNCATE TABLE {schema}.{tbl_target}').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        tbl_source = sql.Identifier(table_name_source))

    cur.execute(sqlCreate)
    conn.commit()

    sqlAdd = sql.SQL('ALTER TABLE {schema}.{tbl_target} ADD COLUMN "_id_temp" SERIAL, ADD COLUMN {attr} TEXT').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        attr = sql.Identifier(attr)
    )
    cur.execute(sqlAdd)
    conn.commit()

    sqlAdd = sql.SQL('ALTER TABLE {schema}.{tbl_source} ADD COLUMN "_id_temp" SERIAL;').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_source = sql.Identifier(table_name_source))
    cur.execute(sqlAdd)
    conn.commit()

    sqlSel = sql.SQL('SELECT {list}, _id_temp FROM {schema}.{tbl_source};').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        list = sql.Identifier(list_name),
        tbl_source = sql.Identifier(table_name_source))       
    
    cur.execute(sqlSel)
    
    for row in cur:
        cur2 = conn.cursor()
        try:
            _len = len(row[0])
        except:
            _len = 0
        for i in range (0, _len):
            sqlInsert = sql.SQL('INSERT INTO {schema}.{tbl_target}  SELECT *, %s FROM {schema}.{tbl_source} WHERE "_id_temp" = %s').format(
                schema = sql.Identifier(GEOETL_DB["schema"]),
                tbl_target = sql.Identifier(table_name_target),
                tbl_source = sql.Identifier(table_name_source))
                
            cur2.execute(sqlInsert,[row[0][i],row[1]])
            conn.commit()
        cur2.close()

    sqlDropCol = 'ALTER TABLE {schema}.{tbl_target}  DROP COLUMN _id_temp, DROP COLUMN {list}; '
    sqlDropCol += 'ALTER TABLE {schema}.{tbl_source} DROP COLUMN _id_temp; '
    cur.execute(sql.SQL(sqlDropCol).format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        tbl_source = sql.Identifier(table_name_source),
        list = sql.Identifier(list_name)
    ))
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]

def trans_Union(dicc):

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    groupby = dicc['group-by-attr']

    multi =dicc['multi']

    st_multi_start = ''
    st_multi_end = ''
    st_line_start = ''
    st_line_end = ''

    if multi == 'true':
        st_multi_start = 'ST_Multi('
        st_multi_end = ')'

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlIndex = sql.SQL('CREATE INDEX IF NOT EXISTS "{table_source}_wkb_geometry_geom_idx" on {schema}."{table_source}" USING gist (wkb_geometry);').format(
        table_source = sql.SQL(table_name_source),
        schema = sql.Identifier(GEOETL_DB["schema"]))
    
    cur.execute(sqlIndex)
    conn.commit()
    
    srid_prev, type_geom_prev = get_type_n_srid(table_name_source)
    
    if 'LINESTRING' in  type_geom_prev:
        st_line_start = 'ST_LineMerge('
        st_line_end = ')'

    if groupby == '-':
        sqlDup = sql.SQL('create table {schema}.{tbl_target} as (select ST_Union(wkb_geometry) as wkb_geometry from {schema}.{tbl_source});').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            tbl_source = sql.Identifier(table_name_source))

        cur.execute(sqlDup)
        conn.commit()
    else:
        sqlDup = sql.SQL('create table {schema}.{tbl_target} as (select {groupby}, {start} {lstart} ST_Union(wkb_geometry) {lend} {end} as wkb_geometry from {schema}.{tbl_source} GROUP BY {groupby});').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            tbl_source = sql.Identifier(table_name_source),
            groupby = sql.Identifier(groupby),
            start = sql.SQL(st_multi_start),
            end = sql.SQL(st_multi_end),
            lstart = sql.SQL(st_line_start),
            lend = sql.SQL(st_line_end))
        
        cur.execute(sqlDup)
        conn.commit()
        
    srid, type_geom = get_type_n_srid(table_name_source)

    if multi == 'true':
        
        if type_geom.startswith('MULTI'):
            pass
        else:
            type_geom = 'MULTI'+type_geom
            
    else:
        sqlTypeGeom_ = """SELECT SUBSTRING(ST_AsText(wkb_geometry) FROM 1 FOR POSITION('(' IN ST_AsText(wkb_geometry)) - 1)  AS geom_type
                        FROM {schema}.{tbl_target}
                        GROUP BY SUBSTRING(ST_AsText(wkb_geometry) FROM 1 FOR POSITION('(' IN ST_AsText(wkb_geometry)) - 1) """
        
        sqlTypeGeom = sql.SQL(sqlTypeGeom_).format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target))
        
        cur.execute(sqlTypeGeom)
        conn.commit()
        
        type_geom = 'GEOMETRY'
        
        count = 1
        
        for row in cur:
            print(row, count)
            if count == 1 and row[0] is not None:
                type_geom = row[0]
            elif count > 1:
                type_geom = 'GEOMETRY'
                break
            count+=1

    sqlAlter_ = 'ALTER TABLE {schema}.{tbl_target} ALTER COLUMN wkb_geometry TYPE geometry({type_geom},{epsg}) USING ST_SetSRID(wkb_geometry, {epsg})'
    sqlAlter = sql.SQL(sqlAlter_).format(
                schema = sql.Identifier(GEOETL_DB["schema"]),
                tbl_target = sql.Identifier(table_name_target),
                type_geom = sql.SQL(type_geom),
                epsg = sql.SQL(str(srid)))
        
    cur.execute(sqlAlter)
    conn.commit()

    return [table_name_target]

def input_Indenova(dicc):

    api  = Connection.objects.get(name = dicc['api'])

    params = json.loads(api.connection_params)
    
    # Asegurar que el dominio tenga https://
    domain = params['domain'].strip()
    if domain and not domain.startswith(('http://', 'https://')):
        domain = 'https://' + domain
    domain = domain.rstrip('/')
    
    api_key = params['api-key']
    client_id = params['client-id']
    secret = params['secret']

    auth = (client_id+':'+secret).encode()

    table_name = dicc['id']

    if dicc['checkbox-init'] == "true":
        today = date.today()
        init_date = today.strftime("%d/%m/%Y")
    else:
        in_d_list = dicc['init-date'].split('-')
        init_date = in_d_list[2]+'/'+in_d_list[1]+'/'+in_d_list[0]
    
    if dicc['date-indenova'] == "check-init-end-date":
        if dicc['checkbox-end'] == "true":
            today = date.today()
            end_date = today.strftime("%d/%m/%Y")
        else:
            end_d_list = dicc['end-date'].split('-')
            end_date = end_d_list[2]+'/'+end_d_list[1]+'/'+end_d_list[0]

    proced_list = dicc['proced-list']

    schema = dicc['schema']

    url_auth = domain + "/api/rest/security/v1/authentication/authenticate"
    headers_auth = {'esigna-auth-api-key': api_key, 'Authorization': "Basic ".encode()+ base64.b64encode(auth) }
    r_auth = requests.get(url_auth, headers = headers_auth)
    token = r_auth.content

    conn_string = 'postgresql://'+GEOETL_DB['user']+':'+GEOETL_DB['password']+'@'+GEOETL_DB['host']+':'+GEOETL_DB['port']+'/'+GEOETL_DB['database']
    db = create_engine(conn_string)
    conn = db.connect()

    first = True

    for i in proced_list:
        if i != 'all':
            if dicc['date-indenova'] == "check-init-end-date":

                url_date = domain + '/api/rest/bpm/v1/search/' + i + '/getExpsByTramAndDates?dateIni=' + init_date + '&dateEnd=' + end_date
            else:
                url_date = domain + "/api/rest/bpm/v1/search/" + i + "/getOpenExpsByTramAndDateIni?dateIni=" + init_date

            headers_token = {'esigna-auth-api-key': api_key, "Authorization": "Bearer "+token.decode()}
            r_date = requests.get(url_date, headers = headers_token)

            print(r_date)

            if r_date.status_code == 200:
                for j in json.loads(r_date.content.decode('utf8')):
                    numExp = j['numExp']
            
                    url_cad = domain + '/api/rest/bpm/v1/search/getDataFileByNumber?numExp=' + numExp + '&listMetadata=adirefcatt'
                    r_cad = requests.get(url_cad, headers = headers_token)
                    
                    expedient = json.loads(r_cad.content.decode('utf-8'))
                    
                    exp_copy = expedient.copy()

                    for key in expedient.keys():
                        if isinstance(expedient[key], list):
                            del exp_copy[key]
                            if key != 'metadata':
                                for k in expedient[key]:
                                    exp_copy.update(k)
                            else:
                                for k in expedient[key]:
                                    exp_copy[k['varName']] = k['varValue']
                        
                    list_keys = list(exp_copy.keys())

                    list_keys_low = [x.lower() for x in list_keys]
                    
                    for attr in schema:
                        if attr not in list_keys_low and attr != 'adirefcatt':
                            exp_copy[attr] =''
                        elif attr not in list_keys_low and attr == 'adirefcatt':
                            exp_copy[attr] ='00000000000000000000'

                    if domain.startswith('https://empleadopublico.alzira.es'):

                        exp_copy['url'] = domain + "/?externAccess=73ac4c3b-3ede-4436-a66a-75037ef96b4a&urlredirect=accesoexp.do?formAction=openexp&idexp="+str(exp_copy["idExp"])

                    elif domain.startswith('https://preempleadopublico.alzira.es'):
                        
                        exp_copy['url'] = domain + "/?externAccess=ce54d05d-e01b-c4c7-707a-ecd7289736ab&urlredirect=accesoexp.do?formAction=openexp&idexp="+str(exp_copy["idExp"])
                        
                    exp_copy_low = {x.lower(): v for x, v in exp_copy.items()}

                    df = pd.json_normalize(exp_copy_low)

                    df = df[schema]
                    df_obj = df.select_dtypes(['object'])
                    df[df_obj.columns] = df_obj.apply(lambda x: x.str.lstrip(' '))

                    if first:
                        df.to_sql(table_name, con=conn, schema= GEOETL_DB['schema'], if_exists='replace', index=False)
                        first = False
                    else:
                        df.to_sql(table_name, con=conn, schema= GEOETL_DB['schema'], if_exists='append', index=False)

    return[table_name]


def input_Postgis(dicc):

    table_name_target= dicc['id'].replace('-','_')

    db  = Connection.objects.get(name = dicc['db'])

    params = json.loads(db.connection_params)

    esq = dicc['schema-name']
    tab = dicc['tablename']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    inSame = isInSamedb(params)
    
    if inSame:

        if dicc['checkbox'] == 'true':
            where_clause = 'WHERE ' + dicc['clause']
        else:
            where_clause = ''
    
        sqlCreate = sql.SQL('create table {sch_target}.{tbl_target} as (select * from {sch_source}.{tbl_source} {where_clause})').format(
            sch_target = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            sch_source = sql.Identifier(esq),
            tbl_source = sql.Identifier(tab),
            where_clause = sql.SQL(where_clause))
        
        cur.execute(sqlCreate)
        conn.commit()

        sqlDatetype = 'SELECT column_name, data_type from information_schema.columns '
        sqlDatetype += "where table_schema = %s and table_name = %s "

        cur.execute(sql.SQL(sqlDatetype).format(),[GEOETL_DB["schema"], table_name_target])
        conn.commit()

        for row in cur:
            if  row[1] == 'USER-DEFINED' or row[1] == 'geometry':
                if 'wkb_geometry' == row[0]:
                    pass
                else:
                    sqlAlter = sql.SQL('ALTER TABLE {sch_target}.{tbl_target} RENAME COLUMN {attr} TO "wkb_geometry"').format(
                        sch_target = sql.Identifier(GEOETL_DB["schema"]),
                        tbl_target = sql.Identifier(table_name_target),
                        attr = sql.Identifier(row[0])                      
                    )

                    cur.execute(sqlAlter)
                    conn.commit()
                break
                
        conn.close()
        cur.close()

    #Create en diferente servidor o bbdd
    else:

        conn_2 = psycopg2.connect(user = params["user"], password = params["passwd"], host = params["host"], port = params["port"], database = params["database"])
        cur_2 = conn_2.cursor()
    
        sqlDatetype = 'SELECT column_name, data_type from information_schema.columns '
        sqlDatetype += "where table_schema = %s and table_name = %s "

        cur_2.execute(sql.SQL(sqlDatetype).format(),[esq, tab])
        conn_2.commit()

        geometry = ''
        for r in cur_2:
            if  r[1] == 'USER-DEFINED' or r[1] == 'geometry':
                geometry = r[0]
                break
        type_geom = ''
        
        if geometry != '':

            srid, type_geom = get_type_n_srid(tab, esq, geometry, params)


        if dicc['checkbox'] == 'true':
            where_clause = 'WHERE ' + dicc['clause']
            _sql = sql.SQL('select * from {sch_source}.{tbl_source} {where_clause}').format(
                sch_source = sql.Identifier(esq),
                tbl_source = sql.Identifier(tab),
                where_clause = sql.SQL(where_clause))
        else:
            where_clause = ''

        _conn_source = gdaltools.PgConnectionString(user = params["user"], password = params["passwd"], host = params["host"], port = params["port"], dbname = params["database"],  schema=esq)
        _conn_target = gdaltools.PgConnectionString(host=GEOETL_DB["host"], port=GEOETL_DB["port"], dbname=GEOETL_DB["database"], schema=GEOETL_DB["schema"], user=GEOETL_DB["user"], password=GEOETL_DB["password"])

        _ogr = gdaltools.ogr2ogr()

        _ogr.set_input(_conn_source, table_name=tab)
        
        _ogr.set_output(_conn_target, table_name=table_name_target)
        _ogr.set_output_mode(layer_mode=_ogr.MODE_DS_CREATE_OR_UPDATE, data_source_mode=_ogr.MODE_DS_UPDATE)

        _ogr.layer_creation_options = {
            "LAUNDER": "YES",
            "precision": "NO"
        }
        _ogr.config_options = {
            "OGR_TRUNCATE": "NO"
        }
        _ogr.set_dim("2")


        if dicc['checkbox'] == 'true':

            _ogr.set_sql(_sql.as_string(conn))

        _ogr.geom_type = type_geom

        _ogr.execute()

        conn_2.close()
        cur_2.close()

        sqlDatetype = 'SELECT column_name, data_type from information_schema.columns '
        sqlDatetype += "where table_schema = %s and table_name = %s "

        cur.execute(sql.SQL(sqlDatetype).format(),[GEOETL_DB["schema"], table_name_target])
        conn.commit()

        for row in cur:
            if  row[1] == 'USER-DEFINED' or row[1] == 'geometry':
                if 'wkb_geometry' == row[0]:
                    pass
                else:
                    sqlAlter = sql.SQL('ALTER TABLE {sch_target}.{tbl_target} RENAME COLUMN {attr} TO "wkb_geometry"').format(
                        sch_target = sql.Identifier(GEOETL_DB["schema"]),
                        tbl_target = sql.Identifier(table_name_target),
                        attr = sql.Identifier(row[0])                      
                    )

                    cur.execute(sqlAlter)
                    conn.commit()
                break
        
        conn.close()
        cur.close()



    return [table_name_target]

def trans_CompareRows(dicc):

    attr = dicc['attr']

    table_name_source_0 = dicc['data'][0]
    table_name_source_1 = dicc['data'][1]

    table_name_target_equals = dicc['id']+'_0'
    table_name_target_news = dicc['id']+'_1'
    table_name_target_changes = dicc['id']+'_2'
    table_name_target_1_not_used = dicc['id']+'_3'

    output = [table_name_target_equals, table_name_target_news,table_name_target_changes, table_name_target_1_not_used]

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    for out in output:
        sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
            sql.Identifier(GEOETL_DB["schema"]),
            sql.Identifier(out))
        cur.execute(sqlDrop)
        conn.commit()

    sqlEquals = sql.SQL('CREATE TABLE {schema}.{tbl_target_equals} as (SELECT * FROM {schema}.{tbl_source}); TRUNCATE TABLE {schema}.{tbl_target_equals}').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target_equals = sql.Identifier(table_name_target_equals),
            tbl_source = sql.Identifier(table_name_source_0))
    
    cur.execute(sqlEquals)
    conn.commit()

    sqlNew = sql.SQL('create table {schema}.{tbl_target_news} as (select A0.* from {schema}.{tbl_source_0} AS A0 LEFT OUTER JOIN {schema}.{tbl_source_1} AS A1 ON A0.{attr} = A1.{attr} WHERE A1.{attr} IS NULL );').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target_news = sql.Identifier(table_name_target_news),
            tbl_source_0 = sql.Identifier(table_name_source_0),
            tbl_source_1 = sql.Identifier(table_name_source_1),
            attr = sql.Identifier(attr))

    cur.execute(sqlNew)
    conn.commit()

    sqlNotJoin2 = sql.SQL('create table {schema}.{tbl_target_1_not_used} as (select A1.* from {schema}.{tbl_source_0} AS A0 RIGHT OUTER JOIN {schema}.{tbl_source_1} AS A1 ON A0.{attr} = A1.{attr} WHERE A0.{attr} IS NULL );').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target_1_not_used = sql.Identifier(table_name_target_1_not_used),
            tbl_source_0 = sql.Identifier(table_name_source_0),
            tbl_source_1 = sql.Identifier(table_name_source_1),
            attr = sql.Identifier(attr))

    cur.execute(sqlNotJoin2)
    conn.commit()

    sqlChanges = sql.SQL('CREATE TABLE {schema}.{tbl_target_changes} as (SELECT * FROM {schema}.{tbl_source_0}); TRUNCATE TABLE {schema}.{tbl_target_changes}').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target_changes = sql.Identifier(table_name_target_changes),
            tbl_source_0 = sql.Identifier(table_name_source_0))

    cur.execute(sqlChanges)
    conn.commit()

    sqlSelect0 = sql.SQL('SELECT {attr}, * FROM {schema}.{tbl_source_0}').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_source_0 = sql.Identifier(table_name_source_0),
            attr = sql.Identifier(attr))

    cur.execute(sqlSelect0)
    
    for row in cur:
        cur2 = conn.cursor()
        sqlSelect1 = sql.SQL('SELECT {attr}, * FROM {schema}.{tbl_source_1} WHERE {attr} = %s ').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_source_1 = sql.Identifier(table_name_source_1),
            attr = sql.Identifier(attr))

        cur2.execute(sqlSelect1,[row[0]])
        
        for row2 in cur2:
            if row == row2:
                sqlInsert = sql.SQL('INSERT INTO {schema}.{tbl_target_equals} SELECT * FROM {schema}.{tbl_source_0} WHERE {attr} = %s ').format(
                    schema = sql.Identifier(GEOETL_DB["schema"]),
                    tbl_target_equals = sql.Identifier(table_name_target_equals),
                    tbl_source_0 = sql.Identifier(table_name_source_0),
                    attr = sql.Identifier(attr))
                    
                cur2.execute(sqlInsert,[row[0]])
                conn.commit()
            else:
                sqlInsert = sql.SQL('INSERT INTO {schema}.{tbl_target_changes} SELECT * FROM {schema}.{tbl_source_0} WHERE {attr} = %s ').format(
                    schema = sql.Identifier(GEOETL_DB["schema"]),
                    tbl_target_changes = sql.Identifier(table_name_target_changes),
                    tbl_source_0 = sql.Identifier(table_name_source_0),
                    attr = sql.Identifier(attr))

                cur2.execute(sqlInsert,[row[0]])
                conn.commit()
            break
            
    conn.close()
    cur.close()

    return output


def trans_FilterGeom(dicc):
    table_name_source = dicc['data'][0]
    table_name_target_points = dicc['id']+'_0'
    table_name_target_multipoints = dicc['id']+'_1'
    table_name_target_lines = dicc['id']+'_2'
    table_name_target_multilines = dicc['id']+'_3'
    table_name_target_polygons = dicc['id']+'_4'
    table_name_target_multipolygons = dicc['id']+'_5'

    output = [table_name_target_points, table_name_target_multipoints, table_name_target_lines, table_name_target_multilines, table_name_target_polygons, table_name_target_multipolygons]
    
    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    for out in output:

        sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
            sql.Identifier(GEOETL_DB["schema"]),
            sql.Identifier(out))

        cur.execute(sqlDrop)
        conn.commit()

    typeGeom = ['POINT%', 'MULTIPOINT%', 'LINESTRING%', 'MULTILINESTRING%', 'POLYGON%', 'MULTIPOLYGON%']

    for i in range (0, len(typeGeom)):
        
        sqlDup = sql.SQL('create table {schema}.{tbl_target} as (select * from {schema}.{tbl_source} WHERE ST_ASTEXT(wkb_geometry) LIKE %s );').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(output[i]),
            tbl_source = sql.Identifier(table_name_source)
        )
        cur.execute(sqlDup,[typeGeom[i]])
        conn.commit()

        srid, tg = get_type_n_srid(table_name_source)

        sqlAlter_ = 'ALTER TABLE {schema}.{tbl_target} ALTER COLUMN wkb_geometry TYPE geometry({type_geom},{epsg}) USING ST_SetSRID(wkb_geometry, {epsg})'
        sqlAlter = sql.SQL(sqlAlter_).format(
                    schema = sql.Identifier(GEOETL_DB["schema"]),
                    tbl_target = sql.Identifier(output[i]),
                    type_geom = sql.SQL(typeGeom[i][:-1]),
                    epsg = sql.SQL(str(srid)))
        
        cur.execute(sqlAlter)
        conn.commit()

    conn.close()
    cur.close()

    return output

def trans_CalcArea(dicc):
    
    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    attr = dicc['attr']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('create table {schema}.{tbl_target} as (select *, ST_Area(wkb_geometry) as {attr}  from {schema}.{tbl_source} );').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            tbl_source = sql.Identifier(table_name_source),
            attr = sql.Identifier(attr))
            
    cur.execute(sqlDup)
    conn.commit()

    conn.close()
    cur.close()

    return[table_name_target]

def trans_CurrentDate(dicc):
    
    attr = dicc['attr']

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('create table {schema}.{tbl_target} as (select * from {schema}.{tbl_source})').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        tbl_source = sql.Identifier(table_name_source)
    )
    cur.execute(sqlDup)
    conn.commit()

    if dicc.get('checkbox', '') == 'true':
        sqlAdd = sql.SQL('ALTER TABLE {schema}.{tbl_target} ADD COLUMN {attr} TIMESTAMP; UPDATE {schema}.{tbl_target} SET {attr} = CURRENT_TIMESTAMP;').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            attr = sql.Identifier(attr)
        )
    else:

        sqlAdd = sql.SQL('ALTER TABLE {schema}.{tbl_target} ADD COLUMN {attr} DATE; UPDATE {schema}.{tbl_target} SET {attr} = CURRENT_DATE;').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            attr = sql.Identifier(attr)
        )
    cur.execute(sqlAdd)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]

def trans_ExplodeGeom(dicc):
    
    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('create table {schema}.{tbl_target} as (select *, (st_dump(wkb_geometry)).geom from {schema}.{tbl_source});').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        tbl_source = sql.Identifier(table_name_source)
    )
    cur.execute(sqlDup)
    conn.commit()

    sqlDropCol = sql.SQL('ALTER TABLE {schema}.{tbl_target} DROP COLUMN wkb_geometry;').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target)
    )
    cur.execute(sqlDropCol)
    conn.commit()

    sqlRename = sql.SQL('ALTER TABLE {schema}.{tbl_target} RENAME COLUMN geom TO wkb_geometry;').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target)
    )
    cur.execute(sqlRename)
    conn.commit()
    
    srid, type_geom = get_type_n_srid(table_name_source)
    
    sqlTypeGeom_ = """SELECT SUBSTRING(ST_AsText(wkb_geometry) FROM 1 FOR POSITION('(' IN ST_AsText(wkb_geometry)) - 1)  AS geom_type
                    FROM {schema}.{tbl_target}
                    GROUP BY SUBSTRING(ST_AsText(wkb_geometry) FROM 1 FOR POSITION('(' IN ST_AsText(wkb_geometry)) - 1) """
    
    sqlTypeGeom = sql.SQL(sqlTypeGeom_).format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target))
    
    cur.execute(sqlTypeGeom)
    conn.commit()
    
    type_geom = 'GEOMETRY'
    
    count = 1
    
    for row in cur:
        if count == 1 and row[0] is not None:
            type_geom = row[0]
        elif count > 1:
            type_geom = 'GEOMETRY'
            break
        count+=1
            

    sqlAlter = sql.SQL('ALTER TABLE {schema}.{table_name} ALTER COLUMN wkb_geometry TYPE Geometry({type_geom}, {srid})').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_name = sql.Identifier(table_name_target),
        type_geom = sql.SQL(type_geom),
        srid = sql.SQL(str(srid))
    )

    cur.execute(sqlAlter)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]


def get_type_n_srid(table_name, schema = GEOETL_DB["schema"], geom = 'wkb_geometry', params = None):

    if not params:

        conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    else:
        conn = psycopg2.connect(user = params["user"], password = params["passwd"], host = params["host"], port = params["port"], database = params["database"])

    
    cur = conn.cursor()
    sqlTypeGeom = sql.SQL("SELECT type, srid FROM geometry_columns WHERE f_table_schema = %s AND f_table_name = %s and f_geometry_column = %s").format()
    cur.execute(sqlTypeGeom, [schema, table_name, geom])
    conn.commit()

    type_geom = ''
    srid = 0
    for row in cur:
        type_geom = row[0]
        srid = row[1]

    conn.close()
    cur.close()

    print(srid, type_geom)

    return srid, type_geom

def merge_tables(_list):
    
    table_name_source = _list[-1]
    table_name_target = _list[-2]

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    # pd.read_sql requires a string (or SQLAlchemy); do not pass psycopg2.sql.Composable
    sql_cols = (
        'SELECT column_name FROM information_schema.columns '
        'WHERE table_schema = %s AND table_name = %s '
        'ORDER BY ordinal_position'
    )
    cur.execute(sql_cols, [GEOETL_DB['schema'], table_name_target])
    attr_target_list = [row[0] for row in cur.fetchall()]
    cur.execute(sql_cols, [GEOETL_DB['schema'], table_name_source])
    attr_source_list = [row[0] for row in cur.fetchall()]
    
    attr_select = deepcopy(attr_target_list)

    for attr in attr_source_list:
        if attr not in attr_select:
            attr_select.append(attr)

    attr_select_target =[]
    attr_select_source =[]

    attr_select_par =''

    for attr in attr_select:

        attr_select_par += '{}, '        

        if attr in attr_target_list:
            attr_select_target.append(sql.Identifier(attr))
        else:
            attr_select_target.append(sql.SQL('NULL AS {}').format(sql.Identifier(attr)))

        if attr in attr_source_list:
            attr_select_source.append(sql.Identifier(attr))
        else:
            attr_select_source.append(sql.SQL('NULL AS {}').format(sql.Identifier(attr)))

    table_name = table_name_source[15:]+';'+table_name_target[15:]

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name))
    cur.execute(sqlDrop)
    conn.commit()

    sql_ = 'create table {schema}.{tbl_name} as (select '+ attr_select_par[:-2] +' FROM {schema}.{tbl_target} UNION'
    sql_ += ' select '+ attr_select_par[:-2] +' FROM {schema}.{tbl_source})'
    
    sqlDup = sql.SQL(sql_).format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_name = sql.Identifier(table_name[:60]),
        *[ex for ex in attr_select_target],
        tbl_target = sql.Identifier(table_name_target),
        *[ex for ex in attr_select_source],
        tbl_source = sql.Identifier(table_name_source)
    )

    cur.execute(sqlDup)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name[:60]]

def trans_ConcatAttr(dicc):

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    separator = dicc['separator']

    new_attr = dicc['new-attr']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = 'CREATE TABLE {schema}.{tbl_target} as (select *, concat_ws(%s, '

    for at in dicc['attr']:
        sqlDup += '{}, '

    sqlDup = sqlDup[:-2]+') as {new_attr} from {schema}.{tbl_source});'
    
    sqlDup_ = sql.SQL(sqlDup).format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        tbl_source = sql.Identifier(table_name_source),
        *[sql.Identifier(attr) for attr in dicc['attr']],
        new_attr = sql.Identifier(new_attr)
    )
    
    cur.execute(sqlDup_,[separator])
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]

def trans_Intersection(dicc):

    table_name_source_0 = dicc['data'][0]

    table_name_target = dicc['id']

    merge = dicc.get('merge', '')

    self_int = dicc.get('self-intersect', '')

    schemas = dicc['schema']

    schema = ''
    attrs =[]

    if merge == 'true':
    
        for name in schemas[0]:
            if name in schemas[1]:
                schemas[1].remove(name)
        
        for attr in schemas[0]:
            schema += 'A0.{},'
            attrs.append(attr)

        for attr in schemas[1]:
            schema += 'A1.{},'
            attrs.append(attr)

    else:
        for attr in schemas[0]:
            schema += 'A0.{},'
            attrs.append(attr)

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()


    sqlIndex1 = sql.SQL('CREATE INDEX IF NOT EXISTS "{table_source_0}_wkb_geometry_geom_idx" on {schema}."{table_source_0}" USING gist (wkb_geometry);').format(
        table_source_0 = sql.SQL(table_name_source_0),
        schema = sql.Identifier(GEOETL_DB["schema"]))
    
    cur.execute(sqlIndex1)
    conn.commit()

    if self_int == '':

        table_name_source_1 = dicc['data'][1]

        sqlIndex2 = sql.SQL('CREATE INDEX IF NOT EXISTS "{table_source_1}_wkb_geometry_geom_idx" on {schema}."{table_source_1}" USING gist (wkb_geometry);').format(
            table_source_1 = sql.SQL(table_name_source_1),
            schema = sql.Identifier(GEOETL_DB["schema"]))
        
        cur.execute(sqlIndex2)
        conn.commit()

        sqlInter = 'create table {schema}.{table_target} as (select '+ schema[:-1] + ', st_intersection( st_makevalid(A0.wkb_geometry), st_makevalid(A1.wkb_geometry)) as wkb_geometry from '
        sqlInter += '{schema}.{table_source_0} AS A0, {schema}.{table_source_1}  AS A1 '
        sqlInter += 'WHERE st_intersects(st_makevalid(A0.wkb_geometry), st_makevalid(A1.wkb_geometry)) = true)'

    
        sql_ = sql.SQL(sqlInter).format(
            schema =  sql.Identifier(GEOETL_DB["schema"]),
            table_target = sql.Identifier(table_name_target),
            *[sql.Identifier(field) for field in attrs],
            table_source_0 = sql.Identifier(table_name_source_0),
            table_source_1 = sql.Identifier(table_name_source_1)
        )

        cur.execute(sql_)
        conn.commit()
    else:
        sqlAdd = sql.SQL('ALTER TABLE {schema}.{table_source} ADD COLUMN "_id_temp" SERIAL').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            table_source = sql.Identifier(table_name_source_0))
        
        cur.execute(sqlAdd)
        conn.commit()


        sqlInter = 'create table {schema}.{table_target} as (select '+ schema[:-1] + ', A0._id_temp, A1._id_temp AS _id_temp_2, st_intersection( st_makevalid(A0.wkb_geometry), st_makevalid(A1.wkb_geometry)) as wkb_geometry from '
        sqlInter += '{schema}.{table_source_0} AS A0, {schema}.{table_source_0}  AS A1 '
        sqlInter += 'WHERE st_intersects(st_makevalid(A0.wkb_geometry), st_makevalid(A1.wkb_geometry)) = true AND A0._id_temp < A1._id_temp)'

        sql_ = sql.SQL(sqlInter).format(
            schema =  sql.Identifier(GEOETL_DB["schema"]),
            table_target = sql.Identifier(table_name_target),
            *[sql.Identifier(field) for field in attrs],
            table_source_0 = sql.Identifier(table_name_source_0),
        )

        cur.execute(sql_)
        conn.commit()

        sqlDropCol = sql.SQL('ALTER TABLE {schema}.{tbl_target} DROP COLUMN _id_temp, DROP COLUMN _id_temp_2;').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target))

        cur.execute(sqlDropCol)
        conn.commit()

    sources = [table_name_source_0] if self_int != '' else [table_name_source_0, table_name_source_1]
    _type_overlay_output(cur, conn, table_name_target, sources)

    conn.close()
    cur.close()

    return [table_name_target]


_GEOM_DIMENSION = {'POINT': 1, 'LINESTRING': 2, 'POLYGON': 3}
_MULTI_BY_DIMENSION = {1: 'MultiPoint', 2: 'MultiLineString', 3: 'MultiPolygon'}


def _source_srid_and_dimension(cur, table_name):
    srid, type_geom = get_type_n_srid(table_name)
    dimension = _GEOM_DIMENSION.get(str(type_geom or '').upper().replace('MULTI', ''))
    if not srid or not dimension:
        cur.execute(sql.SQL('SELECT ST_SRID(wkb_geometry), ST_Dimension(wkb_geometry) FROM {schema}.{tbl} '
                            'WHERE wkb_geometry IS NOT NULL AND NOT ST_IsEmpty(wkb_geometry) LIMIT 1').format(
            schema=sql.Identifier(GEOETL_DB["schema"]), tbl=sql.Identifier(table_name)))
        row = cur.fetchone()
        if row:
            srid = srid or row[0]
            dimension = dimension or (row[1] + 1 if row[1] is not None else None)
    return srid or 0, dimension


def _type_overlay_output(cur, conn, table_name_target, sources):
    """La salida de un CREATE TABLE AS con ST_Intersection queda como geometry genérica (sin tipo ni EPSG)
    y puede mezclar tipos: se deja solo la dimensión del resultado, en Multi, con el EPSG de la entrada.
    Si la entrada no tiene EPSG conocido no se asigna ninguno."""
    found = [_source_srid_and_dimension(cur, name) for name in sources]
    dims = [dim for _, dim in found if dim]
    srids = [srid for srid, _ in found if srid]
    if not dims:
        return
    dimension = min(dims)
    srid = srids[0] if srids else 0
    target = sql.SQL('{}.{}').format(sql.Identifier(GEOETL_DB["schema"]), sql.Identifier(table_name_target))

    cur.execute(sql.SQL('UPDATE {target} SET wkb_geometry = ST_Multi(ST_CollectionExtract(wkb_geometry, %s))').format(
        target=target), [dimension])
    cur.execute(sql.SQL('DELETE FROM {target} WHERE wkb_geometry IS NULL OR ST_IsEmpty(wkb_geometry)').format(
        target=target))
    geom_type = _MULTI_BY_DIMENSION[dimension]
    if srid:
        cur.execute(sql.SQL('ALTER TABLE {target} ALTER COLUMN wkb_geometry TYPE geometry({kind}, {srid}) '
                            'USING ST_SetSRID(wkb_geometry, {srid})').format(
            target=target, kind=sql.SQL(geom_type), srid=sql.Literal(int(srid))))
    else:
        cur.execute(sql.SQL('ALTER TABLE {target} ALTER COLUMN wkb_geometry TYPE geometry({kind})').format(
            target=target, kind=sql.SQL(geom_type)))
    conn.commit()


def trans_FilterDupli(dicc):

    attr = dicc['attr']

    table_name_source = dicc['data'][0]
    table_name_target_unique = dicc['id']+'_0'
    table_name_target_dupli = dicc['id']+'_1'

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target_unique))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDrop2 = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target_dupli))
    cur.execute(sqlDrop2)
    conn.commit()

    sqlAdd = sql.SQL('ALTER TABLE {schema}.{table_source} ADD COLUMN "_id_temp" SERIAL').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_source = sql.Identifier(table_name_source))
    
    cur.execute(sqlAdd)
    conn.commit()

    if len(attr) != 0:
        attrs = '('
        
        for a in attr:
            attrs += '{}, '
        attrs = attrs[:-2]+')'
        
        sqlUn = sql.SQL('create table {schema}.{table_unique} as (SELECT DISTINCT ON '+attrs+'* from {schema}.{table_source});').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            table_unique = sql.Identifier(table_name_target_unique),
            *[sql.Identifier(field) for field in attr],
            table_source = sql.Identifier(table_name_source))
          
        cur.execute(sqlUn)
        conn.commit()
    else:
        sqlUn = sql.SQL('create table {schema}.{table_unique} as (SELECT DISTINCT * from {schema}.{table_source});').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            table_unique = sql.Identifier(table_name_target_unique),
            table_source = sql.Identifier(table_name_source))
        cur.execute(sqlUn)
        conn.commit()
    
    sqlDup = 'create table {schema}.{table_dup}  as '
    sqlDup += '( SELECT * FROM {schema}.{table_source} as A0 WHERE A0._id_temp NOT IN '
    sqlDup += '( SELECT _id_temp FROM {schema}.{table_unique} ))'
    cur.execute(sql.SQL(sqlDup).format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_dup = sql.Identifier(table_name_target_dupli),
        table_source = sql.Identifier(table_name_source),
        table_unique = sql.Identifier(table_name_target_unique)
    ))
    conn.commit()

    sqlDrop3 = 'ALTER TABLE {schema}.{table_source} DROP COLUMN _id_temp; '
    sqlDrop3 += 'ALTER TABLE {schema}.{table_unique} DROP COLUMN _id_temp; '
    sqlDrop3 += 'ALTER TABLE {schema}.{table_dup} DROP COLUMN _id_temp; '

    cur.execute(sql.SQL(sqlDrop3).format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_dup = sql.Identifier(table_name_target_dupli),
        table_source = sql.Identifier(table_name_source),
        table_unique = sql.Identifier(table_name_target_unique)
    ))
    conn.commit()

    conn.close()
    cur.close()          

    return [table_name_target_unique, table_name_target_dupli]

_PAD_RIGHT_WORDS = ('right', 'derecha', 'dreta', 'direita', 'droite', 'rechts', 'eskuina', 'eskuinaldea')


def trans_PadAttr(dicc):

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    # «Right»/«Left»; los flujos guardados antes llevan el texto traducido del desplegable
    if str(dicc.get('side-option', 'Right')).strip().lower() in _PAD_RIGHT_WORDS:
        side = 'rpad'
    else:
        side = 'lpad'

    sqlDup = sql.SQL('CREATE TABLE {schema}.{table_target} as (select *, {side}('+'CAST({attr} AS TEXT), %s, %s) from {schema}.{table_source});').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        side = sql.SQL(side),
        attr = sql.Identifier(dicc['attr']),
        table_source = sql.Identifier(table_name_source)
    )
    
    cur.execute(sqlDup,[dicc['length'], dicc['string']])
    conn.commit()

    sqlRemov = sql.SQL('ALTER TABLE {schema}.{table_target} DROP COLUMN {attr}').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        attr = sql.Identifier(dicc['attr'])
    )
    cur.execute(sqlRemov)
    conn.commit()

    sqlRename = sql.SQL('ALTER TABLE {schema}.{table_target} RENAME COLUMN {side} TO {attr};').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        side = sql.Identifier(side),
        attr = sql.Identifier(dicc['attr'])
    )
    cur.execute(sqlRename)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]

def trans_ExecuteSQL(dicc):

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']
    
    db  = Connection.objects.get(name = dicc['db'])

    params = json.loads(db.connection_params)

    query = dicc['query']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()
    cur_3 = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('CREATE TABLE {schema}.{table_target} AS (SELECT * FROM {schema}.{table_source} );').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        table_source = sql.Identifier(table_name_source)
    )
    cur.execute(sqlDup)
    conn.commit()

    if db.type in ('PostgreSQL', 'PostGIS'):

        esq = dicc['schema-name']
        table_name = dicc['tablename']

        conn_2 = psycopg2.connect(user = params["user"], password = params["passwd"], host = params["host"], port = params["port"], database = params["database"])
        cur_2 = conn_2.cursor()

        sqlDatetype = 'SELECT column_name, data_type from information_schema.columns '
        sqlDatetype += "where table_schema = %s and table_name = %s"

        cur_2.execute(sql.SQL(sqlDatetype),[esq, table_name])
        conn_2.commit()

        attr_query = re.search('SELECT(.*)FROM', dicc['query'])
        attr_query = attr_query.group(1).replace(' ', '')
        list_attr_query = attr_query.split(',')

    elif db.type == 'Oracle':
        conn_2 = cx_Oracle.connect(
            params['username'],
            params['password'],
            params['dsn']
        )

        c = conn_2.cursor()

        sql_ = 'SELECT '

        attr_query = re.search('SELECT(.*)FROM', dicc['query'])
        attr_query = attr_query.group(1).replace(' ', '')
        list_attr_query = attr_query.split(',')

        for a in list_attr_query:
            sql_ = sql_ + 'DUMP('+a+'),'

        from_query = re.search('FROM(.*)WHERE', dicc['query'])
        from_query = from_query.group(1)

        sql_ = sql_[:-1]+' FROM '+from_query
        
        c.execute(sql_)

        cur_2 = []

        null = True
        first = True

        for row in c:
            
            if null:
                null = False
                for i in range (0, len(list_attr_query)):
                    
                    if first:
                    
                        typ = row[i].split(' ')[0]

                        if typ == 'Typ=1':

                            cur_2.insert(i, [list_attr_query[i], 'VARCHAR'])
                        elif typ == 'Typ=2':

                            cur_2.insert(i, [list_attr_query[i], 'INTEGER'])

                        elif typ == 'Typ=12':
                            cur_2.insert(i, [list_attr_query[i], 'DATE'])

                        else:
                            cur_2.insert(i, [list_attr_query[i], 'NULL'])
                            null = True

                    elif cur_2[i][1] == 'NULL':
                        
                        typ = row[i].split(' ')[0]

                        if typ == 'Typ=1':

                            cur_2[i] = [list_attr_query[i], 'VARCHAR']
                        elif typ == 'Typ=2':

                            cur_2[i] = [list_attr_query[i], 'INTEGER']

                        elif typ == 'Typ=12':
                            cur_2[i] = [list_attr_query[i], 'DATE']
                        else:
                            cur_2[i] = [list_attr_query[i], 'NULL']
                            null = True

                first = False

            else:
                break

    f_list = []
    
    for attr in list_attr_query:
        
        if attr == '*':
            
            for col in cur_2:

                if col[1] == 'USER-DEFINED' or col[1] == 'geometry':
                    pass
                else:
                    f_list.append(col[0])
                    sqlAlter = sql.SQL('ALTER TABLE {schema}.{table_target}  ADD COLUMN {atrib} {type}').format(
                        schema = sql.Identifier(GEOETL_DB["schema"]),
                        table_target = sql.Identifier(table_name_target),
                        atrib = sql.Identifier(col[0]),
                        type = sql.SQL(col[1])
                    )
                    cur.execute(sqlAlter)
                    conn.commit()

        elif attr[0] =='"' and attr[-1] == '"':
            for col in cur_2:
                if col[0] == attr[1:-1]:
                    f_list.append(col[0])
                    sqlAlter = sql.SQL('ALTER TABLE {schema}.{table_target}  ADD COLUMN {atrib} {type}').format(
                        schema = sql.Identifier(GEOETL_DB["schema"]),
                        table_target = sql.Identifier(table_name_target),
                        atrib = sql.Identifier(col[0]),
                        type = sql.SQL(col[1])
                    )                    
                    cur.execute(sqlAlter)
                    conn.commit()
                    break

        elif attr[0] =='"' and attr.endswith('"AS'):

            at = attr.split('"AS')[-1]

            if at[0] =='"' and at[-1] == '"':
                att = at[1:-1]
            else:
                att = at
            
            for col in cur_2:
                if col[0] == att:
                    f_list.append(col[0])
                    sqlAlter = sql.SQL('ALTER TABLE {schema}.{table_target}  ADD COLUMN {atrib} {type}').format(
                        schema = sql.Identifier(GEOETL_DB["schema"]),
                        table_target = sql.Identifier(table_name_target),
                        atrib = sql.Identifier(col[0]),
                        type = sql.SQL(col[1])
                    )
                    cur.execute(sqlAlter)
                    conn.commit()
                    break

        elif ')AS' in attr:

            at = attr.split(')AS')[-1]

            if at[0] =='"' and at[-1] == '"':
                att = at[1:-1]
            else:
                att = at
            f_list.append(att)
            #sqlAlter = 'ALTER TABLE '+GEOETL_DB["schema"]+'."'+table_name_target+'"  ADD COLUMN "'+att+'" TEXT'
            sqlAlter = sql.SQL('ALTER TABLE {schema}.{table_target}  ADD COLUMN {atrib} TEXT').format(
                schema = sql.Identifier(GEOETL_DB["schema"]),
                table_target = sql.Identifier(table_name_target),
                atrib = sql.Identifier(att)
            )
            cur.execute(sqlAlter)
            conn.commit()
            break

        else:
            for col in cur_2:
                if col[0] == attr:
                    f_list.append(col[0])
                    sqlAlter = sql.SQL('ALTER TABLE {schema}.{table_target}  ADD COLUMN {atrib} {type}').format(
                        schema = sql.Identifier(GEOETL_DB["schema"]),
                        table_target = sql.Identifier(table_name_target),
                        atrib = sql.Identifier(col[0]),
                        type = sql.SQL(col[1])
                    )
                    cur.execute(sqlAlter)
                    conn.commit()
                    break
    
    if 'WHERE' in query:

        listAttr = []
        lst = []

        #lst_subs = []
        count = 1
        for m in re.finditer('##', query):
            
            if count%2 == 0:
                lst.append(m.start())
                #lst_subs.append(m.end())
            else:
                lst.append(m.end())
                #lst_subs.append(m.start())
            if len(lst) == 2:
                listAttr.append(query[lst[0]:lst[1]])
                lst = []
            count+=1

        endlistAttr = []   
        sqlDis = 'SELECT '
        for item in listAttr:
            if item[0] == '"' and item[-1] == '"':
                endlistAttr.append(item[1:-1])
            else:
                endlistAttr.append(item)
            sqlDis += '{}, '

        sqlDis = sqlDis[:-2]+' FROM {schema}.{table_target}'
        sql_ = sql.SQL(sqlDis).format(
            *[sql.Identifier(field) for field in endlistAttr],
            schema = sql.Identifier(GEOETL_DB["schema"]),
            table_target = sql.Identifier(table_name_target),
        )

        cur.execute(sql_)
        conn.commit()

        for row in cur:
            q = query
            for i in range (0, len(listAttr)):
                q = q.replace('##'+listAttr[i]+'##', "'"+str(row[i])+"'")

            if db.type == 'Oracle':

                cur_2 = c.execute(q)

            elif db.type in ('PostgreSQL', 'PostGIS'):

                cur_2.execute(q)

            set_attr = []
            set_value = []

            sqlUpdate = 'UPDATE {schema}.{table_target} SET '

            where = ' WHERE '

            for j in cur_2:
                for k in range (0, len(f_list)):
                    set_attr.append(f_list[k])
                    set_value.append(str(j[k]))
                    sqlUpdate += "{} = %s, "
                
                where_attr = []
                where_value = []
                
                for l in range (0, len(listAttr)):
                    where_attr.append(listAttr[l])
                    where_value.append(str(row[l]))
                    where = where + ' {} = %s AND '

                sqlUpdate = sqlUpdate[:-2] + where[:-5]
                _sql_ = sql.SQL(sqlUpdate).format(
                    schema = sql.Identifier(GEOETL_DB["schema"]),
                    table_target = sql.Identifier(table_name_target),
                    *[sql.Identifier(field) for field in set_attr],
                    *[sql.Identifier(field) for field in where_attr],
                )
                
                joined_list = set_value + where_value
                cur_3.execute(_sql_, joined_list)
                conn.commit()

    conn.close()
    cur.close()
    cur_3.close()

    if db.type == 'Oracle':

        cur_2.close()

    elif db.type in ('PostgreSQL', 'PostGIS'):

        conn_2.close()
        cur_2.close()

    return [table_name_target]

def trans_SpatialRel(dicc):

    table_name_source_0 = dicc['data'][0]
    table_name_source_1 = dicc['data'][1]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('CREATE TABLE {schema}.{table_target} AS (SELECT * FROM {schema}.{table_source_0} );').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        table_source_0 = sql.Identifier(table_name_source_0)
    )
    cur.execute(sqlDup)
    conn.commit()

    sqlAlter = sql.SQL("ALTER TABLE {schema}.{table_target} ADD COLUMN _id_temp SERIAL, ADD COLUMN _related TEXT DEFAULT 'False' ").format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target)
    )
    cur.execute(sqlAlter)
    conn.commit()

    sqlIndex1 = sql.SQL('CREATE INDEX IF NOT EXISTS "{tbl_target}_wkb_geometry_geom_idx" on {schema}."{tbl_target}" USING gist (wkb_geometry);').format(
        tbl_target = sql.SQL(table_name_target),
        schema = sql.Identifier(GEOETL_DB["schema"]))
    
    cur.execute(sqlIndex1)
    conn.commit()

    sqlIndex2 = sql.SQL('CREATE INDEX IF NOT EXISTS "{table_source_1}_wkb_geometry_geom_idx" on {schema}."{table_source_1}" USING gist (wkb_geometry);').format(
        table_source_1 = sql.SQL(table_name_source_1),
        schema = sql.Identifier(GEOETL_DB["schema"]))
    
    cur.execute(sqlIndex2)
    conn.commit()

    sqlUpdate = 'UPDATE  {schema}.{table_target}  SET _related ='+"'True' WHERE _id_temp IN ("
    sqlUpdate += 'SELECT main._id_temp FROM  {schema}.{table_target}  main, {schema}.{table_source_1} sec'
    sqlUpdate += ' WHERE {option}(st_makevalid(main.wkb_geometry), st_makevalid(sec.wkb_geometry)))'
    
    cur.execute(sql.SQL(sqlUpdate).format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        table_source_1 = sql.Identifier(table_name_source_1),
        option = sql.SQL(dicc['option'])
    ))
    conn.commit()

    sqlAlter2 = sql.SQL('ALTER TABLE {schema}.{table_target} DROP COLUMN _id_temp ').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target))
    cur.execute(sqlAlter2)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]

def move(name, dicc):

    if name == 'input_Excel':
        source = dicc["excel-file"]
        target = dicc["folder"]
        suffixes = (".xls", ".xlsx")

    elif name == 'input_Csv':
        source = dicc["csv-file"]
        target = dicc["folder"]
        suffixes = (".csv", ".txt")

    elif name == 'input_Kml':
        source= dicc['kml-kmz-file'][7:]
        target = dicc["folder"]
        suffixes = (".kml", ".kmz")

    elif name == 'input_Xml':
        source= dicc['xml-file']
        target = dicc["folder"]
        suffixes = (".xml")

    if os.path.isdir(source):

        for file in os.listdir(source):
            if file.endswith(suffixes):
                if target != '':
                    shutil.move (source+'/'+file, target+'/'+file)
                else:
                    os.remove(source+'/'+file)

    elif os.path.isfile(source):

        if target != '':
            shutil.move (source, target+'/'+source.split('/')[-1])
        else:
            os.remove(source)

def input_Kml(dicc):
    table_name = dicc['id'].replace('-','_')

    file = dicc['kml-kmz-file'][7:]

    if file.endswith('.kmz'):
        kmz_file = file

        filename = kmz_file.split('/')[-1].split('.')[0]

        temp_dir = get_temp_dir()
        kmz_zip = '/'+os.path.join(temp_dir, filename+'.zip')

        shutil.copy(kmz_file, kmz_zip)

        with ZipFile(kmz_zip) as zf:
            zf.extractall('/'+os.path.join(temp_dir, filename))

        kml_file = '/'+os.path.join(temp_dir, filename, 'doc.kml')

    elif file.endswith('.kml'):
        kml_file = file
  
    dataSource = DataSource(kml_file)
            
    layer = dataSource[0]

    epsg = str(dicc['epsg'])
    
    if epsg == '':
        try:
            epsg = layer.srs['AUTHORITY', 1]
        except:
            pass
    
    srs = "EPSG:"+str(epsg)
    schema = GEOETL_DB['schema']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name))
    cur.execute(sqlDrop)
    conn.commit()

    encoding = dicc['encode']
    
    _ogr = gdaltools.ogr2ogr()
    _ogr.set_encoding(encoding)
    _ogr.set_input(kml_file, srs=srs)
    _conn = gdaltools.PgConnectionString(host=GEOETL_DB["host"], port=GEOETL_DB["port"], dbname=GEOETL_DB["database"], schema=schema, user=GEOETL_DB["user"], password=GEOETL_DB["password"])
    _ogr.set_output(_conn, table_name=table_name)
    _ogr.set_output_mode(layer_mode=_ogr.MODE_DS_CREATE_OR_UPDATE, data_source_mode=_ogr.MODE_DS_UPDATE)

    _ogr.layer_creation_options = {
        "LAUNDER": "YES",
        "precision": "NO"
    }
    _ogr.config_options = {
        "OGR_TRUNCATE": "NO"
    }
    _ogr.set_dim("2")
    _ogr.geom_type = "PROMOTE_TO_MULTI"
    _ogr.execute()

    srid, type_geom = get_type_n_srid(table_name)

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlAlter = sql.SQL('ALTER TABLE {schema}.{table_name} ALTER COLUMN wkb_geometry TYPE Geometry({type_geom}, {srid})').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_name = sql.Identifier(table_name),
        type_geom = sql.SQL(type_geom),
        srid = sql.SQL(str(srid))
    )

    cur.execute(sqlAlter)
    conn.commit()

    conn.close()
    cur.close()

    if file.endswith('.kmz'):
        
        shutil.rmtree(temp_dir)
    
    return [table_name]

def trans_ChangeAttrType(dicc):

    attr = dicc['attr']
    data_type = dicc['data-type-option']

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target)
        )
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('CREATE TABLE {schema}.{table_target} as (select *, {attr}::{data_type} as {attr_temp} from {schema}.{table_source});').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        attr = sql.Identifier(attr),
        data_type = sql.SQL(data_type),
        attr_temp = sql.Identifier('attr_temp'),
        table_source = sql.Identifier(table_name_source)
    )
    cur.execute(sqlDup)
    conn.commit()

    sqlRemov = sql.SQL('ALTER TABLE {schema}.{table_target} DROP COLUMN {attr}').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        attr = sql.Identifier(attr)
    )
    cur.execute(sqlRemov)
    conn.commit()

    sqlRename = sql.SQL('ALTER TABLE {schema}.{table_target} RENAME COLUMN {attr_temp} TO {attr}').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        attr = sql.Identifier(attr),
        attr_temp = sql.Identifier('attr_temp')
    )
    cur.execute(sqlRename)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]

def trans_RemoveGeom(dicc):

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL('DROP TABLE IF EXISTS {schema}.{table_target}').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target)
        )
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('CREATE TABLE {schema}.{table_target} as (select * from {schema}.{table_source});').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        table_source = sql.Identifier(table_name_source)
        )
    cur.execute(sqlDup)
    conn.commit()

    sqlDrop = sql.SQL('ALTER TABLE {schema}.{table_target} DROP COLUMN wkb_geometry').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target)
        )
    cur.execute(sqlDrop)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]

_ICV_COUNTRY_WORDS = {'españa', 'spain', 'espanya'}


def _icv_queries(address):
    """El buscador del ICV no devuelve nada si la dirección acaba en el país o repite el municipio como provincia."""
    queries = [address]
    parts = [p.strip() for p in address.split(',') if p.strip()]
    while parts and parts[-1].lower() in _ICV_COUNTRY_WORDS:
        parts.pop()
    cleaned = []
    for part in parts:
        if not cleaned or part.lower() != cleaned[-1].lower():
            cleaned.append(part)
    candidate = ', '.join(cleaned)
    if candidate and candidate not in queries:
        queries.append(candidate)
    return queries


def trans_Geocoder(dicc):

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    conn_2 = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur_2 = conn_2.cursor()

    sqlDrop = sql.SQL('DROP TABLE IF EXISTS {schema}.{table_target}').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target)
        )
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('CREATE TABLE {schema}.{table_target} as (select * from {schema}.{table_source});').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        table_source = sql.Identifier(table_name_source)
        )
    cur.execute(sqlDup)
    conn.commit()

    engine = dicc["engine-option"]

    mode = dicc["mode-option"]

    if mode == 'direct':
        attrs = dicc["attr-selected"].split(' ')
        print('Geocoder %s: motor %s, campos %s' % (table_name_target, engine, attrs))
        total = found = 0
        not_found = []

        sqlAlter = sql.SQL('ALTER TABLE {schema}.{table_target}  ADD COLUMN IF NOT EXISTS "_X" FLOAT, ADD COLUMN IF NOT EXISTS "_Y" FLOAT, ADD COLUMN IF NOT EXISTS _id_temp SERIAL').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            table_target = sql.Identifier(table_name_target)
        )
        cur.execute(sqlAlter)
        conn.commit()

        _sql = 'SELECT _id_temp,'
        for i in attrs:
            _sql+= '{},'
        _sql = _sql[:-1] + ' FROM {schema}.{table_target}'

        sqlSel = sql.SQL(_sql).format(
            *[sql.Identifier(field) for field in attrs],
            schema = sql.Identifier(GEOETL_DB["schema"]),
            table_target = sql.Identifier(table_name_target)
        )
        cur.execute(sqlSel)
        conn.commit()

        sqlUpdate = sql.SQL('UPDATE {schema}.{table_target}  SET "_X" = %s, "_Y" = %s WHERE _id_temp = %s').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            table_target = sql.Identifier(table_name_target)
        )

        for done, row in enumerate(cur):

            etl_cancel.report(done, cur.rowcount)
            address_list = []
            for x in range (1, len(row)):
                if row[x]:
                    address_list.append(str(row[x]))
            address = ' '.join(address_list)
            total += 1
            
            if engine == 'ICV':

                try:
                    results = []
                    for query in _icv_queries(address):
                        r = requests.get(URL_GEOCODER['icv-direct'] % query)
                        payload = json.loads(r.content.decode('utf-8'))
                        resp = payload.get('response', payload)
                        results = resp.get('results') or []
                        if results:
                            break
                    bbox_str = results[0].get('bbox', '') if results else ''
                    parts = [p.strip() for p in bbox_str.split(',')] if bbox_str else []
                    if len(parts) < 4:
                        not_found.append(address)
                        continue
                    xmin, ymin, xmax, ymax = float(parts[0]), float(parts[1]), float(parts[2]), float(parts[3])
                    coord_x = (xmin + xmax) / 2
                    coord_y = (ymin + ymax) / 2
                    cur_2.execute(sqlUpdate, [coord_x, coord_y, row[0]])
                    conn_2.commit()
                    found += 1
                except Exception as e:
                    not_found.append(address)
                    print(e)

            #En este else entran todos los motores de búsqueda del plugin_geocoding que estén configurados
            else:

                try:

                    from gvsigol_plugin_geocoding.geocoder import Geocoder

                    geocoder = Geocoder()

                    result = geocoder.geocoding_direct_from_etl(address, engine)

                    if engine != 'generic':

                        cur_2.execute(sqlUpdate,[result['address']['lng'], result['address']['lat'], row[0]])
                        conn_2.commit()
                    else:
                        cur_2.execute(sqlUpdate,[result['address'][0]['lng'], result['address'][0]['lat'], row[0]])
                        conn_2.commit()
                    found += 1

                except Exception as e:
                    not_found.append(address)
                    print(e)

        print('Geocoder %s: %d de %d direcciones geocodificadas. Sin resultado: %s'
              % (table_name_target, found, total, not_found[:20]))

    else:

        _x = dicc["x"]
        _y = dicc["y"]

        sqlAlter = sql.SQL('ALTER TABLE {schema}.{table_target}  ADD COLUMN IF NOT EXISTS "_ADDRESS" TEXT, ADD COLUMN IF NOT EXISTS _id_temp SERIAL').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            table_target = sql.Identifier(table_name_target)
        )
        cur.execute(sqlAlter)
        conn.commit()

        sqlSel = sql.SQL('SELECT _id_temp, {x}, {y} FROM {schema}.{table_target}').format(
            x = sql.Identifier(_x),
            y = sql.Identifier(_y),
            schema = sql.Identifier(GEOETL_DB["schema"]),
            table_target = sql.Identifier(table_name_target)
        )
        cur.execute(sqlSel)
        conn.commit()

        sqlUpdate = sql.SQL('UPDATE {schema}.{table_target}  SET "_ADDRESS" = %s WHERE _id_temp = %s').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            table_target = sql.Identifier(table_name_target)
        )

        for done, row in enumerate(cur):

            etl_cancel.report(done, cur.rowcount)
            if engine == 'ICV':
                r = requests.get(URL_GEOCODER['icv-reverse'] % (row[1], row[2]))
                
                try:
                    result = json.loads(r.content.decode('utf-8'))
                    from gvsigol_plugin_geocoding.icv import icv as IcvGeocoder
                    suggestion = IcvGeocoder.suggestion_from_reverse_json(
                        result, x_25830=row[1], y_25830=row[2]
                    )
                    address = IcvGeocoder.format_etl_address(suggestion)
                    if address:
                        cur_2.execute(sqlUpdate, [address, row[0]])
                        conn_2.commit()
                except Exception as e:
                    print(e)

            #En este else entran todos los motores de búsqueda del plugin_geocoding que estén configurados
            else:

                try:
                    from gvsigol_plugin_geocoding.geocoder import Geocoder

                    geocoder = Geocoder()

                    result = geocoder.geocoding_reverse_from_etl(row[1], row[2], engine)

                    if 'cartociudad' in engine:
                        address = str(result['tip_via'])+' '+str(result['address'])+', '+str(result['portalNumber'])+', '+str(result['muni'])

                    elif engine == 'icv':
                        from gvsigol_plugin_geocoding.icv import icv as IcvGeocoder
                        address = IcvGeocoder.format_etl_address(result)

                    else:
                        address = result['address']
                    
                    cur_2.execute(sqlUpdate,[address, row[0]])
                    conn_2.commit()
                except Exception as e:
                    print(e)

    sqlDropCol = sql.SQL('ALTER TABLE {schema}.{tbl_target} DROP COLUMN _id_temp;').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target)
    )

    cur.execute(sqlDropCol)
    conn.commit()

    conn_2.close()
    cur_2.close()    
    
    conn.close()
    cur.close()

    return [table_name_target]


def input_Segex(dicc):

    api  = Connection.objects.get(name = dicc['api'])

    params_str = api.connection_params
    params = json.loads(params_str)

    # Soportar tanto 'entities-list' (formato ETL) como 'entity' (formato nuevo)
    if 'entities-list' in params and params['entities-list']:
        entity = params['entities-list'][0]
        entity_desc = params['entities-list'][1] if len(params['entities-list']) > 1 else entity
    else:
        entity = params.get('entity', '')
        entity_desc = entity  # En formato nuevo, entity es el código

    types_list = dicc['types-list']

    types_text_list = dicc['get_types-list']

    schema = dicc['schema']

    if params['domain'] == 'PRE':
        url = 'https://pre-%s.sedipualba.es/apisegex/' % (entity)
    else:
        url = 'https://%s.sedipualba.es/apisegex/' % (entity)

    wsSegUser = params['user']

    conn_string = 'postgresql://'+GEOETL_DB['user']+':'+GEOETL_DB['password']+'@'+GEOETL_DB['host']+':'+GEOETL_DB['port']+'/'+GEOETL_DB['database']
    db = create_engine(conn_string)
    conn = db.connect()

    first = True

    table_name = dicc['id']

    tpt = 0

    for tp in types_list:

        offset = 0

        if tp != 'all':

            while offset%100 == 0:

                wsSegPass = etl_schema.getwsSegPass(params['password'])
                
                listGeoref = 'Georef/ListGeorefs?wsSegUser=%s&wsSegPass=%s&idEntidad=%s&idTipo=%s&offset=%s' % (wsSegUser, wsSegPass, entity, tp, offset)
                
                if dicc['date-segex'] == 'check-init-date':
                    
                    if dicc['init-segex'] == 'init':
                    
                        ts_now = datetime.now()

                        subs_ts = ts_now - timedelta(minutes = int(dicc['minute-before']))

                        ts_init = subs_ts.strftime('%Y-%m-%d %H:%M:%S')

                    elif dicc['init-segex'] == 'init-guaranteed':

                        segexModel  = segex_FechaFinGarantizada.objects.get(entity = entity_desc, type = tp)
                        ts_init = segexModel.fechafingarantizada.strftime('%Y-%m-%d %H:%M:%S')

                    else:
                        ts = datetime.strptime(dicc['init-date'], '%Y-%m-%dT%H:%M')

                        ts_init = ts.strftime('%Y-%m-%d %H:%M:%S')

                    listGeoref += '&fechaInicio=%s' % (ts_init)

                elif dicc['date-segex'] == 'check-init-end-date':

                    if dicc['init-segex'] == 'init':
                    
                        ts_now = datetime.now()

                        subs_ts = ts_now - timedelta(minutes = int(dicc['minute-before']))

                        ts_init = subs_ts.strftime('%Y-%m-%d %H:%M:%S')

                    elif dicc['init-segex'] == 'init-guaranteed':
                        segexModel  = segex_FechaFinGarantizada.objects.get(entity = entity_desc, type = tp)
                        ts_init = segexModel.fechafingarantizada.strftime('%Y-%m-%d %H:%M:%S')

                    else:
                        ts = datetime.strptime(dicc['init-date'], '%Y-%m-%dT%H:%M')

                        ts_init = ts.strftime('%Y-%m-%d %H:%M:%S')

                    if dicc['checkbox-end'] == 'true':
                    
                        ts_now = datetime.now()

                        ts_end = ts_now.strftime('%Y-%m-%d %H:%M:%S')

                    else:
                        ts = datetime.strptime(dicc['end-date'], '%Y-%m-%dT%H:%M')

                        ts_end = ts.strftime('%Y-%m-%d %H:%M:%S')

                    listGeoref += '&fechaInicio=%s&fechaFin=%s' % (ts_init, ts_end)
                
                r = requests.get(url+listGeoref)

                print('listGeorefStatus: '+str(r.status_code))

                try:
                    segexModel  = segex_FechaFinGarantizada.objects.get(entity = entity_desc, type = tp)
                    segexModel.fechafingarantizada = r.json()['FechaFinGarantizada']
                    segexModel.save()

                except:
                    
                    segexModel = segex_FechaFinGarantizada(
                        entity = entity_desc,
                        type = tp,
                        fechafingarantizada = r.json()['FechaFinGarantizada']
                    )
                    segexModel.save()

                if r.status_code == 200:

                    for georef in r.json()['Georefs']:

                        wsSegPass = etl_schema.getwsSegPass(params['password'])

                        getGeoref = 'Georef/GetGeoref?wsSegUser=%s&wsSegPass=%s&idEntidad=%s&idGeoref=%s' % (wsSegUser, wsSegPass, entity, georef['IdGeoref'])

                        r_geof = requests.get(url+getGeoref)

                        print('getGeorefStatus: '+str(r.status_code))

                        if r.status_code == 200:
                            
                            if r_geof.json():

                                exp = r_geof.json()
                        
                            else:
                                # Saltarse registros vacíos - no aportan información útil
                                print(f'Georef vacía, ID: {georef["IdGeoref"]} - Registro descartado')
                                continue

                            for tt in types_text_list:

                                if str(tt[0]) == str(tp):
                                    exp['TipoGeorreferencia']= tt[1]
                                    break


                            exp['Operacion']= georef['Operacion']

                            exp["IdGeorreferencia"] = int(exp["IdGeorreferencia"])
                            exp["Operacion"] = int(exp["Operacion"])
                            exp["Latitud"] = float(exp["Latitud"])
                            exp["Longitud"] = float(exp["Longitud"])
                            exp["EstadoExpediente"] = int(exp["EstadoExpediente"])

                            df = pd.json_normalize(exp)

                            df['FechaCreacionExpediente'] = pd.to_datetime(df['FechaCreacionExpediente'], errors='coerce')
                            df['FechaInicioExpediente'] = pd.to_datetime(df['FechaInicioExpediente'], errors='coerce')
                            df['FechaFinalizacionExpediente'] = pd.to_datetime(df['FechaFinalizacionExpediente'], errors='coerce')

                            df = df[schema]
                            
                            df_obj = df.select_dtypes(['object'])
                            
                            df[df_obj.columns] = df_obj.apply(lambda x: x.str.lstrip(' '))

                            if first:
                                df.to_sql(table_name, con=conn, schema= GEOETL_DB['schema'], if_exists='replace', index=False)
                                first = False
                            else:
                                df.to_sql(table_name, con=conn, schema= GEOETL_DB['schema'], if_exists='append', index=False)

                    if len(r.json()['Georefs']) == 100:
                    
                        offset += 100

                    else:

                        offset += 10

        tpt += 1
    if first:
        df = pd.DataFrame(columns = schema)
        df.to_sql(table_name, con=conn, schema= GEOETL_DB['schema'], if_exists='replace', index=False)

    conn.close()
    db.dispose()

    return [table_name]


def input_EnterApi(dicc):

    api_conn = etl_schema.get_enterapi_connection_params(dicc['api'])
    schema = etl_schema.ENTERAPI_SCHEMA

    conn_string = 'postgresql://'+GEOETL_DB['user']+':'+GEOETL_DB['password']+'@'+GEOETL_DB['host']+':'+GEOETL_DB['port']+'/'+GEOETL_DB['database']
    db = create_engine(conn_string)
    pg_conn = db.connect()

    first = True
    table_name = dicc['id']
    pagina = 1
    por_pagina = etl_schema.ENTERAPI_POR_PAGINA
    rows_read = 0

    while True:
        records, paginacion = etl_schema.fetch_enterapi_page(api_conn, dicc, pagina, por_pagina)
        if not records:
            break

        records = etl_schema.normalize_enterapi_records(records)
        df = pd.DataFrame(records)
        for col in schema:
            if col not in df.columns:
                df[col] = None
        df = df[schema]

        if 'superficie' in df.columns:
            df['superficie'] = pd.to_numeric(df['superficie'], errors='coerce')

        if first:
            df.to_sql(table_name, con=pg_conn, schema=GEOETL_DB['schema'], if_exists='replace', index=False)
            first = False
        else:
            df.to_sql(table_name, con=pg_conn, schema=GEOETL_DB['schema'], if_exists='append', index=False)

        total = paginacion.get('total')
        rows_read += len(records)
        etl_cancel.report(rows_read, total)
        pagina_actual = paginacion.get('pagina', pagina)
        por_pag = paginacion.get('por_pagina', por_pagina)
        if total is not None and pagina_actual * por_pag >= total:
            break
        if len(records) < por_pagina:
            break
        pagina += 1

    if first:
        df = pd.DataFrame(columns=schema)
        df.to_sql(table_name, con=pg_conn, schema=GEOETL_DB['schema'], if_exists='replace', index=False)

    pg_conn.close()
    db.dispose()

    id_ws = dicc.get('id_ws')
    if id_ws is not None:
        epigrafe = dicc.get('epigrafe') or 'inmuebles'
        id_ws = int(id_ws)
        try:
            row = enterapi_LastDownload.objects.get(
                id_ws=id_ws,
                entity=api_conn['entity'],
                epigraph=epigrafe,
            )
            row.last_download = datetime.now()
            row.save()
        except enterapi_LastDownload.DoesNotExist:
            enterapi_LastDownload(
                id_ws=id_ws,
                entity=api_conn['entity'],
                epigraph=epigrafe,
                last_download=datetime.now(),
            ).save()

    return [table_name]


def input_Json(dicc):
    
    conn_string = 'postgresql://'+GEOETL_DB['user']+':'+GEOETL_DB['password']+'@'+GEOETL_DB['host']+':'+GEOETL_DB['port']+'/'+GEOETL_DB['database']
    db = create_engine(conn_string)
    conn = db.connect()

    table_name = dicc['id']

    # Fichero o API REST; reconoce también GeoJSON y el JSON de consulta de ArcGIS (etl_json)
    df = etl_json.read_json_input(dicc)

    # Solo a los textos: con .str.lstrip una columna con booleanos y nulos fallaba y los números de
    # columnas mixtas pasaban a nulos
    df = etl_json.lstrip_text_columns(df)
    df.to_sql(table_name, con=conn, schema= GEOETL_DB['schema'], if_exists='replace', index=False)
    
    conn.close()
    db.dispose()

    # Opción «Leer también la geometría»: la columna WKT pasa a wkb_geometry con su SRID
    if etl_json.GEOMETRY_WKT in df.columns:
        _json_geometry_to_wkb(table_name, df.attrs.get('srid'), 'wkb_geometry' in df.columns)
    
    return [table_name]


def _json_geometry_to_wkb(table_name, srid, name_taken):
    """Convierte la columna WKT de la entrada JSON en wkb_geometry (con SRID) y la quita."""
    con = psycopg2.connect(user=GEOETL_DB["user"], password=GEOETL_DB["password"], host=GEOETL_DB["host"],
                           port=GEOETL_DB["port"], database=GEOETL_DB["database"])
    try:
        cur = con.cursor()
        table = sql.SQL('{}.{}').format(sql.Identifier(GEOETL_DB["schema"]), sql.Identifier(table_name))
        wkt = sql.Identifier(etl_json.GEOMETRY_WKT)
        if name_taken:
            print('JSON: ya hay un atributo «wkb_geometry»; no se lee la geometría.')
        else:
            if not srid:
                print('JSON: la fuente no indica su sistema de referencia; la geometría queda sin SRID.')
            cur.execute(sql.SQL('ALTER TABLE {t} ADD COLUMN wkb_geometry geometry').format(t=table))
            cur.execute(sql.SQL('UPDATE {t} SET wkb_geometry = ST_GeomFromText({w}, %s) WHERE {w} IS NOT NULL').format(
                t=table, w=wkt), [int(srid or 0)])
        cur.execute(sql.SQL('ALTER TABLE {t} DROP COLUMN {w}').format(t=table, w=wkt))
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()

def trans_Difference(dicc):

    table_name_source_0 = dicc['data'][0]
    table_name_source_1 = dicc['data'][1]

    table_name_target = dicc['id']

    schemas = dicc['schema']


    schema = ''
    attrs =[]

    for attr in schemas:
        schema += 'A0.{},'
        attrs.append(attr)


    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()


    sqlIndex1 = sql.SQL('CREATE INDEX IF NOT EXISTS "{table_source_0}_wkb_geometry_geom_idx" on {schema}."{table_source_0}" USING gist (wkb_geometry);').format(
        table_source_0 = sql.SQL(table_name_source_0),
        schema = sql.Identifier(GEOETL_DB["schema"]))
    
    cur.execute(sqlIndex1)
    conn.commit()

    sqlIndex2 = sql.SQL('CREATE INDEX IF NOT EXISTS "{table_source_1}_wkb_geometry_geom_idx" on {schema}."{table_source_1}" USING gist (wkb_geometry);').format(
        table_source_1 = sql.SQL(table_name_source_1),
        schema = sql.Identifier(GEOETL_DB["schema"]))
    
    cur.execute(sqlIndex2)
    conn.commit()

    sqlDiff = 'create table {schema}.{table_target} as (select '+ schema[:-1] + ', ST_Difference( st_makevalid(A0.wkb_geometry), st_union(st_makevalid(A1.wkb_geometry))) as wkb_geometry from '
    sqlDiff += '{schema}.{table_source_0} AS A0, {schema}.{table_source_1}  AS A1 '
    sqlDiff += 'GROUP BY '+ schema+' A0.wkb_geometry)'

   
    sql_ = sql.SQL(sqlDiff).format(
        schema =  sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        *[sql.Identifier(field) for field in attrs],
        table_source_0 = sql.Identifier(table_name_source_0),
        table_source_1 = sql.Identifier(table_name_source_1),
        *[sql.Identifier(field) for field in attrs],
    )

    cur.execute(sql_)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]

def input_PadronAlbacete(dicc):

    conn_string = 'postgresql://'+GEOETL_DB['user']+':'+GEOETL_DB['password']+'@'+GEOETL_DB['host']+':'+GEOETL_DB['port']+'/'+GEOETL_DB['database']
    db = create_engine(conn_string)
    conn = db.connect()

    table_name = dicc['id']
    
    if dicc['service'] == 'PRE':
        url_est = "http://172.16.136.19/servicios/wp-json/mg-dbq2json/v1/services?s=pre_estadisticas_padron&u=fPqq2xHVQkix&pag=%s"
        url_count = "http://172.16.136.19/servicios/wp-json/mg-dbq2json/v1/services?s=pre_estadisticas_padron_cuenta&u=fPqq2xHVQkix"
    
    elif dicc['service'] == 'PRO':
        url_est = "http://172.16.136.19/servicios/wp-json/mg-dbq2json/v1/services?s=pro_estadisticas_padron&u=fPqq2xHVQkix&pag=%s"
        url_count = "http://172.16.136.19/servicios/wp-json/mg-dbq2json/v1/services?s=pro_estadisticas_padron_cuenta&u=fPqq2xHVQkix"

    df_count = pd.read_json(url_count)

    last_pag = df_count['NUMPAGINAS'][0]

    for i in range(1, last_pag+1):
        url = url_est % (str(i))
        df = pd.read_json(url, dtype={"DISTRITO": str, 
                                    "SECCION": str, 
                                    "MANZANA": str, 
                                    "HOJA": str, 
                                    "ORDEN": str,
                                    "KM": str,
                                    "CODIGOPOSTAL": str,
                                    })

        df['FECHANACIMIENTO'] = pd.to_datetime(df['FECHANACIMIENTO'])

        df_obj = df.select_dtypes(['object'])
        df[df_obj.columns] = df_obj.apply(lambda x: x.str.lstrip(' '))

        if i == 1:

            df.to_sql(table_name, con=conn, schema= GEOETL_DB['schema'], if_exists='replace', index=False)
        else:
            df.to_sql(table_name, con=conn, schema= GEOETL_DB['schema'], if_exists='append', index=False)

        # El servicio solo dice cuántas páginas hay
        etl_cancel.report(i, int(last_pag))

    conn.close()
    db.dispose()

    return [table_name]


def crea_Grid(dicc):

    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()


    gridFunction = sql.SQL("""
                        CREATE OR REPLACE FUNCTION ST_CreateGrid(
                            nrow integer, ncol integer,
                            xsize float8, ysize float8,
                            x0 float8 DEFAULT 0, y0 float8 DEFAULT 0,
                            OUT "row" integer, OUT col integer,
                            OUT geom geometry)
                        RETURNS SETOF record AS
                    $$
                    SELECT i + 1 AS row, j + 1 AS col, ST_Translate(cell, j * $3 + $5, i * $4 + $6) AS geom
                    FROM generate_series(0, $1 - 1) AS i,
                        generate_series(0, $2 - 1) AS j,
                    (
                    SELECT ('POLYGON((0 0, 0 '||$4||', '||$3||' '||$4||', '||$3||' 0,0 0))')::geometry AS cell
                    ) AS foo;
                    $$ LANGUAGE sql IMMUTABLE STRICT;
            """)

    cur.execute(gridFunction)
    conn.commit()

    sqlGrid = "CREATE TABLE {schema}.{table_target} AS (SELECT row as _row, col as _column, st_setsrid(geom, %s) as wkb_geometry "
    sqlGrid += "FROM ST_CreateGrid(%s, %s, %s, %s, %s, %s))"
    
    sql_ = sql.SQL(sqlGrid).format(
        schema =  sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target)
    )
    
    if dicc['create'] == 'Coordinates':

        cur.execute(sql_, [dicc['epsg'], dicc['rows'], dicc['columns'], dicc['width'], dicc['height'], dicc['init-x'], dicc['init-y']])
        conn.commit()

    elif dicc['create'] == 'Extent':
        table_name_source = dicc['data'][0]

        sqlExtent = sql.SQL("SELECT ST_Extent(wkb_geometry) FROM {schema}.{tbl_source}").format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_source = sql.Identifier(table_name_source)
        )

        cur.execute(sqlExtent)
        conn.commit()

        for row in cur:
            coords = row[0][4:-1].split(',')
            xmin, ymin, xmax, ymax = float(coords[0].split(' ')[0]), float(coords[0].split(' ')[1]), float(coords[1].split(' ')[0]), float(coords[1].split(' ')[1])

        columns = math.ceil((xmax - xmin) / float(dicc['width']))

        rows = math.ceil((ymax - ymin) / float(dicc['height']))

        srid, type_geom = get_type_n_srid(table_name_source)

        cur.execute(sql_, [srid, rows, columns, dicc['width'], dicc['height'], xmin, ymin])
        conn.commit()
    
    conn.close()
    cur.close()

    return[table_name_target]


def _column_names(value):
    """Nombres de columna de una lista de esquema: aplana listas por puerto y descarta lo que no es texto."""
    names = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, list):
            names.extend(_column_names(item))
        elif isinstance(item, dict) and isinstance(item.get('name'), str):
            names.append(item['name'])
        elif isinstance(item, str) and item:
            names.append(item)
    return names


def trans_ExposeAttr(dicc):

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()


    sqlDatetype = 'SELECT column_name, data_type from information_schema.columns '
    sqlDatetype += "where table_schema = %s and table_name = %s ORDER BY ordinal_position"

    cur.execute(sql.SQL(sqlDatetype).format(),[GEOETL_DB["schema"], table_name_source])
    conn.commit()
    source_columns = [row[0] for row in cur.fetchall()]

    # Sin lista guardada (nodo no aceptado en su diálogo): todas las columnas más las expuestas
    exposed = dicc.get('attrs') or dicc.get('attr') or ''
    if isinstance(exposed, list):
        exposed = ' '.join(str(name) for name in exposed if name)
    schemaListDups = _column_names(dicc.get('schema')) or source_columns + str(exposed).split()

    # Solo se pueden seleccionar columnas que existen en la tabla de entrada
    schemaList = []
    [schemaList.append(x) for x in schemaListDups if x in source_columns and x not in schemaList]
    if not schemaList:
        schemaList = list(source_columns)

    if 'wkb_geometry' in source_columns and 'wkb_geometry' not in schemaList:
        schemaList.append('wkb_geometry')

    sql_ = 'create table {schema}.{tbl_target} as (select '

    for at in schemaList:
        sql_ = sql_ + '{},'
    
    
    sql_ = sql_[:-1] +' from {schema}.{tbl_source})'

    sqlDup = sql.SQL(sql_).format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        *[sql.Identifier(field) for field in schemaList],
        tbl_source = sql.Identifier(table_name_source)
    )

    cur.execute(sqlDup)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]


def trans_ValGeom(dicc):

    table_name_source = dicc['data'][0]
    table_name_target_valid = dicc['id']+'_0'
    table_name_target_invalid = dicc['id']+'_1'

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target_valid))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDrop2 = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target_invalid))
    cur.execute(sqlDrop2)
    conn.commit()

    sqlDup = sql.SQL("create table {schema}.{tbl_target} as (select *, valid(ST_IsValidDetail(wkb_geometry)) as _valid from {schema}.{tbl_source} WHERE valid(ST_IsValidDetail(wkb_geometry)) = 't')").format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target_valid),
        tbl_source = sql.Identifier(table_name_source)
    )
    cur.execute(sqlDup)
    conn.commit()

    sqlDup2 = sql.SQL("create table {schema}.{tbl_target} as (select *, valid(ST_IsValidDetail(wkb_geometry)) as _valid, reason(ST_IsValidDetail(wkb_geometry)) as _reason, st_AsText(location(ST_IsValidDetail(wkb_geometry))) as _location from {schema}.{tbl_source} WHERE valid(ST_IsValidDetail(wkb_geometry)) = 'f')").format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target_invalid),
        tbl_source = sql.Identifier(table_name_source)
    )
    cur.execute(sqlDup2)
    conn.commit()

    if dicc.get('stop', 'false') == 'true':
        sqlCount = sql.SQL("SELECT * from {schema}.{tbl_target} LIMIT 1").format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target_invalid)
        )
        cur.execute(sqlCount)
        conn.commit()

        _count = 0

        for row in cur:
            reason = row[-2]
            location = row[-1]
            _count +=1
            break

        if _count == 1:
            raise Exception ("There is an invalid feature. Reason: "+reason+'. Location: '+location +'. Feature: '+ str(row[:-3]))

    conn.close()
    cur.close()          

    return [table_name_target_valid, table_name_target_invalid]


def trans_SimpGeom(dicc):

    table_name_source = dicc['data'][0]
    table_name_target_simple = dicc['id']+'_0'
    table_name_target_no_simple = dicc['id']+'_1'

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target_simple))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDrop2 = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target_no_simple))
    cur.execute(sqlDrop2)
    conn.commit()

    sqlDup = sql.SQL("create table {schema}.{tbl_target} as (select * from {schema}.{tbl_source} WHERE ST_IsSimple(wkb_geometry) = 't')").format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target_simple),
        tbl_source = sql.Identifier(table_name_source)
    )
    cur.execute(sqlDup)
    conn.commit()

    sqlDup2 = sql.SQL("create table {schema}.{tbl_target} as (select * from {schema}.{tbl_source} WHERE ST_IsSimple(wkb_geometry) = 'f')").format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target_no_simple),
        tbl_source = sql.Identifier(table_name_source)
    )
    cur.execute(sqlDup2)
    conn.commit()

    if dicc.get('stop', 'false') == 'true':
        sqlCount = sql.SQL("SELECT * from {schema}.{tbl_target} LIMIT 1").format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target_no_simple)
        )
        cur.execute(sqlCount)
        conn.commit()

        _count = 0

        for row in cur:
            _count +=1
            break

        if _count == 1:
            raise Exception ("There are features with geometries no simple. "+ str(row))

    conn.close()
    cur.close()          

    return [table_name_target_simple, table_name_target_no_simple]


def trans_Buffer(dicc):

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    mode_option = dicc['mode-option']
    radio_radius = dicc['radio-radius']
    radius_value = dicc['radius-value']
    radius_attr = dicc['radius-attr']
    #current_area_attr = dicc['current-area-attr'] 
    area_attr_reach = dicc['area-attr-reach']
    radius_increase = float(dicc['radius-increase'])
    quad_segs = dicc['quad-segs']
    end_cap = dicc['end-cap-option']
    join = dicc['join-option']
    mitre_limit = dicc['mitre-limit']
    side = dicc['side-option']

    attrs = dicc['schema']

    srid, type_geom = get_type_n_srid(table_name_source)

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()
    cur2 = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    style_parameters = "quad_segs="+str(quad_segs)+" endcap="+end_cap+" join="+join+" mitre_limit="+str(mitre_limit)+" side="+side

    sch = ''
    
    for attr in attrs:
        sch += '{},'

    if  type_geom.startswith('MULTI'):
        multi ='ST_MULTI'
    else:
        multi =''

    if mode_option == 'radius':

        if radio_radius == 'value':


            sqlDup = sql.SQL("CREATE TABLE {schema}.{tbl_target} AS (SELECT "+sch[:-1]+", {multi}(ST_BUFFER(wkb_geometry, %s, %s)) AS wkb_geometry  FROM {schema}.{tbl_source})").format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            multi = sql.SQL(multi),
            *[sql.Identifier(field) for field in attrs],
            tbl_source = sql.Identifier(table_name_source)
            )
            cur.execute(sqlDup, [radius_value, style_parameters])
            conn.commit()

        elif radio_radius == 'attr':

            sqlDup = sql.SQL("CREATE TABLE {schema}.{tbl_target} AS (SELECT "+sch[:-1]+", {multi}(ST_BUFFER(wkb_geometry, {attr}, %s)) AS wkb_geometry  FROM {schema}.{tbl_source})").format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            multi = sql.SQL(multi),
            *[sql.Identifier(field) for field in attrs],
            tbl_source = sql.Identifier(table_name_source),
            attr = sql.Identifier(radius_attr)
            )
            cur.execute(sqlDup, [style_parameters])
            conn.commit()

    elif mode_option == 'reach-area':

        sqlDup = sql.SQL("CREATE TABLE {schema}.{tbl_target} AS (SELECT * FROM {schema}.{tbl_source})").format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target),
        tbl_source = sql.Identifier(table_name_source)
        )
        cur.execute(sqlDup)
        conn.commit()

        sqlAdd = sql.SQL('ALTER TABLE {schema}.{tbl_target} ADD COLUMN "_id_temp" SERIAL;').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target)
        )
        cur.execute(sqlAdd)
        conn.commit()

        sqlSel= sql.SQL('SELECT "_id_temp", ST_AREA(wkb_geometry), {reach_attr}, wkb_geometry FROM {schema}.{tbl_target} ;').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            reach_attr = sql.Identifier(area_attr_reach)
        )
        cur.execute(sqlSel)
        conn.commit()

        for row in cur:
            noBreak = True
            
            dif = row[2] - row[1]
            
            if dif > 0:
                radius_buffer = radius_increase
                increasement = '+'
            elif dif < 0:
                radius_buffer = -radius_increase
                increasement = '-'
            else:
                radius_buffer = 0

            while noBreak:

                if radius_buffer == 0:
                    break

                else:

                    sqlBuffer= sql.SQL('SELECT ST_AREA(ST_BUFFER(wkb_geometry, %s, %s)) FROM {schema}.{tbl_target} WHERE "_id_temp" = %s;').format(
                        schema = sql.Identifier(GEOETL_DB["schema"]),
                        tbl_target = sql.Identifier(table_name_target)
                    )
                    cur2.execute(sqlBuffer, [radius_buffer, style_parameters, row[0]])
                    
                    for fila in cur2:
                        area_buffer = fila[0]
                        break

                    _sqlUp = 'UPDATE {schema}.{tbl_target} SET wkb_geometry = subquery.wkb_geometry FROM ' 

                    if type_geom == 'MULTIPOLYGON':
                        _sqlUp+= '(SELECT ST_Multi(ST_Buffer(wkb_geometry, %s, %s)) AS wkb_geometry FROM {schema}.{tbl_target} WHERE _id_temp = %s) AS subquery'
                    else:
                        _sqlUp+= '(SELECT ST_Buffer(wkb_geometry, %s, %s) AS wkb_geometry FROM {schema}.{tbl_target} WHERE _id_temp = %s) AS subquery'
                    
                    _sqlUp+= ' WHERE _id_temp = %s'

                    sqlUpdate = sql.SQL(_sqlUp).format(
                        schema = sql.Identifier(GEOETL_DB["schema"]),
                        tbl_target = sql.Identifier(table_name_target)
                        )

                    cur2.execute(sqlUpdate, [radius_buffer, style_parameters, row[0], row[0]])
                    conn.commit()

                    if increasement == '+':
                        if row[2] - area_buffer <= 0:
                            noBreak = False
                            break

                    elif increasement == '-':
                        if row[2] - area_buffer >= 0:
                            noBreak = False
                            break
        cur2.close()

        sqlDropCol = sql.SQL('ALTER TABLE {schema}.{tbl_target} DROP COLUMN _id_temp;').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target)
        )

        cur.execute(sqlDropCol)
        conn.commit()

    if type_geom.startswith('MULTI'):
        tg = 'MULTIPOLYGON'
    else:
        tg = 'POLYGON'

    sqlAlter_ = 'ALTER TABLE {schema}.{tbl_target} ALTER COLUMN wkb_geometry TYPE geometry({type_geom},{epsg}) USING ST_SetSRID({multi}(wkb_geometry), {epsg})'
    
    sqlAlter = sql.SQL(sqlAlter_).format(
                schema = sql.Identifier(GEOETL_DB["schema"]),
                tbl_target = sql.Identifier(table_name_target),
                multi = sql.SQL(multi),
                type_geom = sql.SQL(tg),
                epsg = sql.SQL(str(srid)))
    
    cur.execute(sqlAlter)
    conn.commit()

    conn.close()
    cur.close() 

    return [table_name_target]

def input_SqlServer(dicc):

    table_name = dicc['id']

    db  = Connection.objects.get(name = dicc['db'])

    params = json.loads(db.connection_params)

    def connect_sqlserver():
        return pymssql.connect(params['server-sql-server'], params['username-sql-server'], params['password-sql-server'], params['db-sql-server'], params['db-sql-server'], tds_version = params["tds-version-sql-server"])

    conn_source_sqlserver = connect_sqlserver()
    cursor_source = conn_source_sqlserver.cursor(as_dict=True)

    if dicc['checkbox'] == 'true':
        _sql = "SELECT name AS COLUMN_NAME, system_type_name AS DATA_TYPE FROM sys.dm_exec_describe_first_result_set ('%s', NULL, 0) ;" % (dicc['sql'].replace("'", "''"))

    else:
        _sql = "SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = '%s' AND TABLE_NAME  = '%s'" % (dicc['schema-name'], dicc['table-name'])
  
    cursor_source.execute(_sql)

    strColumns = ''
    columns = []
    data_types = []
    geometry = None

    for row in cursor_source:
        columns.append(row['COLUMN_NAME'])
        data_types.append(row['DATA_TYPE'])
        if row['DATA_TYPE'] != 'geometry' and row['DATA_TYPE'] != 'geography':
            strColumns = strColumns + row['COLUMN_NAME'] + ', '
        else:
            strColumns = strColumns + row['COLUMN_NAME'] + '.STAsText() AS '+row['COLUMN_NAME']+', '+row['COLUMN_NAME']+'.STSrid AS SRID, '
            columns.append('SRID')
            data_types.append('int')
            
    cursor_source.close()
    
    if dicc['checkbox'] == 'true':
        sql_df = "SELECT TOP 1 %s FROM (%s) a" % (strColumns[:-2], dicc['sql'])

    else:
        sql_df = 'SELECT TOP 1 %s FROM %s.%s.%s' % (strColumns[:-2], params['db-sql-server'], dicc['schema-name'], dicc['table-name'])
    
    os.environ['TDSVER'] = params["tds-version-sql-server"]
    
    """conn_string_source = "mssql+pymssql://%s:%s@%s/%s" % (params['username-sql-server'], params['password-sql-server'], params['server-sql-server'], params['db-sql-server'])
    db_source = create_engine(conn_string_source)
    conn_source = db_source.connect()"""

    df = pd.read_sql(sql_df, con = conn_source_sqlserver)

    _decimals = ['decimal', 'numeric', 'float', 'real', 'money', 'smallmoney']
    _integers = ['int', 'bigint', 'smallint', 'tinyint', 'bit']
    _text = ['char', 'varchar', 'nchar', 'nvarchar']
    _date = ['date', 'datetime', 'datetime2', 'datetimeoffset', 'smalldatetime', 'time']
    _geo = ['geography', 'geometry']

    convert_dict = {}

    for i in range (0, len(columns)):
        
        if data_types[i] in _integers:
            convert_dict[columns[i]] = 'int64'
            if not df.iloc[0][columns[i]]:
                df.iloc[0, df.columns.get_loc(columns[i])] = np.nan_to_num(np.nan)
                

        elif data_types[i] in _decimals:
            convert_dict[columns[i]] = 'float64'
            if not df.iloc[0][columns[i]]:
                df.iloc[0, df.columns.get_loc(columns[i])] = np.nan_to_num(np.nan)

        elif data_types[i] in _text:
            convert_dict[columns[i]] = 'string'
            if not df.iloc[0][columns[i]]:
                df.iloc[0, df.columns.get_loc(columns[i])] = ''

        elif data_types[i] in _geo:
            convert_dict[columns[i]] = 'string'
            geometry = columns[i]
            if not df.iloc[0][columns[i]]:
                df.iloc[0, df.columns.get_loc(columns[i])] = ''

        elif data_types[i] in _date:
            convert_dict[columns[i]] = 'datetime64[ns]'
            if not df.iloc[0][columns[i]]:
                df.iloc[0, df.columns.get_loc(columns[i])] = np.nan_to_num(np.nan)
        else:
            convert_dict[columns[i]] = 'string'
            if not df.iloc[0][columns[i]]:
                df.iloc[0, df.columns.get_loc(columns[i])] = ''

    df = df.astype(convert_dict)
    
    conn_string_target= 'postgresql://'+GEOETL_DB['user']+':'+GEOETL_DB['password']+'@'+GEOETL_DB['host']+':'+GEOETL_DB['port']+'/'+GEOETL_DB['database']
    db_target = create_engine(conn_string_target)
    conn_target = db_target.connect()

    df.to_sql(table_name, con=conn_target, schema= GEOETL_DB['schema'], if_exists='replace', index=False)

    #conn_source.close()
    #db_source.dispose()

    if dicc['checkbox'] == 'true':
        source = "(%s) a" % dicc['sql']

    else:
        source = '%s.%s.%s' % (params['db-sql-server'], dicc['schema-name'], dicc['table-name'])

    _sql = 'SELECT %s FROM %s' % (strColumns[:-2], source)
    rows_total = etl_progress.sqlserver_rows(connect_sqlserver, source)
    
    cursor_source = conn_source_sqlserver.cursor(as_dict=True)

    cursor_source.execute(_sql)

    count = 1

    for done, row in enumerate(cursor_source):

        etl_cancel.report(done, rows_total)
        
        for j in row:
            if convert_dict[j] == 'string' and row[j]:
                try:
                    row[j] = row[j].replace("\x00", "\uFFFD")
                except:
                    pass

        df_tar = pd.DataFrame([row])

        if count == 1:
            df_tar.to_sql(table_name, con=conn_target, schema= GEOETL_DB['schema'], if_exists='replace', index=False)
            count +=1
        else:
            df_tar.to_sql(table_name, con=conn_target, schema= GEOETL_DB['schema'], if_exists='append', index=False)
        
            
    
    conn_target.close()
    db_target.dispose()

    conn_source_sqlserver.close()

    if geometry:

        type_geom = ''
        srid = 0

        conn_tgt = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
        cur_tgt = conn_tgt.cursor()

        sqlTypeGeom = sql.SQL("SELECT split_part({geomAttr},' (', 1) FROM {schema}.{tbl_target} WHERE {geomAttr} is not null GROUP BY split_part({geomAttr},' (', 1);").format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name),
            geomAttr = sql.Identifier(geometry))

        cur_tgt.execute(sqlTypeGeom)
        conn_tgt.commit()

        for row in cur_tgt:
            if type_geom == '':
                type_geom = row[0]
            else:
                type_geom = 'GEOMETRY'

        sqlSRID =  sql.SQL("SELECT {srid} FROM {schema}.{tbl_target} WHERE {srid} is not null GROUP BY {srid} ;").format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name),
            srid = sql.Identifier('SRID'))

        cur_tgt.execute(sqlSRID)
        conn_tgt.commit()

        for row in cur_tgt:
            if srid == 0:
                srid = row[0]
            else:
                srid = 0

        sqlAlter_ = 'ALTER TABLE {schema}.{tbl_target} ADD COLUMN wkb_geometry geometry ({type_geom},{epsg});'
        sqlAlter = sql.SQL(sqlAlter_).format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name),
            type_geom = sql.SQL(type_geom),
            epsg = sql.SQL(str(srid)))

        cur_tgt.execute(sqlAlter)
        conn_tgt.commit()

        sqlUpdate_ = 'UPDATE {schema}.{tbl_target} SET wkb_geometry = ST_GEOMFROMTEXT({geomAttr}) ;'
        sqlUpdate = sql.SQL(sqlUpdate_).format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name),
            geomAttr = sql.Identifier(geometry))

        cur_tgt.execute(sqlUpdate)
        conn_tgt.commit()       

        if srid != 0:
            sqlDropColumn_ = 'ALTER TABLE {schema}.{tbl_target} DROP COLUMN {geomAttr}, DROP COLUMN "SRID";'
        else:
            sqlDropColumn_ = 'ALTER TABLE {schema}.{tbl_target} DROP COLUMN {geomAttr};'

        sqlDropColumn = sql.SQL(sqlDropColumn_).format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name),
            geomAttr = sql.Identifier(geometry))


        cur_tgt.execute(sqlDropColumn)
        conn_tgt.commit()

        cur_tgt.close()
        conn_tgt.close()

    return [table_name]

def trans_NearestNeighbor(dicc):

    attr = dicc['attr']
    tol = dicc.get('tol', '')


    table_name_source_0 = dicc['data'][0]
    table_name_source_1 = dicc['data'][1]

    table_name_target_matched = dicc['id']+'_0'
    table_name_target_0_not_used = dicc['id']+'_1'
    table_name_target_1_not_used = dicc['id']+'_2'

    output = [table_name_target_matched, table_name_target_0_not_used, table_name_target_1_not_used]

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    schemas =[]

    for table_name in dicc['data']:

        sqlDatetype = 'SELECT column_name from information_schema.columns '
        sqlDatetype += 'where table_schema = %s and table_name = %s '
        cur.execute(sql.SQL(sqlDatetype).format(
        ),[GEOETL_DB["schema"], table_name])
        conn.commit()

        sc =[]
        for row in cur:
            sc.append(row[0])
        schemas.append(sc)

        cur.execute(sql.SQL('ALTER TABLE {schema}.{tbl} ADD COLUMN "_id_temp" SERIAL; ').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl = sql.Identifier(table_name)
        ))

        cur.execute(sql.SQL('CREATE INDEX IF NOT EXISTS "{tbl}_geom_idx" ON {schema}."{tbl}" USING GIST (wkb_geometry);').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl = sql.SQL(table_name)
        ))

    schemaList =[]
    schema = ''

    schemaListA0 =[]
    schemaA0 = ''

    schemaListA1 =[]
    schemaA1 = ''

    for name in schemas[0]:
        schemaList.append(name)
        schemaListA0.append(name)
        if schema == '':
            schema = 'A0.{}'
            schemaA0 = 'A0.{}'
        else:
            schema = schema + ', A0.{}'
            schemaA0 = schemaA0 + ', A0.{}'

    for name in schemas[1]:
        schemaListA1.append(name)
        if name not in schemaList:
            schemaList.append(name)
            schema = schema + ', A1.{}'

        if schemaA1 == '':
            schemaA1 = 'A1.{}'
        else:
            schemaA1 = schemaA1 + ', A1.{}'

    for out in output:

        sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
            sql.Identifier(GEOETL_DB["schema"]),
            sql.Identifier(out))
        
        cur.execute(sqlDrop)
        conn.commit()
        
    if attr == '' and tol == '':

        sqlMatched_ = """CREATE TABLE {sch}.{tbl_matched} AS 
            (SELECT DISTINCT ON (A0."_id_temp")
                    """ + schema +""", 
                    ST_Distance(A0.wkb_geometry, A1.wkb_geometry) AS _distance,
                    A1."_id_temp"
                FROM 
                    {sch}.{tbl_source_0} AS A0 
                JOIN 
                    {sch}.{tbl_source_1} AS A1 ON 1=1
                ORDER BY A0._id_temp, ST_Distance(A0.wkb_geometry, A1.wkb_geometry) )"""

        sqlMatched = sql.SQL(sqlMatched_).format(
                sch = sql.Identifier(GEOETL_DB["schema"]),
                tbl_matched = sql.Identifier(table_name_target_matched),
                *[sql.Identifier(field) for field in schemaList],
                tbl_source_0 = sql.Identifier(table_name_source_0),
                tbl_source_1 = sql.Identifier(table_name_source_1),
            )
        cur.execute(sqlMatched)
        conn.commit()

        sqlNotJoin1_ = """CREATE TABLE {sch}.{tbl_} AS 
            (
                SELECT 
                    """ + schemaA0 +"""
                FROM 
                    {sch}.{tbl_source_0} AS A0 

                WHERE A0."_id_temp" IS NULL
            )"""

        sqlNotJoin1 = sql.SQL(sqlNotJoin1_).format(
                sch = sql.Identifier(GEOETL_DB["schema"]),
                tbl_ = sql.Identifier(table_name_target_0_not_used),
                *[sql.Identifier(field) for field in schemaListA0],
                tbl_source_0 = sql.Identifier(table_name_source_0)
            )
        
        cur.execute(sqlNotJoin1)
        conn.commit()


        sqlNotJoin2_ = """CREATE TABLE {sch}.{tbl_} AS 
            (SELECT 
                """ + schemaA1 +"""
            FROM 
                {sch}.{tbl_source_1} AS A1
            WHERE A1."_id_temp" NOT IN
                (SELECT 
                    _id_temp
                FROM
                    {sch}.{tbl_matched}
                )
            ) """

        sqlNotJoin2 = sql.SQL(sqlNotJoin2_).format(
                sch = sql.Identifier(GEOETL_DB["schema"]),
                tbl_ = sql.Identifier(table_name_target_1_not_used),
                *[sql.Identifier(field) for field in schemaListA1],
                tbl_source_1 = sql.Identifier(table_name_source_1),
                tbl_matched = sql.Identifier(table_name_target_matched)
            )
        
        cur.execute(sqlNotJoin2)
        conn.commit()

        sqlDropCol = sql.SQL('ALTER TABLE {schema}.{tbl_target} DROP COLUMN _id_temp;').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target_matched)
        )

        cur.execute(sqlDropCol)
        conn.commit()


    elif attr != '' and tol == '':
        sqlMatched_ = """CREATE TABLE {sch}.{tbl_matched} AS 
            (SELECT
                """ +schema.replace('A0.', '').replace('A1.', '') +""",
                _distance 
            FROM (
                SELECT 
                    """ + schema +""", 
                    ST_Distance(A0.wkb_geometry, A1.wkb_geometry) AS _distance,
                    ROW_NUMBER() OVER (PARTITION BY A0._id_temp ORDER BY ST_Distance(A0.wkb_geometry, A1.wkb_geometry)) AS rn
                FROM 
                    {sch}.{tbl_source_0} AS A0 
                LEFT JOIN 
                    {sch}.{tbl_source_1} AS A1 ON A0.{attr} = A1.{attr}
                WHERE A1.{attr} IS NOT NULL
            ) AS subconsulta
            WHERE rn = 1)"""

        sqlMatched = sql.SQL(sqlMatched_).format(
                sch = sql.Identifier(GEOETL_DB["schema"]),
                tbl_matched = sql.Identifier(table_name_target_matched),
                *[sql.Identifier(field) for field in schemaList],
                *[sql.Identifier(field) for field in schemaList],
                tbl_source_0 = sql.Identifier(table_name_source_0),
                tbl_source_1 = sql.Identifier(table_name_source_1),
                attr = sql.Identifier(attr)
            )
        cur.execute(sqlMatched)
        conn.commit()

        sqlNotJoin1_ = """CREATE TABLE {sch}.{tbl_} AS 
            (
                SELECT 
                    """ + schemaA0 +"""
                FROM 
                    {sch}.{tbl_source_0} AS A0 
                LEFT JOIN 
                    {sch}.{tbl_source_1} AS A1 ON A0.{attr} = A1.{attr}
                WHERE A1.{attr} IS NULL
            )"""

        sqlNotJoin1 = sql.SQL(sqlNotJoin1_).format(
                sch = sql.Identifier(GEOETL_DB["schema"]),
                tbl_ = sql.Identifier(table_name_target_0_not_used),
                *[sql.Identifier(field) for field in schemaListA0],
                tbl_source_0 = sql.Identifier(table_name_source_0),
                tbl_source_1 = sql.Identifier(table_name_source_1),
                attr = sql.Identifier(attr)
            )
        
        cur.execute(sqlNotJoin1)
        conn.commit()

        sqlNotJoin2_ = """CREATE TABLE {sch}.{tbl_} AS 
            (
                SELECT 
                    """ + schemaA1 +"""
                FROM 
                    {sch}.{tbl_source_0} AS A0 
                RIGHT JOIN 
                    {sch}.{tbl_source_1} AS A1 ON A0.{attr} = A1.{attr}
                WHERE A0.{attr} IS NULL
            ) """

        sqlNotJoin2 = sql.SQL(sqlNotJoin2_).format(
                sch = sql.Identifier(GEOETL_DB["schema"]),
                tbl_ = sql.Identifier(table_name_target_1_not_used),
                *[sql.Identifier(field) for field in schemaListA1],
                tbl_source_0 = sql.Identifier(table_name_source_0),
                tbl_source_1 = sql.Identifier(table_name_source_1),
                attr = sql.Identifier(attr)
            )
        
        cur.execute(sqlNotJoin2)
        conn.commit()

    elif attr == '' and tol != '':

        sqlMatched_ = """CREATE TABLE {sch}.{tbl_matched} AS 
            (SELECT DISTINCT ON (A0."_id_temp")
                    """ + schema +""", 
                    ST_Distance(A0.wkb_geometry, A1.wkb_geometry) AS _distance,
                    A0."_id_temp" AS _id_temp_a0,
                    A1."_id_temp" AS _id_temp_a1
                FROM 
                    {sch}.{tbl_source_0} AS A0 
                JOIN 
                    {sch}.{tbl_source_1} AS A1 
                ON 
                    ST_DWithin(A0.wkb_geometry, A1.wkb_geometry, {tol})
                ORDER BY 
                    A0._id_temp, ST_Distance(A0.wkb_geometry, A1.wkb_geometry) )"""

        sqlMatched = sql.SQL(sqlMatched_).format(
                sch = sql.Identifier(GEOETL_DB["schema"]),
                tbl_matched = sql.Identifier(table_name_target_matched),
                *[sql.Identifier(field) for field in schemaList],
                tbl_source_0 = sql.Identifier(table_name_source_0),
                tbl_source_1 = sql.Identifier(table_name_source_1),
                tol = sql.SQL(tol)
            )
        cur.execute(sqlMatched)
        conn.commit()

        sqlNotJoin1_ = """CREATE TABLE {sch}.{tbl_} AS 
            (SELECT 
                """ + schemaA0 +"""
            FROM 
                {sch}.{tbl_source_0} AS A0
            WHERE A0."_id_temp" NOT IN
                (SELECT 
                    _id_temp_a0
                FROM
                    {sch}.{tbl_matched}
                )
            ) """

        sqlNotJoin1 = sql.SQL(sqlNotJoin1_).format(
                sch = sql.Identifier(GEOETL_DB["schema"]),
                tbl_ = sql.Identifier(table_name_target_0_not_used),
                *[sql.Identifier(field) for field in schemaListA0],
                tbl_source_0 = sql.Identifier(table_name_source_0),
                tbl_matched = sql.Identifier(table_name_target_matched)
            )
        
        cur.execute(sqlNotJoin1)
        conn.commit()

        sqlNotJoin2_ = """CREATE TABLE {sch}.{tbl_} AS 
            (SELECT 
                """ + schemaA1 +"""
            FROM 
                {sch}.{tbl_source_1} AS A1
            WHERE A1."_id_temp" NOT IN
                (SELECT 
                    _id_temp_a1
                FROM
                    {sch}.{tbl_matched}
                )
            ) """

        sqlNotJoin2 = sql.SQL(sqlNotJoin2_).format(
                sch = sql.Identifier(GEOETL_DB["schema"]),
                tbl_ = sql.Identifier(table_name_target_1_not_used),
                *[sql.Identifier(field) for field in schemaListA1],
                tbl_source_1 = sql.Identifier(table_name_source_1),
                tbl_matched = sql.Identifier(table_name_target_matched)
            )
        
        cur.execute(sqlNotJoin2)
        conn.commit()

        sqlDropCol = sql.SQL('ALTER TABLE {schema}.{tbl_target} DROP COLUMN _id_temp_a0, DROP COLUMN _id_temp_a1;').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target_matched)
        )

        cur.execute(sqlDropCol)
        conn.commit()


    elif attr != '' and tol != '':

        sqlMatched_ = """CREATE TABLE {sch}.{tbl_matched} AS 
            (SELECT
                """ + schema.replace('A0.', '').replace('A1.', '') + """,
                _distance, 
                _id_temp_a0, 
                _id_temp_a1
            FROM (
                SELECT 
                    """ + schema +""", 
                    ST_Distance(A0.wkb_geometry, A1.wkb_geometry) AS _distance,
                    ROW_NUMBER() OVER (PARTITION BY A0._id_temp ORDER BY ST_Distance(A0.wkb_geometry, A1.wkb_geometry)) AS rn,
                    A0."_id_temp" AS _id_temp_a0,
                    A1."_id_temp" AS _id_temp_a1
                FROM 
                    {sch}.{tbl_source_0} AS A0 
                LEFT JOIN 
                    {sch}.{tbl_source_1} AS A1 ON A0.{attr} = A1.{attr}
                WHERE ST_DWithin(A0.wkb_geometry, A1.wkb_geometry, {tol}) AND A1.{attr} IS NOT NULL
            ) AS subconsulta
            WHERE rn = 1)"""

        sqlMatched = sql.SQL(sqlMatched_).format(
                sch = sql.Identifier(GEOETL_DB["schema"]),
                tbl_matched = sql.Identifier(table_name_target_matched),
                *[sql.Identifier(field) for field in schemaList],
                *[sql.Identifier(field) for field in schemaList],
                tbl_source_0 = sql.Identifier(table_name_source_0),
                tbl_source_1 = sql.Identifier(table_name_source_1),
                attr = sql.Identifier(attr),
                tol = sql.SQL(tol)
            )
        cur.execute(sqlMatched)
        conn.commit()

        sqlNotJoin1_ = """CREATE TABLE {sch}.{tbl_} AS 
            (SELECT 
                """ + schemaA0 +"""
            FROM 
                {sch}.{tbl_source_0} AS A0
            WHERE A0."_id_temp" NOT IN
                (SELECT 
                    _id_temp_a0
                FROM
                    {sch}.{tbl_matched}
                )
            ) """

        sqlNotJoin1 = sql.SQL(sqlNotJoin1_).format(
                sch = sql.Identifier(GEOETL_DB["schema"]),
                tbl_ = sql.Identifier(table_name_target_0_not_used),
                *[sql.Identifier(field) for field in schemaListA0],
                tbl_source_0 = sql.Identifier(table_name_source_0),
                tbl_matched = sql.Identifier(table_name_target_matched)
            )
        
        cur.execute(sqlNotJoin1)
        conn.commit()

        sqlNotJoin2_ = """CREATE TABLE {sch}.{tbl_} AS 
            (SELECT 
                """ + schemaA1 +"""
            FROM 
                {sch}.{tbl_source_1} AS A1
            WHERE A1."_id_temp" NOT IN
                (SELECT 
                    _id_temp_a1
                FROM
                    {sch}.{tbl_matched}
                )
            ) """

        sqlNotJoin2 = sql.SQL(sqlNotJoin2_).format(
                sch = sql.Identifier(GEOETL_DB["schema"]),
                tbl_ = sql.Identifier(table_name_target_1_not_used),
                *[sql.Identifier(field) for field in schemaListA1],
                tbl_source_1 = sql.Identifier(table_name_source_1),
                tbl_matched = sql.Identifier(table_name_target_matched)
            )
        
        cur.execute(sqlNotJoin2)
        conn.commit()

        sqlDropCol = sql.SQL('ALTER TABLE {schema}.{tbl_target} DROP COLUMN _id_temp_a0, DROP COLUMN _id_temp_a1;').format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target_matched)
        )

        cur.execute(sqlDropCol)
        conn.commit()

    return output


def trans_CorrectSpelling(dicc):

    attr = dicc['attr']
    lang = dicc.get('lang-option', 'es_ES')
    accent_mark = dicc.get('accent-mark', 'false')

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()
    cur_2 = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target)
        )
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('CREATE TABLE {schema}.{table_target} as (select * from {schema}.{table_source});').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        table_source = sql.Identifier(table_name_source)
    )
    cur.execute(sqlDup)
    conn.commit()

    sqlAdd = sql.SQL('ALTER TABLE {schema}.{table_target} ADD COLUMN _corrected VARCHAR, ADD COLUMN _id_temp SERIAL').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target)
    )
    cur.execute(sqlAdd)
    conn.commit()

    sqlRename = sql.SQL('SELECT {attr}, _id_temp FROM {schema}.{table_target}').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        attr = sql.Identifier(attr)
    )
    cur.execute(sqlRename)
    conn.commit()

    try:
        import enchant
    
    except:
        raise ValueError("The enchant library could not be imported.")
    
    # Seleccionar el diccionario para el idioma español
    dictionary = enchant.Dict(lang)

    for done, row in enumerate(cur):
        etl_cancel.report(done, cur.rowcount)
        if row[0]:

            if row[0] == "Calle Torero Manuel Jimenez Diaz 'Chicuelo Ii'":
                o = 0
            # Dividir el texto en palabras
            words = row[0].split()
            
            #Comprobamos que sean numeros romanos para corregirlos y esten todos en mayusculas
            roman_pattern = "^M{0,3}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})$"
            
            corrected_words = []
            for word in words:
                try:
                    if re.match(roman_pattern, word.upper()) is not None:
                        corrected_words.append(word.upper())
                    elif not dictionary.check(word):

                        #de esta manera solo corregiremos los acentos
                        if accent_mark == 'true':

                            corrected_word = dictionary.suggest(word)[0]

                            import unicodedata
                            
                            corrected_word_no_accents = ''.join(char for char in unicodedata.normalize('NFD', corrected_word) if unicodedata.category(char) != 'Mn')
                            word_no_accents = ''.join(char for char in unicodedata.normalize('NFD', word) if unicodedata.category(char) != 'Mn')

                            if corrected_word_no_accents == word_no_accents:
                                corrected_words.append(corrected_word)
                            else:
                                corrected_words.append(word)

                        else:

                            corrected_words.append(dictionary.suggest(word)[0])
                    
                    else:
                        corrected_words.append(word)
                except:
                    corrected_words.append(word)

            # Unir las palabras corregidas de nuevo en un texto
            corrected_text = ' '.join(corrected_words)

            sqlUpdate = sql.SQL('UPDATE {schema}.{table_target} SET _corrected = %s WHERE _id_temp = %s').format(
                schema = sql.Identifier(GEOETL_DB["schema"]),
                table_target = sql.Identifier(table_name_target)
            )
            cur_2.execute(sqlUpdate, [corrected_text, row[1]])
            conn.commit()

    sqlDropCol = sql.SQL('ALTER TABLE {schema}.{tbl_target} DROP COLUMN _id_temp;').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target)
    )

    cur.execute(sqlDropCol)
    conn.commit()    
    
    conn.close()
    cur.close()

    try:
        cur_2.close()
    except:
        pass

    return [table_name_target]


def trans_Cluster(dicc):
    
    option = dicc['option']
    eps = dicc['eps']
    minpoints = dicc['minpoints']
    num_clusters = dicc['number-clusters']
    max_radius = dicc['max-radius']
    attr = str(dicc.get('attr') or '-').strip() or '-'
    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    if attr != '-':
        # K-means solo pondera con un atributo numérico (cuarta dimensión); otro tipo agrupa solo por posición
        cur.execute('SELECT data_type FROM information_schema.columns WHERE table_schema = %s AND table_name = %s AND column_name = %s',
                    [GEOETL_DB["schema"], table_name_source, attr])
        row = cur.fetchone()
        if not row or row[0] not in ('smallint', 'integer', 'bigint', 'numeric', 'real', 'double precision'):
            print('Cluster %s: "%s" no es un atributo numérico; se agrupa solo por posición.' % (dicc['id'], attr))
            attr = '-'

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlDup = sql.SQL('CREATE TABLE {schema}.{table_target} as (select * from {schema}.{table_source});').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        table_source = sql.Identifier(table_name_source)
    )
    cur.execute(sqlDup)
    conn.commit()

    # Agregar columnas para cluster, distancia individual al centroide, RMSE del cluster y ID temporal
    sqlAlter = sql.SQL('ALTER TABLE {schema}.{tbl_target} ADD COLUMN IF NOT EXISTS _cluster INTEGER, ADD COLUMN IF NOT EXISTS _distance_to_centroid NUMERIC(15,3), ADD COLUMN IF NOT EXISTS _cluster_rmse NUMERIC(15,3), ADD COLUMN IF NOT EXISTS _id_temp SERIAL;').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target))
    
    cur.execute(sqlAlter)
    conn.commit()
    
    if option == 'ST_ClusterDBSCAN':

        sqlUpdate = sql.SQL(""" UPDATE {schema}.{tbl_target} 
                            SET _cluster = subquery.cluster_id 
                            FROM (
                                SELECT ST_ClusterDBSCAN(wkb_geometry, eps := {eps}, minpoints := {minpoints}) OVER () AS cluster_id, _id_temp
                                FROM {schema}.{tbl_target} 
                            ) AS subquery
                            WHERE {schema}.{tbl_target}._id_temp = subquery._id_temp; """).format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            eps = sql.SQL(str(eps)),
            minpoints = sql.SQL(str(minpoints)))
                            
    elif option == 'ST_ClusterKMeans':
        
        if int(float(max_radius)) == 0:
            max_radius = ''
        elif attr == '-':
            max_radius = ', '+max_radius
        else:
            max_radius = ', max_radius:='+max_radius
            
        if attr == '-':
            
            sqlUpdate = sql.SQL(""" UPDATE {schema}.{tbl_target} 
                            SET _cluster = subquery.cluster_id 
                            FROM (
                                SELECT ST_ClusterKMeans(wkb_geometry, {num_clusters}{max_radius}) OVER () AS cluster_id, _id_temp
                                FROM {schema}.{tbl_target} 
                            ) AS subquery
                            WHERE {schema}.{tbl_target}._id_temp = subquery._id_temp; """).format(
                schema = sql.Identifier(GEOETL_DB["schema"]),
                tbl_target = sql.Identifier(table_name_target),
                num_clusters = sql.SQL(str(num_clusters)),
                max_radius = sql.SQL(str(max_radius)))
        else:
            
            
            sqlUpdate = sql.SQL(""" UPDATE {schema}.{tbl_target} 
                            SET _cluster = subquery.cluster_id 
                            FROM (
                                SELECT ST_ClusterKMeans(
                                    ST_Force4D(
                                        wkb_geometry, 
                                        mvalue := {attr}
                                    ),
                                    {num_clusters}{max_radius}) OVER () AS cluster_id, _id_temp
                                FROM {schema}.{tbl_target} 
                            ) AS subquery
                            WHERE {schema}.{tbl_target}._id_temp = subquery._id_temp; """).format(
                schema = sql.Identifier(GEOETL_DB["schema"]),
                tbl_target = sql.Identifier(table_name_target),
                num_clusters = sql.SQL(str(num_clusters)),
                attr = sql.Identifier(attr),
                max_radius = sql.SQL(str(max_radius)))

    cur.execute(sqlUpdate)
    conn.commit()
    
    # Calcular la distancia individual de cada punto al centroide Y el RMSE del cluster
    # Considera tanto la distancia espacial como el valor del atributo si se usó mvalue
    if option == 'ST_ClusterKMeans' and attr != '-':
        # Para K-Means con atributo (mvalue), calcular ambos valores combinando espacial + atributo
        sqlDistances = sql.SQL(""" 
            UPDATE {schema}.{tbl_target} 
            SET _distance_to_centroid = ROUND(cluster_stats.individual_distance::numeric, 3),
                _cluster_rmse = ROUND(cluster_stats.cluster_rmse::numeric, 3)
            FROM (
                WITH cluster_centroids AS (
                    SELECT 
                        _cluster,
                        ST_Centroid(ST_Union(wkb_geometry)) AS geom_centroid,
                        AVG({attr}::DOUBLE PRECISION) AS attr_centroid,
                        MIN({attr}::DOUBLE PRECISION) as attr_min,
                        MAX({attr}::DOUBLE PRECISION) as attr_max
                    FROM {schema}.{tbl_target}
                    WHERE _cluster IS NOT NULL
                    GROUP BY _cluster
                ),
                cluster_distances AS (
                    SELECT 
                        t._cluster,
                        t._id_temp,

                        -- Calcular distancia multidimensional normalizada
                        SQRT(
                            POWER(ST_Distance(t.wkb_geometry, cc.geom_centroid), 2) + 
                            POWER(
                                (t.{attr}::DOUBLE PRECISION - cc.attr_centroid) * 
                                CASE 
                                    WHEN (cc.attr_max - cc.attr_min) > 0 
                                    THEN 100.0 / (cc.attr_max - cc.attr_min)  -- Normalizar a escala ~100
                                    ELSE 1.0 
                                END, 
                                2
                            )
                        ) AS individual_distance
                    FROM {schema}.{tbl_target} t
                    JOIN cluster_centroids cc ON t._cluster = cc._cluster
                    WHERE t._cluster IS NOT NULL
                ),
                cluster_rmse AS (
                    SELECT 
                        _cluster,
                        SQRT(AVG(POWER(individual_distance, 2))) AS cluster_rmse
                    FROM cluster_distances
                    GROUP BY _cluster
                )
                SELECT 
                    cd._id_temp,
                    cd.individual_distance,
                    cr.cluster_rmse
                FROM cluster_distances cd
                JOIN cluster_rmse cr ON cd._cluster = cr._cluster
            ) AS cluster_stats
            WHERE {schema}.{tbl_target}._id_temp = cluster_stats._id_temp;
        """).format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target),
            attr = sql.Identifier(attr))
    else:
        # Para DBSCAN o K-Means sin atributo, calcular ambos valores solo espaciales
        sqlDistances = sql.SQL(""" 
            UPDATE {schema}.{tbl_target} 
            SET _distance_to_centroid = ROUND(cluster_stats.individual_distance::numeric, 3),
                _cluster_rmse = ROUND(cluster_stats.cluster_rmse::numeric, 3)
            FROM (
                WITH cluster_centroids AS (
                    SELECT 
                        _cluster,
                        ST_Centroid(ST_Union(wkb_geometry)) AS centroid
                    FROM {schema}.{tbl_target}
                    WHERE _cluster IS NOT NULL
                    GROUP BY _cluster
                ),
                cluster_distances AS (
                    SELECT 
                        t._cluster,
                        t._id_temp,
                        ST_Distance(t.wkb_geometry, cc.centroid) AS individual_distance
                    FROM {schema}.{tbl_target} t
                    JOIN cluster_centroids cc ON t._cluster = cc._cluster
                    WHERE t._cluster IS NOT NULL
                ),
                cluster_rmse AS (
                    SELECT 
                        _cluster,
                        SQRT(AVG(POWER(individual_distance, 2))) AS cluster_rmse
                    FROM cluster_distances
                    GROUP BY _cluster
                )
                SELECT 
                    cd._id_temp,
                    cd.individual_distance,
                    cr.cluster_rmse
                FROM cluster_distances cd
                JOIN cluster_rmse cr ON cd._cluster = cr._cluster
            ) AS cluster_stats
            WHERE {schema}.{tbl_target}._id_temp = cluster_stats._id_temp;
        """).format(
            schema = sql.Identifier(GEOETL_DB["schema"]),
            tbl_target = sql.Identifier(table_name_target))
    
    cur.execute(sqlDistances)
    conn.commit()
    

    
    sqlDropCol = sql.SQL('ALTER TABLE {schema}.{tbl_target} DROP COLUMN _id_temp;').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        tbl_target = sql.Identifier(table_name_target)
    )

    cur.execute(sqlDropCol)
    conn.commit()   

    conn.close()
    cur.close()

    return [table_name_target]


def trans_Voronoi(dicc):
    
    tolerance = dicc.get('tolerance', '0.0')
    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    """sqlDup = sql.SQL('CREATE TABLE {schema}.{table_target} AS (SELECT ST_VoronoiPolygons(wkb_geometry, {tolerance}) as wkb_geometry from {schema}.{table_source});').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        tolerance = sql.SQL(str(tolerance)),
        table_source = sql.Identifier(table_name_source)
    )"""
    sqlDup = sql.SQL('''
        CREATE TABLE {schema}.{table_target} AS (
            WITH voronoi AS (
                SELECT (ST_Dump(ST_VoronoiPolygons(wkb_geometry, {tolerance}))).geom AS geom
                FROM {schema}.{table_source}
            )
            SELECT ST_Multi(ST_Collect(geom)) AS wkb_geometry
            FROM voronoi
            WHERE ST_GeometryType(geom) = 'ST_Polygon'
        );
    ''').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_target = sql.Identifier(table_name_target),
        tolerance = sql.SQL(str(tolerance)),
        table_source = sql.Identifier(table_name_source)
    )
    cur.execute(sqlDup)
    conn.commit()
    
    srid, type_geom = get_type_n_srid(table_name_source)

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlAlter = sql.SQL('ALTER TABLE {schema}.{table_name} ALTER COLUMN wkb_geometry TYPE Geometry(MultiPolygon, {srid})').format(
        schema = sql.Identifier(GEOETL_DB["schema"]),
        table_name = sql.Identifier(table_name_target),
        srid = sql.SQL(str(srid))
    )

    cur.execute(sqlAlter)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]


def trans_Stats(dicc):

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']

    attr = dicc['attr']
    groupby = dicc['group-by-attr']

    conn = psycopg2.connect(user = GEOETL_DB["user"], password = GEOETL_DB["password"], host = GEOETL_DB["host"], port = GEOETL_DB["port"], database = GEOETL_DB["database"])
    cur = conn.cursor()

    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    cur.execute("""
        SELECT data_type
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s AND column_name = %s
    """, (GEOETL_DB["schema"], table_name_source, attr))
    result = cur.fetchone()
    if result:
        data_type = result[0]
    else:
        raise ValueError(f"No se encontró el atributo {attr} en la tabla {table_name_source}")

    is_timestamp = data_type in ('timestamp without time zone', 'timestamp with time zone')

    stats_queries = []
    if is_timestamp:
        stats_queries.append(f"MAX({attr}) AS _max")
        stats_queries.append(f"MIN({attr}) AS _min")
        stats_queries.append(f"COUNT({attr}) AS _count")
        stats_queries.append(f"NULL::numeric AS _sum")
        stats_queries.append(f"NULL::numeric AS _mean")
        stats_queries.append(f"NULL::numeric AS _median")
        stats_queries.append(f"NULL::numeric AS _mode")
        stats_queries.append(f"NULL::numeric AS _desv")
    else:
        stats_queries.append(f"MAX({attr}) AS _max")
        stats_queries.append(f"MIN({attr}) AS _min")
        stats_queries.append(f"COUNT({attr}) AS _count")
        stats_queries.append(f"SUM({attr}) AS _sum")
        stats_queries.append(f"AVG({attr}) AS _mean")
        stats_queries.append(f"PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY {attr}) AS _median")
        stats_queries.append(f"MODE() WITHIN GROUP (ORDER BY {attr}) AS _mode")
        stats_queries.append(f"STDDEV({attr}) AS _desv")

    _sql = "CREATE TABLE {}.{} AS SELECT {} FROM {}.{}"
    
    if groupby != '-':
        stats_queries.append(f"{groupby}")
    
    stats_sql = ", ".join(stats_queries)
    
    sqlCreate = sql.SQL(
        _sql
    ).format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target),
        sql.SQL(stats_sql),
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_source),
        sql.Identifier(groupby)
    )
    
    if groupby != '-':
        sqlCreate = sqlCreate + sql.SQL(" GROUP BY {}").format(sql.Identifier(groupby))

    cur.execute(sqlCreate)
    conn.commit()   

    conn.close()
    cur.close()

    return [table_name_target]

def trans_LineEndPoints(dicc):
    import psycopg2
    from psycopg2 import sql

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']
    
    conn = psycopg2.connect(
        user=GEOETL_DB["user"],
        password=GEOETL_DB["password"],
        host=GEOETL_DB["host"],
        port=GEOETL_DB["port"],
        database=GEOETL_DB["database"]
    )
    cur = conn.cursor()

    # Eliminar la tabla de destino si existe
    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target)
    )
    cur.execute(sqlDrop)
    conn.commit()

    sqlCreate = sql.SQL("""
        CREATE TABLE {}.{} AS
        SELECT *,
            ROUND(ST_X(ST_StartPoint(ST_LineMerge("wkb_geometry")))::NUMERIC, 3) AS _xini,
            ROUND(ST_Y(ST_StartPoint(ST_LineMerge("wkb_geometry")))::NUMERIC, 3) AS _yini,
            ROUND(ST_X(ST_EndPoint(ST_LineMerge("wkb_geometry")))::NUMERIC, 3) AS _xend,
            ROUND(ST_Y(ST_EndPoint(ST_LineMerge("wkb_geometry")))::NUMERIC, 3) AS _yend
        FROM {}.{};
    """).format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target),
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_source)
    )

    cur.execute(sqlCreate)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]


def trans_CalcLength(dicc):
    import psycopg2
    from psycopg2 import sql

    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']
    
    conn = psycopg2.connect(
        user=GEOETL_DB["user"],
        password=GEOETL_DB["password"],
        host=GEOETL_DB["host"],
        port=GEOETL_DB["port"],
        database=GEOETL_DB["database"]
    )
    cur = conn.cursor()

    # Eliminar la tabla de destino si existe
    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    sqlCreate = sql.SQL("""
        CREATE TABLE {}.{} AS
        SELECT *,
            ROUND(ST_Length("wkb_geometry")::NUMERIC, 3) AS _length
        FROM {}.{};
    """).format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target),
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_source)
    )

    cur.execute(sqlCreate)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]


def input_PadronAtm(dicc):
    """
    Descarga el padrón de habitantes (altas) desde el API de ATM/Maggioli.

    El API limita el número de peticiones por periodo (HTTP 429). Todas las
    peticiones se reintentan con espera ante 429, 5xx y errores de red, y
    renuevan el token ante 401. Si el listado no se puede completar se lanza
    una excepción en lugar de devolver una descarga parcial.
    """
    import threading
    from concurrent.futures import wait as futures_wait, FIRST_COMPLETED

    try:
        api = Connection.objects.get(name=dicc['api'])
        conn_params = json.loads(api.connection_params)
    except Exception as e:
        raise Exception(f"Padrón ATM: error al obtener las credenciales de la conexión '{dicc.get('api')}': {e}")

    table_name = dicc['id']
    entorno = (conn_params.get('entorno') or 'PRO').upper()
    if entorno == 'PRE':
        base_url = 'https://pre-pmcloudserver.atm-maggioli.es'
    else:
        base_url = 'https://pmcloudserver.atm-maggioli.es'
    url_auth = f"{base_url}/api/auth/login"
    url_list = f"{base_url}/padron/api/habitante/GetList/"
    url_detalle = f"{base_url}/padron/api/habitante/GetPorDocumento/{{}}"
    credenciales = {
        'email': conn_params.get('email', ''),
        'password': conn_params.get('password', ''),
        'idacceso': conn_params.get('idacceso', '') or conn_params.get('id_acceso', ''),
    }

    PAGE_LENGTH = 1000
    MAX_WORKERS = 3              # el API limita peticiones por periodo: poca concurrencia
    MAX_INTENTOS = 30            # por petición (429 incluidos)
    ESPERA_429_INICIAL = 30      # segundos; se duplica hasta ESPERA_429_MAX
    ESPERA_429_MAX = 300
    TOKEN_MARGEN = 600           # renovar el token 10 min antes de que caduque

    # Estado compartido entre hilos: token y pausa global por límite de peticiones
    estado = {'token': None, 'expiry': 0, 'pausa_hasta': 0.0, 'cancelado': False}
    lock = threading.Lock()
    hilo_principal = threading.current_thread()

    def comprobar_parada():
        """Atiende el botón Detener. etl_cancel solo funciona en el hilo de la
        ejecución; los hilos de detalle se enteran por estado['cancelado']."""
        if threading.current_thread() is hilo_principal:
            try:
                etl_cancel.check()
            except etl_cancel.EtlCancelled:
                estado['cancelado'] = True
                raise
        elif estado['cancelado']:
            raise etl_cancel.EtlCancelled(etl_cancel.CANCELLED_MESSAGE)

    def dormir(segundos):
        """time.sleep interrumpible por el botón Detener."""
        fin = time.time() + segundos
        while True:
            comprobar_parada()
            resto = fin - time.time()
            if resto <= 0:
                return
            time.sleep(min(1.0, resto))

    def obtener_token():
        response = requests.post(url_auth, json=credenciales, timeout=60)
        response.raise_for_status()
        accesstoken = response.json().get("accesstoken", {}) or {}
        token = accesstoken.get("token")
        if not token:
            raise Exception("Padrón ATM: no se obtuvo el token de autenticación.")
        estado['token'] = token
        try:
            estado['expiry'] = float(accesstoken.get('expiry') or 0)
        except (TypeError, ValueError):
            estado['expiry'] = 0
        if not estado['expiry']:
            estado['expiry'] = time.time() + 6 * 3600

    def token_actual(forzar=False):
        with lock:
            if forzar or not estado['token'] or time.time() > estado['expiry'] - TOKEN_MARGEN:
                obtener_token()
            return estado['token']

    def peticion(method, url, **kwargs):
        """Petición con reintentos. Devuelve la respuesta 200 o la última respuesta/excepción."""
        espera_429 = ESPERA_429_INICIAL
        ultimo_error = None
        token_renovado = False
        for intento in range(1, MAX_INTENTOS + 1):
            # Respetar la pausa global si otro hilo ha recibido un 429
            comprobar_parada()
            pausa = estado['pausa_hasta'] - time.time()
            if pausa > 0:
                dormir(pausa)
            headers = {"Authorization": f"Bearer {token_actual()}"}
            try:
                response = requests.request(method, url, headers=headers, timeout=120, **kwargs)
            except requests.RequestException as e:
                ultimo_error = e
                dormir(min(5 * intento, 60))
                continue

            if response.status_code == 200:
                return response

            ultimo_error = f"HTTP {response.status_code}: {response.text[:200]}"
            if response.status_code == 429:
                retry_after = response.headers.get('Retry-After')
                try:
                    espera = float(retry_after) if retry_after else espera_429
                except ValueError:
                    espera = espera_429
                with lock:
                    nueva_pausa = time.time() + espera
                    if nueva_pausa > estado['pausa_hasta']:
                        estado['pausa_hasta'] = nueva_pausa
                        logger.info(f"Padrón ATM: límite de peticiones alcanzado, esperando {int(espera)} s.")
                        print(f"Padrón ATM: límite de peticiones alcanzado, esperando {int(espera)} s.")
                espera_429 = min(espera_429 * 2, ESPERA_429_MAX)
                continue
            if response.status_code == 401 and not token_renovado:
                token_actual(forzar=True)
                token_renovado = True
                continue
            if response.status_code >= 500:
                dormir(min(5 * intento, 60))
                continue
            # Otros 4xx (p. ej. 404 documento no encontrado): no se reintenta
            raise requests.HTTPError(ultimo_error, response=response)
        raise Exception(f"Padrón ATM: agotados {MAX_INTENTOS} intentos en {url}: {ultimo_error}")

    def obtener_documento(hab):
        tipodocu = hab.get('tipodocu')
        if tipodocu == '1':
            return (hab.get('dni') or '') + (hab.get('nif') or '')
        if tipodocu == '2':
            return hab.get('pasaporte')
        if tipodocu == '3':
            return (hab.get('lextr') or '') + (hab.get('dni') or '') + (hab.get('nif') or '')
        return None

    def obtener_detalle(documento):
        try:
            return documento, peticion('GET', url_detalle.format(documento)).json(), None
        except etl_cancel.EtlCancelled:
            raise
        except Exception as e:
            return documento, None, e

    SECCIONES = (('habitante', ''), ('lastmovimiento', '_lastmovimiento'),
                 ('vivienda', '_vivienda'), ('domicilio', '_domicilio'))

    def aplanar(data):
        partes = {}
        for clave, _ in SECCIONES:
            d = data.get(clave) or {}
            d = dict(d) if isinstance(d, dict) else {}
            d.pop("tabla", None)
            partes[clave] = d
        conteo = defaultdict(int)
        for d in partes.values():
            for k in d:
                conteo[k] += 1
        duplicadas = {k for k, n in conteo.items() if n > 1 and not k.startswith("id")}
        flat = {}
        for clave, sufijo in SECCIONES:
            for k, v in partes[clave].items():
                nombre = f"{k}{sufijo}" if (sufijo and k in duplicadas) else k
                if isinstance(v, (dict, list)):
                    v = json.dumps(v, ensure_ascii=False, default=str)
                flat[nombre] = v
        return flat

    token_actual(forzar=True)

    BATCH_SIZE = 500
    conn_str = f"postgresql://{GEOETL_DB['user']}:{GEOETL_DB['password']}@{GEOETL_DB['host']}:{GEOETL_DB['port']}/{GEOETL_DB['database']}"
    engine = create_engine(conn_str)
    buffer = []
    columnas_tabla = None   # columnas de la tabla destino tras el primer lote
    insertados = 0

    def q(identificador):
        return '"' + str(identificador).replace('"', '""') + '"'

    def volcar_lote():
        """Inserta el buffer. Añade a la tabla las columnas nuevas antes de insertar."""
        nonlocal columnas_tabla, insertados
        if not buffer:
            return
        df = pd.DataFrame(buffer)
        try:
            if columnas_tabla is None:
                df.to_sql(table_name, con=engine, schema=GEOETL_DB['schema'], if_exists='replace', index=False)
                columnas_tabla = set(df.columns)
            else:
                nuevas = [c for c in df.columns if c not in columnas_tabla]
                if nuevas:
                    with engine.begin() as con:
                        for col in nuevas:
                            con.exec_driver_sql(
                                f"ALTER TABLE {q(GEOETL_DB['schema'])}.{q(table_name)} ADD COLUMN IF NOT EXISTS {q(col)} text")
                    columnas_tabla.update(nuevas)
                df.to_sql(table_name, con=engine, schema=GEOETL_DB['schema'], if_exists='append', index=False)
        except Exception as e:
            raise Exception(f"Padrón ATM: error al insertar un lote de {len(df)} registros: {e}")
        insertados += len(df)
        buffer.clear()

    resumen = defaultdict(int)
    total_api = None
    start = 0

    try:
        while True:
            body = {
                "id": 1,
                "start": start,
                "length": PAGE_LENGTH,
                "sort": None,
                "order": None,
                "gettotal": True,
                "filtro": None,
                "columns": [{"name": None, "data": None}]
            }
            try:
                respuesta = peticion('POST', url_list, json=body).json()
            except Exception as e:
                raise Exception(f"Padrón ATM: error al obtener la lista de habitantes (start={start}): {e}")

            comprobar_parada()
            habitantes = respuesta.get('data', []) or []
            if total_api is None:
                total_api = respuesta.get('total')
            if not habitantes:
                break

            resumen['listado'] += len(habitantes)
            msg = f"Padrón ATM: habitantes {start}-{start + len(habitantes)} de {total_api} (insertados {insertados})"
            logger.info(msg)
            print(msg)

            documentos = []
            for hab in habitantes:
                if hab.get('bfechabaja') is True:
                    resumen['bajas'] += 1
                    continue
                documento = obtener_documento(hab)
                if documento:
                    documentos.append(documento)
                else:
                    resumen['sin_documento'] += 1

            with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
                pendientes = {executor.submit(obtener_detalle, doc) for doc in documentos}
                try:
                    while pendientes:
                        # Espera corta para poder atender el botón Detener
                        hechos, pendientes = futures_wait(pendientes, timeout=2, return_when=FIRST_COMPLETED)
                        comprobar_parada()
                        etl_cancel.report(start + len(habitantes) - len(pendientes),
                                          int(total_api) if total_api is not None else None)
                        for future in hechos:
                            documento, data, error = future.result()
                            if error is not None or not data:
                                resumen['detalle_error'] += 1
                                print(f"Padrón ATM: error con un documento: {error}")
                                continue
                            buffer.append(aplanar(data))
                            resumen['detalle_ok'] += 1
                            if len(buffer) >= BATCH_SIZE:
                                volcar_lote()
                except BaseException:
                    # Parada o error: que los hilos de detalle terminen enseguida
                    estado['cancelado'] = True
                    for future in pendientes:
                        future.cancel()
                    raise

            if len(habitantes) < PAGE_LENGTH:
                break
            start += PAGE_LENGTH

        volcar_lote()
    finally:
        engine.dispose()

    msg = (f"Padrón ATM: total API={total_api}, listado={resumen['listado']}, bajas={resumen['bajas']}, "
           f"sin documento={resumen['sin_documento']}, detalle OK={resumen['detalle_ok']}, "
           f"detalle con error={resumen['detalle_error']}, insertados={insertados}")
    logger.info(msg)
    print(msg)

    if total_api is not None and resumen['listado'] < int(total_api):
        raise Exception(f"Padrón ATM: el listado devolvió {resumen['listado']} habitantes de {total_api} declarados por el API.")
    if not insertados:
        raise Exception(f"Padrón ATM: no se ha obtenido ningún habitante (total API={total_api}).")

    return [table_name]


# Tipos SQL aceptados como magnitud numérica en geoestadística (IDW, Kriging, …).
# No se acepta text/varchar aunque el contenido “parezca” un número (p. ej. código INE).
_GEOSTAT_NUMERIC_TYPES = (
    'smallint', 'integer', 'bigint',
    'decimal', 'numeric', 'real', 'double precision',
    'float', 'float4', 'float8',
)


def assert_numeric_value_field(cur, table_name, value_field, transformer_label='geoestadístico'):
    """
    Comprueba que value_field exista en la tabla temporal y sea de tipo numérico.
    Evita la coerción silenciosa texto→número en expresiones SQL de interpolación.
    """
    sqlCheckField = sql.SQL("""
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        AND column_name = %s
    """)
    cur.execute(sqlCheckField, [GEOETL_DB["schema"], table_name, value_field])
    field_info = cur.fetchone()

    sqlNumericFields = sql.SQL("""
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        AND data_type IN (
            'smallint', 'integer', 'bigint',
            'decimal', 'numeric', 'real', 'double precision'
        )
        ORDER BY column_name
    """)
    cur.execute(sqlNumericFields, [GEOETL_DB["schema"], table_name])
    numeric_fields = cur.fetchall()
    available_fields = [f[0] for f in numeric_fields]

    if not field_info:
        raise ValueError(
            "ERROR: El campo '{field}' no existe en la tabla fuente del {label}. "
            "Campos numéricos disponibles: {available}".format(
                field=value_field,
                label=transformer_label,
                available=available_fields,
            )
        )

    data_type = (field_info[1] or '').lower()
    if data_type not in _GEOSTAT_NUMERIC_TYPES:
        raise ValueError(
            "ERROR: El campo '{field}' es de tipo '{dtype}' y no puede usarse en {label}. "
            "Se requiere un campo numérico (integer, numeric, real, double precision, …). "
            "Un texto con dígitos (p. ej. un código) no es una magnitud interpolable: "
            "convierta el tipo explícitamente con 'Cambia tipo de atributo' solo si el "
            "campo representa realmente una medida numérica. "
            "Campos numéricos disponibles: {available}".format(
                field=value_field,
                dtype=data_type,
                label=transformer_label,
                available=available_fields,
            )
        )

    return data_type


def trans_IDW(dicc):
    """
    Transformador de Interpolación IDW (Inverse Distance Weighting)
    Crea una superficie interpolada usando el método de distancia inversa ponderada
    """
    import numpy as np
    
    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']
    
    # Debug: Logging de parámetros recibidos
    print(f"[IDW DEBUG] Parámetros recibidos: {dicc}")
    
    value_field = dicc.get('value-field')
    if not value_field:
        raise ValueError("ERROR: El parámetro 'value-field' es requerido pero no fue proporcionado")
    
    power = float(dicc.get('power', 2.0))  # Exponente de la distancia (por defecto 2)
    cell_size = float(dicc.get('cell-size', 100.0))  # Tamaño de celda en unidades del SRS
    search_radius = float(dicc.get('search-radius', 1000.0))  # Radio de búsqueda
    min_points = int(dicc.get('min-points', 3))  # Mínimo número de puntos para interpolación
    
    print(f"[IDW DEBUG] value_field='{value_field}', power={power}, cell_size={cell_size}, search_radius={search_radius}, min_points={min_points}")

    conn = psycopg2.connect(user=GEOETL_DB["user"], password=GEOETL_DB["password"], 
                           host=GEOETL_DB["host"], port=GEOETL_DB["port"], 
                           database=GEOETL_DB["database"])
    cur = conn.cursor()

    # Eliminar tabla destino si existe
    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    # Obtener SRID y extent de los datos fuente
    try:
        srid, type_geom = get_type_n_srid(table_name_source)
    except:
        srid = 4326

    # Detectar el nombre del campo de geometría
    sqlGeomField = sql.SQL("""
        SELECT column_name 
        FROM information_schema.columns 
        WHERE table_schema = %s AND table_name = %s 
        AND udt_name = 'geometry'
        LIMIT 1
    """)
    cur.execute(sqlGeomField, [GEOETL_DB["schema"], table_name_source])
    geom_field_result = cur.fetchone()
    geom_field = geom_field_result[0] if geom_field_result else 'wkb_geometry'
    
    field_dtype = assert_numeric_value_field(
        cur, table_name_source, value_field, transformer_label='Interpolación IDW'
    )
    
    print(f"[IDW DEBUG] Campo de geometría detectado: '{geom_field}', Campo de valores validado: '{value_field}' (tipo={field_dtype})")
    
    # Obtener extent de los datos
    sqlExtent = sql.SQL("""
        SELECT ST_XMin(extent) as xmin, ST_YMin(extent) as ymin,
               ST_XMax(extent) as xmax, ST_YMax(extent) as ymax
        FROM (SELECT ST_Extent({geom_field}) as extent FROM {schema}.{table}) as subq
    """).format(
        geom_field=sql.Identifier(geom_field),
        schema=sql.Identifier(GEOETL_DB["schema"]),
        table=sql.Identifier(table_name_source)
    )
    cur.execute(sqlExtent)
    extent = cur.fetchone()
    
    if not extent or any(x is None for x in extent):
        raise ValueError("No se pudo obtener el extent de los datos fuente")
    
    xmin, ymin, xmax, ymax = extent
    
    # Debug: Logging del extent obtenido
    print(f"[IDW DEBUG] Extent original: xmin={xmin}, ymin={ymin}, xmax={xmax}, ymax={ymax}")

    # Crear grid de puntos para interpolación usando PostGIS
    # Expandir el extent para asegurar cobertura completa con un buffer más generoso
    buffer_size = cell_size * 2.0  # Dos veces el tamaño de celda como buffer
    xmin_expanded = xmin - buffer_size
    xmax_expanded = xmax + buffer_size
    ymin_expanded = ymin - buffer_size
    ymax_expanded = ymax + buffer_size
    
    # Debug: Logging del extent expandido
    print(f"[IDW DEBUG] Extent expandido: xmin_expanded={xmin_expanded}, ymin_expanded={ymin_expanded}, xmax_expanded={xmax_expanded}, ymax_expanded={ymax_expanded}")
    print(f"[IDW DEBUG] Buffer aplicado: {buffer_size}, Tamaño de celda: {cell_size}")
    
    # Debug: Calcular bounds del grid
    x_start = int(xmin_expanded // cell_size) * cell_size
    x_end = int(xmax_expanded // cell_size + 1) * cell_size
    y_start = int(ymin_expanded // cell_size) * cell_size  
    y_end = int(ymax_expanded // cell_size + 1) * cell_size
    
    print(f"[IDW DEBUG] Grid bounds: x_start={x_start}, x_end={x_end}, y_start={y_start}, y_end={y_end}")
    
    sqlCreateGrid = sql.SQL("""
        CREATE TABLE {schema}.{table_target} AS
        WITH grid AS (
            SELECT 
                generate_series(
                    FLOOR({xmin_expanded} / {cell_size}) * {cell_size},
                    CEIL({xmax_expanded} / {cell_size}) * {cell_size},
                    {cell_size}
                ) as x
        ),
        grid_points AS (
            SELECT 
                x, 
                generate_series(
                    FLOOR({ymin_expanded} / {cell_size}) * {cell_size},
                    CEIL({ymax_expanded} / {cell_size}) * {cell_size},
                    {cell_size}
                ) as y
            FROM grid
        ),
        idw_calc AS (
            SELECT 
                gp.x, gp.y,
                -- Crear polígono cuadrado centrado en el punto del grid
                ST_SetSRID(ST_MakePolygon(ST_MakeLine(ARRAY[
                    ST_MakePoint(gp.x - {cell_size}/2.0, gp.y - {cell_size}/2.0),
                    ST_MakePoint(gp.x + {cell_size}/2.0, gp.y - {cell_size}/2.0),
                    ST_MakePoint(gp.x + {cell_size}/2.0, gp.y + {cell_size}/2.0),
                    ST_MakePoint(gp.x - {cell_size}/2.0, gp.y + {cell_size}/2.0),
                    ST_MakePoint(gp.x - {cell_size}/2.0, gp.y - {cell_size}/2.0)
                ])), {srid}) as {geom_field},
                CASE 
                    WHEN COUNT(src.*) >= {min_points} THEN
                        ROUND(
                            (SUM(src.{value_field} / POWER(GREATEST(ST_Distance(
                                ST_SetSRID(ST_MakePoint(gp.x, gp.y), {srid}), 
                                src.{geom_field}
                            ), 0.001), {power})) / 
                            SUM(1.0 / POWER(GREATEST(ST_Distance(
                                ST_SetSRID(ST_MakePoint(gp.x, gp.y), {srid}), 
                                src.{geom_field}
                            ), 0.001), {power})))::numeric, 5
                        )
                    ELSE NULL
                END as interpolated_value
            FROM grid_points gp
            LEFT JOIN {schema}.{table_source} src ON 
                ST_DWithin(
                    ST_SetSRID(ST_MakePoint(gp.x, gp.y), {srid}), 
                    src.{geom_field}, 
                    {search_radius}
                )
                AND src.{value_field} IS NOT NULL
            GROUP BY gp.x, gp.y
        )
        SELECT 
            row_number() OVER () as id,
            x, y, {geom_field}, interpolated_value
        FROM idw_calc
        WHERE interpolated_value IS NOT NULL
    """).format(
        schema=sql.Identifier(GEOETL_DB["schema"]),
        table_target=sql.Identifier(table_name_target),
        table_source=sql.Identifier(table_name_source),
        geom_field=sql.Identifier(geom_field),
        value_field=sql.Identifier(value_field),
        xmin_expanded=sql.Literal(xmin_expanded),
        ymin_expanded=sql.Literal(ymin_expanded),
        xmax_expanded=sql.Literal(xmax_expanded),
        ymax_expanded=sql.Literal(ymax_expanded),
        cell_size=sql.Literal(cell_size),
        srid=sql.Literal(srid),
        power=sql.Literal(power),
        search_radius=sql.Literal(search_radius),
        min_points=sql.Literal(min_points)
    )
    
    cur.execute(sqlCreateGrid)
    conn.commit()

    # Establecer geometría correcta como polígono
    sqlAlter = sql.SQL('ALTER TABLE {schema}.{table_name} ALTER COLUMN {geom_field} TYPE Geometry(Polygon, {srid})').format(
        schema=sql.Identifier(GEOETL_DB["schema"]),
        table_name=sql.Identifier(table_name_target),
        geom_field=sql.Identifier(geom_field),
        srid=sql.Literal(srid)
    )
    cur.execute(sqlAlter)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]

def trans_Kriging(dicc):
    """
    Transformador de Interpolación Kriging
    Crea una superficie interpolada usando kriging ordinario
    """
    table_name_source = dicc['data'][0]
    table_name_target = dicc['id']
    value_field = dicc['value-field']
    cell_size = float(dicc.get('cell-size', 100.0))
    search_radius = float(dicc.get('search-radius', 1000.0))
    min_points = int(dicc.get('min-points', 5))
    variogram_model = dicc.get('variogram-model', 'spherical')  # spherical, exponential, gaussian

    conn = psycopg2.connect(user=GEOETL_DB["user"], password=GEOETL_DB["password"], 
                           host=GEOETL_DB["host"], port=GEOETL_DB["port"], 
                           database=GEOETL_DB["database"])
    cur = conn.cursor()

    # Eliminar tabla destino si existe
    sqlDrop = sql.SQL("DROP TABLE IF EXISTS {}.{}").format(
        sql.Identifier(GEOETL_DB["schema"]),
        sql.Identifier(table_name_target))
    cur.execute(sqlDrop)
    conn.commit()

    try:
        srid, type_geom = get_type_n_srid(table_name_source)
    except:
        srid = 4326

    # Detectar el nombre del campo de geometría
    sqlGeomField = sql.SQL("""
        SELECT column_name 
        FROM information_schema.columns 
        WHERE table_schema = %s AND table_name = %s 
        AND udt_name = 'geometry'
        LIMIT 1
    """)
    cur.execute(sqlGeomField, [GEOETL_DB["schema"], table_name_source])
    geom_field_result = cur.fetchone()
    geom_field = geom_field_result[0] if geom_field_result else 'wkb_geometry'

    assert_numeric_value_field(
        cur, table_name_source, value_field, transformer_label='Interpolación Kriging'
    )

    # Obtener datos fuente para kriging
    sqlData = sql.SQL("""
        SELECT ST_X({geom_field}) as x, ST_Y({geom_field}) as y, {value_field} as value
        FROM {schema}.{table_source}
        WHERE {value_field} IS NOT NULL AND {geom_field} IS NOT NULL
    """).format(
        schema=sql.Identifier(GEOETL_DB["schema"]),
        table_source=sql.Identifier(table_name_source),
        geom_field=sql.Identifier(geom_field),
        value_field=sql.Identifier(value_field)
    )
    cur.execute(sqlData)
    source_data = cur.fetchall()
    
    if len(source_data) < min_points:
        raise ValueError(f"Datos insuficientes para kriging. Se necesitan al menos {min_points} puntos.")

    # Obtener extent para crear grid
    sqlExtent = sql.SQL("""
        SELECT ST_XMin(extent) as xmin, ST_YMin(extent) as ymin,
               ST_XMax(extent) as xmax, ST_YMax(extent) as ymax
        FROM (SELECT ST_Extent({geom_field}) as extent FROM {schema}.{table}) as subq
    """).format(
        geom_field=sql.Identifier(geom_field),
        schema=sql.Identifier(GEOETL_DB["schema"]),
        table=sql.Identifier(table_name_source)
    )
    cur.execute(sqlExtent)
    extent = cur.fetchone()
    xmin, ymin, xmax, ymax = extent

    # Para simplificar, usaremos un kriging simple basado en la correlación espacial
    # En una implementación completa se usaría una librería como PyKrige
    # Expandir el extent para asegurar cobertura completa con un buffer más generoso
    buffer_size = cell_size * 2.0  # Dos veces el tamaño de celda como buffer
    xmin_expanded = xmin - buffer_size
    xmax_expanded = xmax + buffer_size
    ymin_expanded = ymin - buffer_size
    ymax_expanded = ymax + buffer_size
    
    sqlCreateKriging = sql.SQL("""
        CREATE TABLE {schema}.{table_target} AS
                 WITH grid AS (
             SELECT 
                 generate_series(
                     FLOOR({xmin_expanded} / {cell_size}) * {cell_size},
                     CEIL({xmax_expanded} / {cell_size}) * {cell_size},
                     {cell_size}
                 ) as x
         ),
         grid_points AS (
             SELECT 
                 x, 
                 generate_series(
                     FLOOR({ymin_expanded} / {cell_size}) * {cell_size},
                     CEIL({ymax_expanded} / {cell_size}) * {cell_size},
                     {cell_size}
                 ) as y
             FROM grid
         ),
        kriging_calc AS (
            SELECT 
                gp.x, gp.y,
                -- Crear polígono cuadrado centrado en el punto del grid
                ST_SetSRID(ST_MakePolygon(ST_MakeLine(ARRAY[
                    ST_MakePoint(gp.x - {cell_size}/2.0, gp.y - {cell_size}/2.0),
                    ST_MakePoint(gp.x + {cell_size}/2.0, gp.y - {cell_size}/2.0),
                    ST_MakePoint(gp.x + {cell_size}/2.0, gp.y + {cell_size}/2.0),
                    ST_MakePoint(gp.x - {cell_size}/2.0, gp.y + {cell_size}/2.0),
                    ST_MakePoint(gp.x - {cell_size}/2.0, gp.y - {cell_size}/2.0)
                ])), {srid}) as {geom_field},
                CASE 
                    WHEN COUNT(src.*) >= {min_points} THEN
                        -- Kriging simple usando correlación exponencial
                        ROUND(
                            (SUM(src.{value_field} * EXP(-ST_Distance(
                                ST_SetSRID(ST_MakePoint(gp.x, gp.y), {srid}), 
                                src.{geom_field}
                            ) / {search_radius})) / 
                            SUM(EXP(-ST_Distance(
                                ST_SetSRID(ST_MakePoint(gp.x, gp.y), {srid}), 
                                src.{geom_field}
                            ) / {search_radius})))::numeric, 5
                        )
                    ELSE NULL
                END as kriging_value,
                CASE 
                    WHEN COUNT(src.*) >= {min_points} THEN
                        -- Estimación de la varianza kriging (simplificada)
                        ROUND(
                            (STDDEV(src.{value_field}) * (1.0 - 
                                SUM(EXP(-2 * ST_Distance(
                                    ST_SetSRID(ST_MakePoint(gp.x, gp.y), {srid}), 
                                    src.{geom_field}
                                ) / {search_radius})) / COUNT(src.*)
                            ))::numeric, 5
                        )
                    ELSE NULL
                END as kriging_variance
            FROM grid_points gp
            LEFT JOIN {schema}.{table_source} src ON 
                ST_DWithin(
                    ST_SetSRID(ST_MakePoint(gp.x, gp.y), {srid}), 
                    src.{geom_field}, 
                    {search_radius}
                )
                AND src.{value_field} IS NOT NULL
            GROUP BY gp.x, gp.y
        )
        SELECT 
            row_number() OVER () as id,
            x, y, {geom_field}, kriging_value, kriging_variance
        FROM kriging_calc
        WHERE kriging_value IS NOT NULL
    """).format(
        schema=sql.Identifier(GEOETL_DB["schema"]),
        table_target=sql.Identifier(table_name_target),
        table_source=sql.Identifier(table_name_source),
        geom_field=sql.Identifier(geom_field),
        value_field=sql.Identifier(value_field),
        xmin_expanded=sql.Literal(xmin_expanded),
        ymin_expanded=sql.Literal(ymin_expanded),
        xmax_expanded=sql.Literal(xmax_expanded),
        ymax_expanded=sql.Literal(ymax_expanded),
        cell_size=sql.Literal(cell_size),
        srid=sql.Literal(srid),
        search_radius=sql.Literal(search_radius),
        min_points=sql.Literal(min_points)
    )
    
    cur.execute(sqlCreateKriging)
    conn.commit()

    # Establecer geometría correcta como polígono
    sqlAlter = sql.SQL('ALTER TABLE {schema}.{table_name} ALTER COLUMN {geom_field} TYPE Geometry(Polygon, {srid})').format(
        schema=sql.Identifier(GEOETL_DB["schema"]),
        table_name=sql.Identifier(table_name_target),
        geom_field=sql.Identifier(geom_field),
        srid=sql.Literal(srid)
    )
    cur.execute(sqlAlter)
    conn.commit()

    conn.close()
    cur.close()

    return [table_name_target]


# ─────────────────────────────────────────────────────────────────────────────
# output_Visualizer
# ─────────────────────────────────────────────────────────────────────────────

VISUALIZER_COLORS = [
    '#E6194B', '#3CB44B', '#4363D8', '#F58231', '#911EB4',
    '#42D4F4', '#F032E6', '#BFEF45', '#469990', '#9A6324',
    '#800000', '#AAFFC3', '#808000', '#FFD8B1', '#000075',
]

VISUALIZER_SCHEMA = 'etl_visualizer'
VISUALIZER_MAX_FEATURES = 100000


def _ensure_visualizer_schema(cur, con):
    cur.execute(
        sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(
            sql.Identifier(VISUALIZER_SCHEMA)
        )
    )
    con.commit()


def _detect_geometry_column(cur, source_schema, source_table):
    """
    Returns (geom_col_name, srid) or (None, None) if no geometry column.
    Checks geometry_columns catalog first, then information_schema as fallback.
    """
    cur.execute(
        """
        SELECT f_geometry_column, srid
        FROM geometry_columns
        WHERE f_table_schema = %s AND f_table_name = %s
        LIMIT 1
        """,
        (source_schema, source_table)
    )
    row = cur.fetchone()
    if row:
        return row[0], row[1]

    cur.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
          AND udt_name IN ('geometry', 'geography')
        LIMIT 1
        """,
        (source_schema, source_table)
    )
    row = cur.fetchone()
    if row:
        geom_col = row[0]
        cur.execute(
            sql.SQL("SELECT ST_SRID({geom}) FROM {schema}.{tbl} WHERE {geom} IS NOT NULL LIMIT 1").format(
                geom=sql.Identifier(geom_col),
                schema=sql.Identifier(source_schema),
                tbl=sql.Identifier(source_table),
            )
        )
        srid_row = cur.fetchone()
        srid = srid_row[0] if srid_row else 4326
        return geom_col, srid

    return None, None


def _get_non_geom_columns(cur, source_schema, source_table, geom_col):
    """Returns list of non-geometry column names."""
    cur.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
          AND udt_name NOT IN ('geometry', 'geography')
        ORDER BY ordinal_position
        """,
        (source_schema, source_table)
    )
    return [row[0] for row in cur.fetchall() if row[0] != geom_col]


def output_Visualizer(dicc):
    import uuid as _uuid
    from .models import ETLVisualizerSession, ETLVisualizerLayer

    if not dicc.get('data') or not dicc.get('_session_id'):
        logger.warning("output_Visualizer skipped: no incoming data or no session")
        return []

    source_table = dicc['data'][0]
    session_id   = dicc.get('_session_id')
    layer_name   = dicc.get('layer-name', 'Layer')
    layer_group  = dicc.get('layer-group', 'Visualizer')
    layer_order  = int(dicc.get('_layer_order', 0))
    color        = VISUALIZER_COLORS[layer_order % len(VISUALIZER_COLORS)]

    con = psycopg2.connect(
        user=GEOETL_DB["user"], password=GEOETL_DB["password"],
        host=GEOETL_DB["host"], port=GEOETL_DB["port"],
        database=GEOETL_DB["database"]
    )
    cur = con.cursor()

    try:
        _ensure_visualizer_schema(cur, con)

        source_schema = GEOETL_DB["schema"]
        geom_col, srid = _detect_geometry_column(cur, source_schema, source_table)
        has_geometry = geom_col is not None

        prop_cols = _get_non_geom_columns(cur, source_schema, source_table, geom_col)

        dest_table = 'vis_' + str(_uuid.uuid4()).replace('-', '')[:24]

        if has_geometry:
            target_srid = 3857
            if srid and srid != 0 and srid != target_srid:
                geom_expr = sql.SQL("ST_Transform({geom}, {srid})").format(
                    geom=sql.Identifier(geom_col),
                    srid=sql.Literal(target_srid),
                )
            else:
                geom_expr = sql.Identifier(geom_col)

            col_list = sql.SQL(', ').join(
                [sql.Identifier(c) for c in prop_cols] + [
                    sql.SQL("{} AS geom").format(geom_expr)
                ]
            )
        else:
            if prop_cols:
                col_list = sql.SQL(', ').join([sql.Identifier(c) for c in prop_cols])
            else:
                col_list = sql.SQL('*')

        cur.execute(
            sql.SQL("SELECT COUNT(*) FROM {schema}.{tbl}").format(
                schema=sql.Identifier(source_schema),
                tbl=sql.Identifier(source_table),
            )
        )
        total_count = cur.fetchone()[0]
        truncated = total_count > VISUALIZER_MAX_FEATURES

        if truncated:
            limit_clause = sql.SQL(" LIMIT {n}").format(n=sql.Literal(VISUALIZER_MAX_FEATURES))
        else:
            limit_clause = sql.SQL("")

        create_sql = sql.SQL(
            "CREATE TABLE {vis_schema}.{dest} AS "
            "SELECT row_number() OVER () AS gvsig_etl_rowid, {cols} "
            "FROM {src_schema}.{src}{limit}"
        ).format(
            vis_schema=sql.Identifier(VISUALIZER_SCHEMA),
            dest=sql.Identifier(dest_table),
            cols=col_list,
            src_schema=sql.Identifier(source_schema),
            src=sql.Identifier(source_table),
            limit=limit_clause,
        )
        cur.execute(create_sql)
        # Make gvsig_etl_rowid the primary key for O(1) single-feature lookups
        cur.execute(
            sql.SQL(
                "ALTER TABLE {vis_schema}.{dest} ADD PRIMARY KEY (gvsig_etl_rowid)"
            ).format(
                vis_schema=sql.Identifier(VISUALIZER_SCHEMA),
                dest=sql.Identifier(dest_table),
            )
        )
        con.commit()

        extent_str = None
        if has_geometry:
            cur.execute(
                sql.SQL(
                    "CREATE INDEX {idx} ON {vis_schema}.{dest} USING GIST(geom)"
                ).format(
                    idx=sql.Identifier('idx_' + dest_table),
                    vis_schema=sql.Identifier(VISUALIZER_SCHEMA),
                    dest=sql.Identifier(dest_table),
                )
            )
            con.commit()

            cur.execute(
                sql.SQL(
                    "SELECT ST_Extent(geom) FROM {vis_schema}.{dest}"
                ).format(
                    vis_schema=sql.Identifier(VISUALIZER_SCHEMA),
                    dest=sql.Identifier(dest_table),
                )
            )
            extent_row = cur.fetchone()
            if extent_row and extent_row[0]:
                extent_str = str(extent_row[0])

        feature_count = min(total_count, VISUALIZER_MAX_FEATURES)

        try:
            session = ETLVisualizerSession.objects.get(session_id=session_id)
        except ETLVisualizerSession.DoesNotExist:
            logger.error("output_Visualizer: session %s not found", session_id)
            return []

        ETLVisualizerLayer.objects.create(
            session=session,
            name=layer_name,
            layer_group=layer_group,
            color=color,
            has_geometry=has_geometry,
            feature_count=feature_count,
            table_name=dest_table,
            extent_3857=extent_str,
            truncated=truncated,
            layer_order=layer_order,
        )

    except Exception as e:
        logger.exception("output_Visualizer error: %s", e)
        try:
            con.rollback()
        except Exception:
            pass
    finally:
        cur.close()
        con.close()

    return []


def trans_CheckData(dicc):
    """Comprobar datos: reglas de calidad antes de escribir (ver etl_quality)."""
    from . import etl_quality
    return etl_quality.run(dicc)
