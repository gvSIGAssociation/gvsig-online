# -*- coding: utf-8 -*-
"""Compatibilidad con Python 3.6 (entornos con Django 2.2).

contextvars existe desde Python 3.7. En 3.6 se usa un sustituto con
threading.local: basta para este módulo, que no usa asyncio y ejecuta cada
importación en un único hilo (tarea de Celery o petición web).
"""
try:
    from contextvars import ContextVar  # noqa: F401
except ImportError:  # Python 3.6
    import threading

    class _Token:
        __slots__ = ('var', 'old_value')

        def __init__(self, var, old_value):
            self.var = var
            self.old_value = old_value

    _MISSING = object()

    class ContextVar:
        """Subconjunto de contextvars.ContextVar: get(), set() y reset()."""

        def __init__(self, name, default=_MISSING):
            self.name = name
            self._default = default
            self._local = threading.local()

        def get(self, *args):
            value = getattr(self._local, 'value', _MISSING)
            if value is not _MISSING:
                return value
            if args:
                return args[0]
            if self._default is not _MISSING:
                return self._default
            raise LookupError(self.name)

        def set(self, value):
            token = _Token(self, getattr(self._local, 'value', _MISSING))
            self._local.value = value
            return token

        def reset(self, token):
            if token.var is not self:
                raise ValueError('Token was created by a different ContextVar')
            if token.old_value is _MISSING:
                try:
                    del self._local.value
                except AttributeError:
                    pass
            else:
                self._local.value = token.old_value
