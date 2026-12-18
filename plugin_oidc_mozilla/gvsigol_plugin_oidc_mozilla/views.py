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

# login_failure reason: the sign-in itself failed (not a permissions problem)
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
        mozilla-django-oidc raises SuspiciousOperation when the callback state is
        not in the session (reloaded callback, back button, lost session cookie or
        concurrent requests overwriting each other) and when the id_token nonce
        does not match (possible token replay). Django turns it into a bare 400
        page.

        In neither case is anyone authenticated, but we do not keep a previous
        session either: if the user was trying to sign in with another account,
        they would silently remain signed in with the old one. We log out the
        Django session and redirect to the failure page, flagging it as a
        sign-in error.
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
    Page for a rejected OIDC login: the provider authenticated the user, but
    the application does not accept them (e.g. verify_claims from
    OIDC_GVSIGOL_CONFIG_MODULE returned False).

    It does not require login. If we redirected to a view decorated with
    @login_required, the provider's SSO session would send the user back to
    the callback, the login would be rejected again and we would get a
    redirect loop.

    With ?reason=error it reports that the sign-in could not be completed
    (see GvsigolOIDCAuthenticationCallbackView.get). The parameter only
    changes the text shown.
    """
    login_error = request.GET.get('reason') == LOGIN_FAILURE_ERROR
    logout_url = None
    logout_url_method = import_from_settings('OIDC_OP_LOGOUT_URL_METHOD', '')
    if logout_url_method:
        try:
            logout_url = import_string(logout_url_method)(request)
        except Exception:
            logging.getLogger(LOGGER_NAME).exception('Error building the OIDC provider logout URL')
    # The backend stores the tokens of the failed attempt in the session: discard them
    auth.logout(request)
    return render(request, 'gvsigol_plugin_oidc_mozilla/login_failure.html', {
        'provider_logout_url': logout_url,
        'login_error': login_error,
    }, status=400 if login_error else 403)
