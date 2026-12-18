import logging

from django.contrib import auth
from django.core.exceptions import SuspiciousOperation
from django.http import HttpResponseRedirect
from django.shortcuts import render, resolve_url
from django.utils.http import urlencode
from django.utils.module_loading import import_string
from mozilla_django_oidc.utils import import_from_settings
from mozilla_django_oidc.views import OIDCAuthenticationCallbackView, OIDCLogoutView

LOGGER_NAME = 'gvsigol'

# Motivo de login_failure: fallo del propio inicio de sesión (no de permisos)
LOGIN_FAILURE_ERROR = 'error'


class GvsigolOIDCAuthenticationCallbackView(OIDCAuthenticationCallbackView):
    @property
    def success_url(self):
        return resolve_url(super().success_url)

    @property
    def failure_url(self):
        return resolve_url(super().failure_url)

    def get(self, request):
        """
        mozilla-django-oidc lanza SuspiciousOperation cuando el state del callback
        no está en la sesión (callback recargado, botón atrás, cookie de sesión
        perdida o peticiones que se pisan) y cuando el nonce del id_token no
        coincide (posible reutilización de un token). Django lo convierte en un
        400 sin interfaz.

        En ambos casos no se autentica a nadie, pero tampoco mantenemos una sesión
        previa: si el usuario intentaba entrar con otra cuenta, seguiría con la
        anterior sin saberlo. Cerramos la sesión de Django y redirigimos a la
        página de fallo indicando que ha sido un error del inicio de sesión.
        """
        try:
            return super().get(request)
        except SuspiciousOperation as exc:
            logging.getLogger(LOGGER_NAME).warning(
                'OIDC callback rejected (user authenticated: %s): %s',
                request.user.is_authenticated, exc)
            auth.logout(request)
            url = self.failure_url
            separator = '&' if '?' in url else '?'
            return HttpResponseRedirect(url + separator + urlencode({'reason': LOGIN_FAILURE_ERROR}))


class GvsigolOIDCLogoutView(OIDCLogoutView):
    @property
    def redirect_url(self):
        return resolve_url(super().redirect_url)


def login_failure(request):
    """
    Página para un login OIDC rechazado: el proveedor autenticó al usuario,
    pero la aplicación no lo admite (p. ej. verify_claims de
    OIDC_GVSIGOL_CONFIG_MODULE devolvió False).

    No requiere login. Si redirigiéramos a una vista con @login_required, la
    sesión SSO del proveedor devolvería al usuario al callback, se volvería a
    rechazar y se entraría en un bucle de redirecciones.

    Con ?reason=error indica que no se pudo completar el inicio de sesión
    (ver GvsigolOIDCAuthenticationCallbackView.get). El parámetro solo cambia
    el texto que se muestra.
    """
    login_error = request.GET.get('reason') == LOGIN_FAILURE_ERROR
    logout_url = None
    logout_url_method = import_from_settings('OIDC_OP_LOGOUT_URL_METHOD', '')
    if logout_url_method:
        try:
            logout_url = import_string(logout_url_method)(request)
        except Exception:
            logging.getLogger(LOGGER_NAME).exception('Error building the OIDC provider logout URL')
    # El backend guarda en sesión los tokens del intento fallido: los descartamos
    auth.logout(request)
    return render(request, 'gvsigol_plugin_oidc_mozilla/login_failure.html', {
        'provider_logout_url': logout_url,
        'login_error': login_error,
    }, status=400 if login_error else 403)
