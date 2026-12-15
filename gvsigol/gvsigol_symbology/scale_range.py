# -*- coding: utf-8 -*-
"""
Rango de escalas en el que un estilo dibuja algo, para que el visor no pida teselas a escalas
donde GeoServer devolvería imágenes vacías.

Solo se calcula para los tipos cuyo SLD se genera SIEMPRE a partir de las filas Rule
(sld_builder.build_sld): sus MinScaleDenominator/MaxScaleDenominator son exactamente los de
las reglas, etiquetas incluidas (reglas «_text»). El resto (SLD libre, puntos agrupados que pueden
guardar el SLD original, agrupación por áreas, multiescala...) devuelve None: sin límite, como antes.

Criterio conservador: si una sola regla no tiene límite por un lado, el estilo tampoco lo tiene.
"""

# Tipos con el SLD construido desde las reglas (services_unique_symbol, _unique_values, _intervals,
# _expressions, _color_table e importación de SLD de esos tipos)
RULE_BUILT_STYLE_TYPES = ('US', 'UV', 'IN', 'EX', 'CT')


def _limit(value):
    """Escala positiva o None (sin límite: -1, 0, vacío o no numérico)."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def style_scale_range(style_type, rule_scales):
    """
    :param style_type: tipo del estilo (Style.type)
    :param rule_scales: iterable de (minscale, maxscale) de TODAS sus reglas
    :return: {'min': float|None, 'max': float|None} o None si no hay ningún límite
    """
    if style_type not in RULE_BUILT_STYLE_TYPES:
        return None
    rule_scales = list(rule_scales)
    if not rule_scales:
        return None
    mins = [_limit(lo) for lo, _hi in rule_scales]
    maxs = [_limit(hi) for _lo, hi in rule_scales]
    low = None if any(v is None for v in mins) else min(mins)
    high = None if any(v is None for v in maxs) else max(maxs)
    if low is not None and high is not None and low >= high:
        # Reglas que no se ven a ninguna escala: no se limita (mejor pedir de más que ocultar)
        return None
    if low is None and high is None:
        return None
    return {'min': low, 'max': high}
