# -*- coding: utf-8 -*-
'''
{{ texto_json|script_json }}: un JSON guardado como texto (p. ej. ColorRamp.definition), listo para
escribirlo dentro de un <script>. Se vuelve a serializar con utils.json_for_script, así que un valor
con «</script>» no puede cerrar el bloque; si el texto no es JSON válido se escribe {} (antes rompía
todo el script de la página).
'''
import json

from django import template
from django.utils.safestring import mark_safe

from gvsigol_symbology import utils

register = template.Library()


@register.filter
def script_json(value):
    try:
        data = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        data = {}
    if data is None:
        data = {}
    return mark_safe(utils.json_for_script(data))
