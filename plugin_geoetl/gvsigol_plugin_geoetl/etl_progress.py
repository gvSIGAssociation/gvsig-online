"""Cuántas filas va a leer un nodo de entrada, para enseñar su avance con etl_cancel.report().

Es solo informativo: si no se puede saber (o tarda demasiado) se devuelve None, el nodo enseña
las filas que lleva y la lectura sigue igual.
"""
import logging

logger = logging.getLogger(__name__)

# Tiempo máximo que puede tardar en contar una base de datos externa
COUNT_TIMEOUT = 10


def _csv_lines(path):
    """Líneas del fichero, sin contar los saltos que van dentro de un texto entre comillas."""
    if path.startswith('file://'):
        path = path[len('file://'):]
    lines, quoted, last = 0, False, b'\n'
    with open(path, 'rb') as f:
        while True:
            data = f.read(1 << 20)
            if not data:
                break
            pieces = data.split(b'"')
            lines += sum(piece.count(b'\n') for piece in pieces[1 if quoted else 0::2])
            quoted ^= len(pieces) % 2 == 0
            last = data[-1:]
    return lines + (last != b'\n')


def csv_rows(paths, skip):
    """Filas de uno o varios CSV. skip: líneas de cada fichero que no son datos."""
    try:
        return sum(max(0, _csv_lines(path) - skip) for path in paths) or None
    except Exception as e:
        logger.info('No se han podido contar las filas del CSV: %s', e)
        return None


def oracle_rows(username, password, dsn, query):
    import cx_Oracle
    conn = None
    try:
        # Conexión aparte: si salta el límite de tiempo puede quedar inservible
        conn = cx_Oracle.connect(username, password, dsn)
        conn.callTimeout = COUNT_TIMEOUT * 1000
        cur = conn.cursor()
        cur.execute('SELECT COUNT(*) FROM (%s)' % query)
        return int(cur.fetchone()[0])
    except Exception as e:
        logger.info('No se han podido contar las filas de Oracle: %s', e)
        return None
    finally:
        _close(conn)


def sqlserver_rows(connect, source):
    """connect(): abre una conexión pymssql. source: tabla o subconsulta con alias."""
    conn = None
    try:
        conn = connect()
        # FreeTDS aplica este límite a todo el proceso: hay que quitarlo siempre al acabar
        conn._conn.query_timeout = COUNT_TIMEOUT
        try:
            cur = conn.cursor()
            cur.execute('SELECT COUNT_BIG(*) FROM %s' % source)
            return int(cur.fetchone()[0])
        finally:
            conn._conn.query_timeout = 0
    except Exception as e:
        logger.info('No se han podido contar las filas de SQL Server: %s', e)
        return None
    finally:
        _close(conn)


def _close(conn):
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
