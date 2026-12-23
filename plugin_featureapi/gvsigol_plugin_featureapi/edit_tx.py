# -*- coding: utf-8 -*-
'''
Transacción de edición de una capa: una conexión y un solo COMMIT para varias altas,
modificaciones y borrados (guardado por lotes, F2 de la revisión de la edición).

Con el histórico de capa activo (gvsigol_services.layer_history) todo lo que se hace
dentro queda como UNA operación: el mismo txid y la misma etiqueta (gvsigol.label), así
que «Deshacer operación» la revierte entera.

Uso:
    with FeatureEditTransaction(lyr_id, label='Partir elemento 12') as tx:
        serializer.update(..., tx=tx)
        serializer.create(..., tx=tx)
        txid = tx.commit()
    # Si no se llama a commit() (o algo lanza), se hace ROLLBACK al salir.

Compatible con Python 3.6 (LIBRA en PRO): sin sintaxis posterior.
'''
import logging

from contextlib import contextmanager

from gvsigol_services import utils as services_utils

logger = logging.getLogger('gvsigol')

# Espera máxima por una fila bloqueada por otra edición antes de fallar (ms)
LOCK_TIMEOUT_MS = 10000


class FeatureEditTransaction(object):

    def __init__(self, lyr_id, label=None, lock_timeout_ms=LOCK_TIMEOUT_MS):
        self.lyr_id = lyr_id
        self.label = label
        self.lock_timeout_ms = int(lock_timeout_ms)
        self.con = None
        self.table = None
        self.schema = None
        self.open = False
        # Escrituras en la BD de Django (FeatureVersions) que solo valen si se confirma
        self.deferred = []

    def __enter__(self):
        introspect, self.table, self.schema = services_utils.get_db_connect_from_layer(self.lyr_id)
        self._introspect = introspect
        self.con = introspect.__enter__()
        try:
            self.con.set_transaction()
            self.open = True
            self.con.cursor.execute(
                "SELECT set_config('lock_timeout', %s, true)", ['%dms' % self.lock_timeout_ms])
            if self.label:
                from gvsigol_services.layer_history import set_operation_label
                set_operation_label(self.con.cursor, self.label)
        except Exception:
            self._close()
            raise
        return self

    def defer(self, fn, **kwargs):
        """Ejecuta ``fn(**kwargs)`` solo tras el COMMIT (p. ej. util.save_feature_version)."""
        self.deferred.append((fn, kwargs))

    def txid(self):
        self.con.cursor.execute('SELECT txid_current()')
        return self.con.cursor.fetchone()[0]

    def commit(self):
        """Confirma y devuelve el txid de la transacción."""
        txid = self.txid()
        self.con.end_transaction_commit()
        self.open = False
        for fn, kwargs in self.deferred:
            try:
                fn(**kwargs)
            except Exception:
                # Igual que hoy en una edición suelta: el cambio ya está confirmado
                logger.exception('FeatureEditTransaction: deferred write failed (layer %s)', self.lyr_id)
        self.deferred = []
        return txid

    def rollback(self):
        if self.open:
            self.open = False
            try:
                self.con.end_transaction_rollback()
            except Exception:
                logger.exception('FeatureEditTransaction: rollback failed (layer %s)', self.lyr_id)
        self.deferred = []

    def _close(self):
        try:
            self._introspect.__exit__(None, None, None)
        except Exception:
            pass

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.rollback()
        self._close()
        return False


@contextmanager
def edit_connection(lyr_id, tx=None):
    """
    (con, table, schema) para editar una capa: la de la transacción ``tx`` (sin cerrarla) o,
    sin ella, una conexión nueva que se cierra al salir (el comportamiento de siempre).
    """
    if tx is not None:
        yield tx.con, tx.table, tx.schema
        return
    i, table, schema = services_utils.get_db_connect_from_layer(lyr_id)
    with i as con:  # connection will autoclose
        yield con, table, schema
