# -*- coding: utf-8 -*-
"""Efectos de presentación de las capas externas (gris, brillo, contraste, saturación,
opacidad, modo de mezcla y «modo noche»).

Se guardan en ``external_params['display_effects']`` solo cuando alguno difiere del valor por
defecto; una capa sin efectos queda exactamente igual que antes. Los visores los aplican:
el 2D con un filtro CSS sobre el lienzo de la capa, el 3D con las propiedades equivalentes de
Cesium (sin modo noche ni mezcla). MapFish no los imprime.
"""
import logging

logger = logging.getLogger('gvsigol')

EFFECTS_KEY = 'display_effects'
#: Campo oculto que indica que el formulario trae la sección de efectos
FORM_MARKER = 'effects_form'

#: nombre -> (por defecto, mínimo, máximo); porcentajes enteros
NUMERIC = {
    'grayscale': (0, 0, 100),
    'brightness': (100, 30, 170),
    'contrast': (100, 30, 170),
    'saturate': (100, 0, 200),
    'opacity': (100, 10, 100),
}
BLEND_MODES = ('normal', 'multiply', 'screen', 'overlay', 'darken', 'lighten', 'soft-light')
DEFAULTS = dict({k: v[0] for k, v in NUMERIC.items()}, blend='normal', night=False)


def _clamp_int(value, default, lo, hi):
    try:
        v = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def normalize(raw):
    """Efectos válidos y acotados a partir de un dict cualquiera; {} si todos están por defecto."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for name, (default, lo, hi) in NUMERIC.items():
        if name in raw:
            v = _clamp_int(raw.get(name), default, lo, hi)
            if v != default:
                out[name] = v
    blend = raw.get('blend')
    if blend in BLEND_MODES and blend != 'normal':
        out['blend'] = blend
    night = raw.get('night')
    if night is True or (isinstance(night, str) and night.lower() in ('1', 'true', 'on')):
        out['night'] = True
    return out


def effects_from_post(post, prev_params=None):
    """Efectos a guardar al crear o editar una capa externa.

    Si el formulario no trae la sección (``effects_form``), se conservan los de antes; así un
    formulario antiguo o una llamada que no los conoce no los borra.
    Devuelve un dict (posiblemente vacío: sin efectos).
    """
    try:
        if FORM_MARKER not in post:
            prev = (prev_params or {}).get(EFFECTS_KEY)
            return normalize(prev)
        raw = {name: post.get('effect_' + name) for name in NUMERIC if ('effect_' + name) in post}
        raw['blend'] = post.get('effect_blend')
        raw['night'] = post.get('effect_night')
        return normalize(raw)
    except Exception:
        logger.exception('Error al leer los efectos de presentación del formulario')
        return normalize((prev_params or {}).get(EFFECTS_KEY))


def apply_to_params(params, effects):
    """Pone o quita ``display_effects`` en ``params`` (lo modifica y lo devuelve)."""
    if effects:
        params[EFFECTS_KEY] = effects
    else:
        params.pop(EFFECTS_KEY, None)
    return params


def form_values(params):
    """Valores para pintar el formulario (todos los efectos, con su valor por defecto)."""
    effects = normalize((params or {}).get(EFFECTS_KEY))
    values = dict(DEFAULTS)
    values.update(effects)
    return values


def preview_image(params=None):
    """Imagen de muestra de la vista previa: la miniatura de su base del catálogo o una genérica."""
    from django.templatetags.static import static
    try:
        from . import basemap_catalog
        entry = basemap_catalog.layer_summary(params) if params else None
        if entry and entry.get('thumbnail'):
            return entry['thumbnail']
    except Exception:
        logger.exception('Error al elegir la imagen de muestra de los efectos')
    return static('img/basemaps/ign_base_todo.png')
