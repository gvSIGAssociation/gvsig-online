# -*- coding: utf-8 -*-
import copy
import json

_SECRET_KEYS = frozenset({
    'password', 'passwd', 'pwd', 'secret', 'token', 'api_key', 'apikey', 'authorization',
    'client_secret', 'refresh_token', 'access_token',
})


def scrub_value(obj):
    if isinstance(obj, dict):
        return scrub_dict(obj)
    if isinstance(obj, list):
        return [scrub_value(x) for x in obj]
    return obj


def scrub_dict(d):
    out = {}
    for k, v in d.items():
        lk = str(k).lower()
        if lk in _SECRET_KEYS:
            out[k] = '****'
        elif lk == 'connection_params' or lk.endswith('_connection_params'):
            # También datastore_connection_params: antes se escapaba y los paquetes
            # llevaban la contraseña de la base de datos en claro.
            if isinstance(v, str):
                try:
                    parsed = json.loads(v)
                except Exception:
                    out[k] = v
                else:
                    out[k] = json.dumps(scrub_dict(parsed))
            elif isinstance(v, dict):
                out[k] = scrub_dict(v)
            else:
                out[k] = v
        elif isinstance(v, dict):
            out[k] = scrub_dict(v)
        elif isinstance(v, list):
            out[k] = [scrub_value(x) for x in v]
        else:
            out[k] = v
    return out


def scrub_json_tree(tree):
    return scrub_value(copy.deepcopy(tree))


def assert_no_password_leak(text):
    """Raise ValueError if obvious secret patterns appear (for tests)."""
    lower = text.lower()
    for needle in ('"password": "', "'password': '", '"passwd": "', 'password='):
        if needle in lower and '****' not in text:
            raise ValueError('Possible password leak in serialized content')


def plaintext_secret_layers(snapshot):
    """Capas del paquete con una contraseña o token en claro (paquetes 1.0 sin limpiar).

    Recorre los datos de cada capa, incluidos los *_connection_params guardados
    como texto JSON. Un valor vacío o '****' no cuenta.
    """
    def has_secret(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                lk = str(k).lower()
                if lk in _SECRET_KEYS and isinstance(v, str) and v.strip() and v.strip('*'):
                    return True
                if (lk == 'connection_params' or lk.endswith('_connection_params')) and isinstance(v, str):
                    try:
                        if has_secret(json.loads(v)):
                            return True
                    except ValueError:
                        pass
                elif has_secret(v):
                    return True
        elif isinstance(obj, list):
            return any(has_secret(x) for x in obj)
        return False

    names = []
    for group in (snapshot or {}).get('layer_groups') or []:
        for entry in group.get('layers') or []:
            ld = entry.get('layer') or {}
            if has_secret(ld):
                names.append(ld.get('title') or ld.get('name') or entry.get('export_id') or '')
    return names
