# -*- coding: utf-8 -*-

'''
    gvSIG Online.
    Copyright (C) 2010-2017 SCOLAB.

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU Affero General Public License as
    published by the Free Software Foundation, either version 3 of the
    License, or (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU Affero General Public License for more details.

    You should have received a copy of the GNU Affero General Public License
    along with this program.  If not, see <http://www.gnu.org/licenses/>.
'''
from django.http.response import JsonResponse
from gvsigol import settings
from gvsigol.basetypes import BackendNotAvailable, UserUpdateError
from gvsigol.utils import default_sorter
from gvsigol_auth.django_auth import get_admin_role
'''
@author: Javier Rodrigo <jrodrigo@scolab.es>
'''

from django.urls import reverse
from django.shortcuts import render, HttpResponse, redirect
from django.http import HttpResponseForbidden
from django.views.decorators.http import require_http_methods
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.utils.translation import gettext as _
from urllib.parse import urlencode
try:
    from django.utils.http import url_has_allowed_host_and_scheme
except ImportError:
    from django.utils.http import is_safe_url as url_has_allowed_host_and_scheme
from .forms import UserCreateForm, UserGroupForm, UserRoleForm
from django.contrib.auth.models import User
from gvsigol_auth import services as auth_services
from gvsigol_services import geographic_servers
from gvsigol_services import utils as services_utils
from gvsigol_services.models import Workspace, Server
from .utils import superuser_required, staff_required
from django.utils.http import urlsafe_base64_encode
from django.utils.encoding import force_bytes
from django.contrib.auth.tokens import default_token_generator
from django.views.decorators.csrf import ensure_csrf_cookie, csrf_exempt
from . import utils as auth_utils
import json
import re
import base64
from actstream import action
import logging
from django.db.models.expressions import RawSQL
from django.db.models import F
from gvsigol_core.utils import get_absolute_url
logger = logging.getLogger('gvsigol')
from gvsigol_auth import auth_backend, signals
from gvsigol.settings import GVSIGOL_LDAP, LOGOUT_REDIRECT_URL, AUTH_WITH_REMOTE_USER
from gvsigol_auth.settings import USE_USER_CACHE
from gvsigol_auth.models import UserCache
from gvsigol_core.public_api.throttling import public_api_throttle

_valid_name_regex=re.compile("^[a-zA-Z_][a-zA-Z0-9_]*$")

def _is_user_editable(username):
    """
    Whether the given user can be edited from gvSIG Online.
    Uses UserProperties when available, otherwise UserCache (users that never logged in).
    """
    try:
        return User.objects.get(username=username).userproperties.editable
    except Exception:
        try:
            return UserCache.objects.get(username=username).editable
        except Exception:
            return True

def _safe_redirect_uri(request):
    next_url = request.GET.get('next')
    if next_url and url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return request.build_absolute_uri(next_url)
    return request.build_absolute_uri(reverse('home'))

def _redirect_with_query(url, **params):
    separator = '&' if '?' in url else '?'
    return redirect(url + separator + urlencode(params))

def _is_browser_navigation(request):
    # fetch() del front pide el HTML de login_user solo para leer el CSRF.
    # Sec-Fetch-Mode es "cors" en ese caso y "navigate" al abrir la página.
    fetch_mode = request.META.get('HTTP_SEC_FETCH_MODE')
    if fetch_mode:
        return fetch_mode == 'navigate'
    return 'text/html' in request.META.get('HTTP_ACCEPT', '')

def login_user(request):
    errors = []
    frontend_login_url = getattr(settings, 'FRONTEND_LOGIN_URL', '') or ''
    if (frontend_login_url and request.method == 'GET' and not request.GET.get('usu')
            and _is_browser_navigation(request)):
        return _redirect_with_query(frontend_login_url, redirect_uri=_safe_redirect_uri(request))
    if request.method == "POST":
        if request.user.is_authenticated:
            logout_user(request)
        username = request.POST.get('username')
        try:
            findUser = User.objects.get(username=username)
        except User.DoesNotExist:
            findUser = None
        if findUser is not None:
            password = request.POST.get('password')
            request.session['username'] = username
            request.session['password'] = password
            user = authenticate(username=username, password=password)
            if user is not None:
                if user.is_active:
                    login(request, user)
                    # El login se registra en estadísticas con la señal user_logged_in (gvsigol_statistics)
                    next = request.POST.get('next')
                    if next:
                        response = redirect(next)
                        return response
                    else:
                        return redirect('home')
                
                else:
                    errors.append({'message': _("Your account has been disabled")})
            else:
                errors.append({'message': _("The username and password you have entered do not match our records")})
        else:
            errors.append({'message': _("The username and password you have entered do not match our records")})
        
    else:
        # TODO: AUTH_WITH_REMOTE_USER deprecated   
        if AUTH_WITH_REMOTE_USER:
            if "HTTP_REMOTE_USER" in request.META:
                if settings.DEBUG == True:
                    print("HTTP_REMOTE_USER: " + request.META['HTTP_REMOTE_USER'])
                request.session['username'] = None
                request.session['password'] = None
                user = authenticate(remote_user=request.META['HTTP_REMOTE_USER'])
                if user is not None:
                    if user.is_active:
                        login(request, user)
                        return redirect('home')
            elif 'HTTP_AUTHORIZATION' in request.META:
                auth = request.META['HTTP_AUTHORIZATION'].split()
                if len(auth) == 2:
                    if auth[0].lower() == "basic":
                        uname, passwd = base64.b64decode(auth[1]).split(':')
                        user = authenticate(username=uname, password=passwd)
                        request.session['username'] = uname
                        request.session['password'] = passwd
                        if user is not None:
                            if user.is_active:
                                login(request, user)
                                request.user = user
                                return redirect('home')
            elif 'HTTP_OIDC_CLAIM_SUB' in request.META:
                if settings.DEBUG == True:
                        print("HTTP_OIDC_CLAIM_SUB: " + request.META['HTTP_OIDC_CLAIM_SUB'])
                request.session['username'] = None
                request.session['password'] = None
                aux = request.META['HTTP_OIDC_CLAIM_SUB']
                if "\\" in aux:
                        aux = aux.split("\\")[1]
                aux = aux.lower()
                user = authenticate(remote_user=aux)
                if user is not None:
                    if user.is_active:
                        login(request, user)
                        return redirect('home')

        else:
            username = request.GET.get('usu')
            try:
                findUser = User.objects.get(username=username)
            except User.DoesNotExist:
                findUser = None
            password = request.GET.get('pass')
            if findUser is not None or password is not None:
                if findUser is not None:
                    request.session['username'] = username
                    request.session['password'] = password
                    user = authenticate(username=username, password=password)
                    if user is not None:
                        if user.is_active:
                            login(request, user)
                            id_solicitud = request.GET.get('id_solicitud')
                            expediente = request.GET.get('expediente')
                            app = request.GET.get('app')
                            token = request.GET.get('token')
                            next = request.GET.get('next')
                            if id_solicitud is not None and app is not None:
                                response = redirect(next)
                                if token is None:
                                    response['Location'] += '?id_solicitud=' + id_solicitud + '&app=' + app
                                else:
                                    response['Location'] += '?id_solicitud=' + id_solicitud + '&app=' + app + '&token=' + token
                                return response

                            if expediente is not None:
                                response = redirect(next)
                                if token is None:
                                    response['Location'] += '?expediente=' + expediente
                                else:
                                    response['Location'] += '?expediente=' + expediente + '&token=' + token
                                return response
                            if next is not None:
                                return redirect(next)

                        else:
                            errors.append({'message': _("Your account has been disabled")})
                    else:
                        errors.append({'message': _("The username and password you have entered do not match our records")})
                else:
                    errors.append({'message': _("The username and password you have entered do not match our records")})

    external_ldap_mode = True
    if 'AD' in GVSIGOL_LDAP and GVSIGOL_LDAP['AD'].__len__() > 0:
        external_ldap_mode = False
    return render(request, 'login.html', {'errors': errors, 'external_ldap_mode': external_ldap_mode})

@ensure_csrf_cookie
@public_api_throttle('public_auth', 'PUBLIC_API_AUTH_RATE')
def rest_session_login(request):
    if request.method == 'POST':
        username = request.POST.get('username')
        try:
            findUser = User.objects.get(username=username)
            password = request.POST.get('password')
            request.session['username'] = username
            request.session['password'] = password
            user = authenticate(username=username, password=password)
            if user is not None:
                if user.is_active:
                    login(request, user)
                    # El login se registra en estadísticas con la señal user_logged_in (gvsigol_statistics)
                    response = {'success': True}
                    return HttpResponse(json.dumps(response, indent=4), content_type='application/json')
                else:
                    return HttpResponseForbidden("Your account has been disabled")
        except:
            pass
        return HttpResponseForbidden("The username and password you have entered do not match our records")
    # non post requests
    return JsonResponse({"user": request.user.username})

def logout_user(request):
    logout(request)
    frontend_logout_url = getattr(settings, 'FRONTEND_LOGOUT_URL', '') or ''
    if frontend_logout_url:
        return redirect(frontend_logout_url)
    return redirect(LOGOUT_REDIRECT_URL)

@csrf_exempt
@require_http_methods(["GET"])
def logout_redirect(request):
    logout(request)
    return redirect("index")

@login_required()
def password_update(request):  
    if request.method == 'POST':
        password1 = request.POST.get('password1')
        password2 = request.POST.get('password2')

        if not password1 or password1 != password2:
            return JsonResponse({'success': False, 'error': 'mismatch'})

        try:
            result = auth_backend.update_user(
                username=request.user.username,
                password=password1)
            if result is None or result is False:
                return JsonResponse({'success': False, 'error': 'update_failed'})
            return JsonResponse({'success': True})
        except (UserUpdateError, BackendNotAvailable) as e:
            logger.exception("Error updating password")
            error_msg = str(e).strip() if str(e).strip() else 'update_failed'
            return JsonResponse({'success': False, 'error': error_msg})
        except Exception:
            logger.exception("Error updating password")
            return JsonResponse({'success': False, 'error': 'update_failed'})

  
@public_api_throttle('public_auth', 'PUBLIC_API_AUTH_RATE')
def password_reset(request):
    if request.method == 'POST':
        errors = []
        username = request.POST.get('username')
        try:
            user = User.objects.get(username__exact=username)
            token =  default_token_generator.make_token(user)

            pass_reset_url = reverse('password_reset_confirmation', kwargs={'username': user.username, 'token': token})
            pass_reset_url = get_absolute_url(pass_reset_url, request.META)
            auth_utils.send_reset_password_email(user.email, pass_reset_url)
            return redirect('password_reset_success')
        except User.DoesNotExist:
            logger.exception("Error resetting password")
            errors.append(_('User account does not exist'))
            return render(request, 'password_reset.html', {'errors': errors})
        except Exception:
            logger.exception("Error resetting password")
            errors.append(_('That did not work'))
            return render(request, 'password_reset.html', {'errors': errors})
            
    else:
        if 'AD' in GVSIGOL_LDAP and GVSIGOL_LDAP['AD'].__len__() > 0:
            return redirect('login_user')
        return render(request, 'password_reset.html', {})



@public_api_throttle('public_auth', 'PUBLIC_API_AUTH_RATE')
def password_reset_confirmation(request, username, token):
    context = {
        'username' : username,
        'token': token
        }
            
    return render(request, 'registration/password_reset_confirm.html', context)
       

@public_api_throttle('public_auth', 'PUBLIC_API_AUTH_RATE')
def password_reset_complete(request):
    """
    View that checks the hash in a password reset link and presents a
    form for entering a new password.
    """
    username = request.POST.get('username')
    token = request.POST.get('token')

    user = User.objects.get(username=username)

    errors = ''
    
    if user is not None and default_token_generator.check_token(user, token):
        if request.method == 'POST':
            temp_pass = request.POST.get('password')
            auth_backend.update_user(username, password=temp_pass)            
            request.session['username'] = user.username
            request.session['password'] = temp_pass
            user = authenticate(username=user.username, password=temp_pass)
            if user is not None:
                if user.is_active:
                    login(request, user)
                    return redirect('home')
                
                else:
                    errors = _("Your account has been disabled")
            else:
                errors = _("The username and password you have entered do not match our records")


    else:
        errors =  _('Invalid token. Your link has expired, you need to ask for another one.')
            
    return render(request, 'registration/password_reset_confirm.html', {'errors': errors})
       



@public_api_throttle()
def password_reset_success(request):
    return render(request, 'password_reset_success.html', {})

@login_required()
@superuser_required
def user_list(request):
    users = []
    for user in users:
        user["roles"] = "; ".join(user["roles"])
                      
    response = {
        'users': users,
        'read_only_users': settings.AUTH_READONLY_USERS
    }     
    return render(request, 'user_list.html', response)

def _get_users_from_cache(search=None, first=None, max=None):
    qs = UserCache.objects.all()
    if search:
        qs = qs.annotate(
            search_unaccent=RawSQL("unaccent(%s)", (search.lower(),))
        ).filter(
            searchable_data__contains=F('search_unaccent')
        )
    numberMatched = qs.count()
    users = qs[first:first + max]
    user_list = []
    for user in users:
        user_list.append([
            user.username,
            user.first_name,
            user.last_name,
            user.email,
            user.is_superuser,
            user.is_staff,
            user.roles,
            user.editable
        ])
    return user_list, numberMatched

def _get_users_from_auth_backend(search=None, first=None, max=None):
    response = auth_backend.get_filtered_users_details(exclude_system=True, first=first, max=max, search=search)
    users = response.get('users')
    user_list = []
    numberMatched = response.get('numberMatched', 0)
            
    for user in users:
        user_list.append([
            user.get('username'),
            user.get('first_name'),
            user.get('last_name'),
            user.get('email'),
            user.get('is_superuser'),
            user.get('is_staff'),
            "; ".join(user.get("roles", [])),
            user.get('editable', True)
        ])
    return user_list, numberMatched

@csrf_exempt
@require_http_methods(["HEAD", "POST"])
@login_required()
@superuser_required
def datatables_user_list(request):
    draw = request.POST.get('draw')
    start = request.POST.get('start')
    length = request.POST.get('length')
    search = None
    for key in request.POST:
        if key.startswith('search[value]'):
            search = request.POST.get(key)
    # DataTables pagination params
    first = int(start) if start is not None else 0
    max_ = int(length) if length is not None else 10
    
    try:
        user_list = []
        if USE_USER_CACHE:
            user_list, numberMatched = _get_users_from_cache(search=search, first=first, max=max_)
            if numberMatched == 0: # fallback to real data if cache is empty
                user_list, numberMatched = _get_users_from_auth_backend(search=search, first=first, max=max_)
        else:
            user_list, numberMatched = _get_users_from_auth_backend(search=search, first=first, max=max_)
    except Exception as e:
        logging.getLogger('gvsigol').exception(f"ERROR: Problem getting users from cache or auth backend")
        return JsonResponse({
            "draw": draw,
            "recordsTotal": 0,
            "recordsFiltered": 0,
            "data": [],
            "error": str(e)
        })
    data = {
        "draw": draw,
        "recordsTotal": numberMatched if USE_USER_CACHE else -1,
        "recordsFiltered": numberMatched,
        "data": user_list
    }
    return JsonResponse(data)

@login_required()
@superuser_required
def user_add(request):        
    ad_suffix = GVSIGOL_LDAP['AD']
    if not ad_suffix:
        show_pass_form = True
    else:
        show_pass_form = False
        
    if request.method == 'POST':
        form = UserCreateForm(request.POST)
        if form.is_valid():
            is_staff = False
            if 'is_staff' in form.data:
                is_staff = True
                
            is_superuser = False
            if 'is_superuser' in form.data:
                is_superuser = True
                is_staff = True
            
            # flag what has been done to be able to revert if needed
            user_created = False
            role_membership_added = []
            user_role_created = False
            user = None
            errors = []
            try:
                assigned_roles = []
                for key in form.data:
                    if 'role-' in key:
                        assigned_roles.append(key[len('role-'):])

                assigned_groups = None
                if auth_backend.check_group_support():
                    posted_groups = []
                    for key in form.data:
                        if key.startswith('group-'):
                            posted_groups.append(key[len('group-'):])
                    if posted_groups:
                        assigned_groups = posted_groups
                                
                if form.data['password1'] == form.data['password2']:
                    user = auth_backend.add_user(
                        form.data['username'].lower(),
                        form.data['password1'],
                        form.data['email'].lower(),
                        form.data['first_name'],
                        form.data['last_name'],
                        groups=assigned_groups,
                        roles=assigned_roles,
                        superuser=is_superuser,
                        staff=is_staff
                    )
                    if user:
                        user_created = True

                        #User backend
                        if is_superuser or is_staff:
                            user_role_created, role = auth_utils.config_staff_user(user.username)
                            role_membership_added.append(role)
                            
                        try:    
                            auth_utils.sendMail(user, form.data['password1'])
                        except Exception as ex:
                            logger.exception(ex)
                            print(str(ex))
                            pass
        
                        return redirect('user_list')
                    errors.append({"message": _("User creation failed")})
            except UserUpdateError as e:
                # e.g. duplicate email (Keycloak): show translated message
                errors.append({'message': str(e)})
            except Exception as e:
                logger.exception("ERROR: Problem creating user")
                errors.append({'message': _("User creation failed") + ": " + str(e)})
            # reverting changes
            if user:
                user_roles = auth_backend.get_roles(user)
                for role in user_roles:
                    try:
                        if role in role_membership_added:
                            auth_backend.remove_from_role(user, role)
                    except:
                        pass

                if user_role_created:
                    try:
                        user_role = auth_backend.get_primary_role(user.username)
                        auth_backend.delete_role(user_role)
                    except:
                        pass

                if user_created:
                    try:
                        auth_backend.delete_user(user)
                    except:
                        pass
            return _user_add_form_response(request, form, show_pass_form, errors=errors)

        else:
            return _user_add_form_response(request, form, show_pass_form)
    else:
        form = UserCreateForm()
        return _user_add_form_response(request, form, show_pass_form)
    
    
def _user_add_form_response(request, form, show_pass_form, errors=None):
    """
    Renders user_add.html. After a rejected POST, the roles selected
    by the admin are kept checked.
    """
    roles = auth_backend.get_all_roles_details(exclude_system=True)
    for role in roles:
        role['checked'] = ('role-' + role['name']) in request.POST
    roles.sort(key=default_sorter)
    response = {'form': form, 'roles': roles, 'show_pass_form': show_pass_form}
    if errors is not None:
        response['errors'] = errors
    return render(request, 'user_add.html', response)


def _user_update_form_response(request, username, editable, message=None, selected_user_overrides=None):
    selected_user = auth_backend.get_user_details(user=username)
    selected_user = dict(selected_user) if selected_user else {}
    if selected_user_overrides:
        selected_user.update(selected_user_overrides)
    roles = auth_utils.get_all_roles_checked_by_user(username)
    response_ctx = {
        'uid': username,
        'selected_user': selected_user,
        'user': request.user,
        'roles': roles,
        'read_only_users': settings.AUTH_READONLY_USERS,
        'editable': editable,
    }
    if message:
        response_ctx['message'] = message
    if auth_backend.check_group_support():
        response_ctx['groups'] = auth_utils.get_all_groups_checked_by_user(username)
    return render(request, 'user_update.html', response_ctx)

@login_required()
@superuser_required
def user_update(request, username):
    try:
        if request.method == 'POST':
            assigned_roles = []
            for key in request.POST:
                if key.startswith('role-'):
                    assigned_roles.append(key[len('role-'):])
                
            is_staff = False
            if 'is_staff' in request.POST:
                is_staff = True
                
            is_superuser = False
            if 'is_superuser' in request.POST:
                is_superuser = True
                is_staff = True

            # Must check the target user, not the logged-in admin
            editable = _is_user_editable(username)
            if not editable:
                return _user_update_form_response(
                    request, username, editable,
                    message=_("User is not editable"),
                    selected_user_overrides={
                        'email': request.POST.get('email'),
                        'first_name': request.POST.get('first_name'),
                        'last_name': request.POST.get('last_name'),
                        'is_staff': is_staff,
                        'is_superuser': is_superuser,
                    },
                )

            # Los roles no editables se muestran marcados pero desactivados, así que no llegan en el
            # POST; como update_user sustituye la lista completa, se añaden para no quitárselos
            for role in auth_utils.get_all_roles_checked_by_user(username):
                if role.get('editable') is False and role.get('checked') and role.get('name') not in assigned_roles:
                    assigned_roles.append(role.get('name'))

            # The groups tab is hidden in user_update.html, so the POST has no group
            # data: 'groups' must not be passed or the backend would clear them
            try:
                if settings.AUTH_READONLY_USERS:
                    success = auth_backend.update_user(
                        username,
                        superuser=is_superuser,
                        staff=is_staff,
                        roles=assigned_roles
                    )
                else:
                    success = auth_backend.update_user(
                            username,
                            email=request.POST.get('email'),
                            first_name=request.POST.get('first_name'),
                            last_name=request.POST.get('last_name'),
                            superuser=is_superuser,
                            staff=is_staff,
                            roles=assigned_roles
                    )
            except UserUpdateError as e:
                # e.g. duplicate email in Keycloak: keep form open and show message
                return _user_update_form_response(
                    request, username, editable,
                    message=str(e),
                    selected_user_overrides={
                        'email': request.POST.get('email'),
                        'first_name': request.POST.get('first_name'),
                        'last_name': request.POST.get('last_name'),
                        'is_staff': is_staff,
                        'is_superuser': is_superuser,
                    },
                )

            if not success:
                return _user_update_form_response(
                    request, username, editable,
                    message=_("User update failed"),
                    selected_user_overrides={
                        'email': request.POST.get('email'),
                        'first_name': request.POST.get('first_name'),
                        'last_name': request.POST.get('last_name'),
                        'is_staff': is_staff,
                        'is_superuser': is_superuser,
                    },
                )

            if is_superuser or is_staff:
                try:
                    auth_utils.config_staff_user(username)
                except Exception:
                    logger.exception("Error configuring staff user: %s", username)

            return redirect('user_list')
        else:
            selected_user = auth_backend.get_user_details(user=username)
            editable = _is_user_editable(selected_user.get('username') if selected_user else username)
            response = {
                'uid': username,
                'selected_user': selected_user,
                'user': request.user,
                'roles': auth_utils.get_all_roles_checked_by_user(username),
                'read_only_users': settings.AUTH_READONLY_USERS,
                'editable': editable
                }
            if auth_backend.check_group_support():
                response['groups'] = auth_utils.get_all_groups_checked_by_user(username)
            return render(request, 'user_update.html', response)
    except BackendNotAvailable:
        message = _("The authentication server is not available. Try again later or contact system administrators.")
        return render(request, 'user_update.html', {'uid': username, 'selected_user': None, 'user': None, 'groups': [], 'roles': [], 'read_only_users': settings.AUTH_READONLY_USERS, 'editable': False, 'message': message})
        
@login_required()
@superuser_required
def user_delete(request, username):
    if request.method == 'POST':
        if not _is_user_editable(username):
            status = 403
            response = {
                'deleted': False,
                'message': _("User is not editable")
            }
        elif auth_backend.delete_user(user=username):
            status = 200
            response = {
                'deleted': True
            }
        else:
            status = 400
            response = {
                'deleted': False,
                'message': _("User deletion failed")
            }
        return HttpResponse(json.dumps(response, indent=4), content_type='application/json', status=status)

def sort_by_name(a_dict):
    return a_dict.get('name')

@login_required()
@superuser_required
def group_list(request):
    response = {
        'groups': sorted(auth_backend.get_all_groups_details(), key=sort_by_name)
    }     
    return render(request, 'group_list.html', response)

@login_required()
@superuser_required
def group_add(request):        
    if request.method == 'POST':
        form = UserGroupForm(request.POST)
        message = None
        if form.is_valid():
            try:
                if _valid_name_regex.search(form.data['name']) == None:
                    message = _("Invalid user group name: '{value}'. Identifiers must begin with a letter or an underscore (_). Subsequent characters can be letters, underscores or numbers").format(value=form.data['name'])
                    raise Exception
                auth_backend.add_group(form.data['name'], desc=form.data['description'])
                return redirect('group_list')
            
            except Exception as e:
                print(str(e))
                return render(request, 'group_add.html', {'form': form, 'message': message})
                
        else:
            return render(request, 'group_add.html', {'form': form})
        
    else:
        form = UserGroupForm()
        return render(request, 'group_add.html', {'form': form})
  
@login_required()
@superuser_required
def group_delete(request, group_name):
    if request.method == 'POST':
        auth_backend.delete_group(group_name)
        response = {
            'deleted': True
        }     
        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')

@login_required()
@superuser_required
def role_list(request):
    response = {
        'roles': sorted(auth_backend.get_all_roles_details(), key=sort_by_name)
    }     
    return render(request, 'role_list.html', response)


@login_required()
@superuser_required
def role_add(request):        
    if request.method == 'POST':
        form = UserRoleForm(request.POST)
        message = None
        if form.is_valid():
            try:
                if form.data['name'] == 'admin':
                    message = _("Admin is a reserved role")
                    raise Exception
                
                if _valid_name_regex.search(form.data['name']) == None:
                    message = _("Invalid user role name: '{value}'. Identifiers must begin with a letter or an underscore (_). Subsequent characters can be letters, underscores or numbers").format(value=form.data['name'])
                    raise Exception
                auth_backend.add_role(form.data['name'], desc=form.data['description'])
                signals.role_added.send(sender=None, role=form.data.get('name'))
                return redirect('role_list')
            
            except Exception as e:
                print(str(e))
                return render(request, 'role_add.html', {'form': form, 'message': message})
                
        else:
            return render(request, 'role_add.html', {'form': form})
        
    else:
        form = UserRoleForm()
        return render(request, 'role_add.html', {'form': form})
  
@login_required()
@superuser_required
def role_delete(request, role_name):
    if request.method == 'POST':
        if role_name in auth_backend.get_system_roles():
            status = 400
            response = {
                'deleted': False,
                'message': _("System roles can't be deleted")
            }
        elif auth_backend.delete_role(role_name):
            response = {
               'deleted': True
            }
            status = 200
        else:
            status = 400
            response = {
                'deleted': False,
                'message': _("The role could not be deleted")
            }
        return HttpResponse(json.dumps(response, indent=4), content_type='application/json', status=status)

@login_required()
def has_group(request):
    """
    GET /gvsigonline/auth/has-group/?group=groupname
    returns {"response": true} or {"response": false} para el usuario actual
    returns 401 si no está autenticado
    returns 400 para otros errores (por ejemplo falta el parámetro group)
    """
    group = request.GET.get('group')
    if not group:
        return JsonResponse({"response": "error"}, status=400)
    return JsonResponse({
        "response": auth_backend.has_group(request, group)
    })

@login_required()
def has_role(request):
    """
    GET /gvsigonline/auth/has-role/?role=rolename
    returns {"response": true} or {"response": false} para el usuario actual
    returns 401 si no está autenticado
    returns 400 para otros errores (por ejemplo falta el parámetro role)
    """
    role = request.GET.get('role')
    if not role:
        return JsonResponse({"response": "error"}, status=400)
    return JsonResponse({
        "response": auth_backend.has_role(request, role)
    })

@login_required()
def get_groups(request):
    """
    GET /gvsigonline/auth/get-groups/
    returns ["group1", "group2"] para el usuario actual
    returns 401 si no está autenticado
    """
    return JsonResponse(auth_backend.get_groups(request), safe=False)

def _user_from_jwt(token):
    """
    Validate a JWT with the same decoder as the REST API and return the user.
    Returns None when the token is missing, expired, badly signed or the user
    is disabled.
    """
    from rest_framework_jwt.authentication import JSONWebTokenAuthentication
    from rest_framework_jwt.settings import api_settings

    if token.startswith('JWT '):
        token = token[4:]
    elif token.startswith('Bearer '):
        token = token[7:]
    token = token.strip()
    if not token:
        return None
    try:
        payload = api_settings.JWT_DECODE_HANDLER(token)
        return JSONWebTokenAuthentication().authenticate_credentials(payload)
    except Exception:
        logger.info('GeoServer authkey rejected an invalid JWT')
        return None

def _roles_for_geoserver(user):
    """
    Role names as stored in gvSIG Online. GeoServer's authkey user-group
    service uppercases each name and prefixes ROLE_, which is the same
    transformation used when layer rules are written.
    """
    roles = []
    seen = set()
    for role in auth_backend.get_roles(user):
        if not isinstance(role, str):
            continue
        role = role.strip()
        if not role or ',' in role or '"' in role:
            logger.warning('Skipping role %r for GeoServer authkey', role)
            continue
        if role not in seen:
            seen.add(role)
            roles.append(role)
    return roles

@require_http_methods(["GET"])
def geoserver_authkey(request):
    """
    GET /gvsigonline/auth/geoserver-authkey/?authkey=<jwt>

    Called by GeoServer's authkey web-service mapper. Returns
    {"user": "<username>", "roles": "role1,role2"} when the JWT is valid.
    Roles are the names stored in gvSIG Online. GeoServer adds the ROLE_ prefix.
    Returns 403 when the token is missing or not valid. The error body has
    no "user" property, so the mapper does not authenticate the request.
    """
    logger.info('Petición de authkey recibida')
    user = _user_from_jwt(request.GET.get('authkey', ''))
    if user is None or not user.is_active:
        return JsonResponse({}, status=403)
    username = user.get_username()
    if not username or '"' in username:
        return JsonResponse({}, status=403)
    payload = {'user': username}
    roles = _roles_for_geoserver(user)
    if roles:
        payload['roles'] = ','.join(roles)
    logger.info('geoserver_authkey respuesta: %s', payload)
    return JsonResponse(payload)

@login_required()
def get_roles(request):
    """
    GET /gvsigonline/auth/get-roles/
    returns ["role1", "role2"] para el usuario actual
    returns 401 si no está autenticado
    """
    return JsonResponse(auth_backend.get_roles(request), safe=False)

"""
TODO:

GET /gvsigonline/auth/has-role/?user=username&role=rolename
returns {"response": true} or {"response": false}
returns 401 si no está autenticado
returns 403 si no lo invoca un superusuario o username
returns 400 para otros errores (por ejemplo falta el parámetro role)

GET /gvsigonline/auth/has-group/?user=username&group=groupname
returns {"response": true} or {"response": false}
returns 401 si no está autenticado
returns 403 si no lo invoca un superusuario o username
returns 400 para otros errores (por ejemplo falta el parámetro group)

GET /gvsigonline/auth/get-roles/?user=username
returns ["role1", "role2"]
returns 403 si no lo invoca un superusuario o username
returns 401 si no está autenticado

GET /gvsigonline/auth/get-groups/?user=username
returns ["group1", "group2"]
returns 403 si no lo invoca un superusuario o username
returns 401 si no está autenticado
"""
