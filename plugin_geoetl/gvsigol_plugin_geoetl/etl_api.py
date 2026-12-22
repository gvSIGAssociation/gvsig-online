"""Lanzar procesos ETL desde fuera (API).

Seguridad:
  - Solo los procesos con la API activada aceptan llamadas (ETLworkspaces.api_enabled).
  - Siempre con autenticación de gvSIG Online (las de la API REST: JWT, Basic u OIDC) y con permiso para
    ejecutar el proceso; además, el token propio del proceso en la cabecera X-ETL-Token.
  - Del token solo se guarda su hash (SHA-256); se ve una vez, al generarlo. Se puede revocar y regenerar.
  - Una llamada cada ETL_API_MIN_INTERVAL segundos por proceso, y ninguna mientras el proceso se ejecuta.
  - Los parámetros que se pueden pasar son los parámetros de usuario ya definidos en el proceso; cualquier
    otro se rechaza. Los valores son texto, número o booleano, y los textos no pueden llevar caracteres que
    rompan una consulta o una ruta (ver _UNSAFE_TEXT).
"""
import copy
import hashlib
import re
import hmac
import json
import secrets

TOKEN_HEADER = 'HTTP_X_ETL_TOKEN'
TOKEN_HEADER_NAME = 'X-ETL-Token'
SCALAR_TYPES = (str, int, float, bool)
MAX_PARAM_TEXT = 1000
# Los valores se sustituyen dentro de los parámetros de los nodos (también en SQL y rutas): desde fuera no se
# aceptan comillas, punto y coma, barras invertidas, comentarios SQL, «..» ni caracteres de control.
_UNSAFE_TEXT = re.compile(r"['\"`;\\]|--|/\*|\*/|\.\.|[\x00-\x1f\x7f]")


class InvalidParameters(ValueError):
    pass


def new_token():
    return secrets.token_urlsafe(32)


def hash_token(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def hint(token):
    return token[-4:]


def token_matches(ws, token):
    if not token or not ws.api_token_hash:
        return False
    return hmac.compare_digest(hash_token(token), ws.api_token_hash)


def _workspace_params(ws):
    if not ws.parameters:
        return None
    try:
        params = json.loads(ws.parameters)
    except (TypeError, ValueError):
        return None
    return params if isinstance(params, dict) else None


def allowed_parameters(ws):
    """Parámetros de usuario del proceso, con su valor guardado."""
    params = _workspace_params(ws)
    user_params = (params or {}).get('json-user-params')
    if isinstance(user_params, str):
        try:
            user_params = json.loads(user_params)
        except ValueError:
            user_params = {}
    return dict(user_params) if isinstance(user_params, dict) else {}


def run_parameters(ws, overrides):
    """Parámetros del proceso con los valores que llegan en la llamada. Lanza InvalidParameters."""
    params = _workspace_params(ws)
    if not overrides:
        return params
    if not isinstance(overrides, dict):
        raise InvalidParameters('"parameters" must be an object.')
    if ws.concat:
        raise InvalidParameters('A concatenation does not accept parameters.')
    allowed = allowed_parameters(ws)
    unknown = sorted(k for k in overrides if k not in allowed)
    if unknown:
        raise InvalidParameters('Unknown parameters: %s. Allowed: %s.' % (
            ', '.join(unknown), ', '.join(sorted(allowed)) or 'none'))
    for key, value in overrides.items():
        if value is not None and not isinstance(value, SCALAR_TYPES):
            raise InvalidParameters('Parameter "%s" must be a text, a number or a boolean.' % key)
        if isinstance(value, str) and len(value) > MAX_PARAM_TEXT:
            raise InvalidParameters('Parameter "%s" is too long.' % key)
        if isinstance(value, str) and _UNSAFE_TEXT.search(value):
            raise InvalidParameters('Parameter "%s" has characters that are not allowed '
                                    '(quotes, ;, \\, --, /*, .. or control characters).' % key)
    params = copy.deepcopy(params)
    user_params = allowed
    user_params.update(overrides)
    params['json-user-params'] = user_params
    return params
