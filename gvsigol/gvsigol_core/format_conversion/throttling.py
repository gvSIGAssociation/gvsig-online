# -*- coding: utf-8 -*-
"""
Compatibilidad: la protección de endpoints públicos vive en
gvsigol_core.public_api.throttling, común a todos los endpoints sin sesión.
"""
from gvsigol_core.public_api.throttling import (  # noqa: F401
    ClientAnonRateThrottle,
    PublicApiThrottle,
    check_rate,
    client_ident,
    client_key,
    exempt_networks,
    is_exempt,
    is_exempt_ip,
    parse_rates,
    public_api_throttle,
)
