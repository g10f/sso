"""Login at Keycloak: the SSO is an OIDC client (code flow with PKCE) and keeps its own session afterwards."""
import datetime
import logging
import secrets
import time
from base64 import urlsafe_b64encode
from hashlib import sha256
from urllib.parse import urlencode, urlsplit
from uuid import UUID

import jwt

from django.conf import settings
from django.contrib.auth import REDIRECT_FIELD_NAME, get_user_model, logout as auth_logout
from django.core import signing
from django.core.exceptions import ObjectDoesNotExist
from django.http import Http404, HttpResponse, QueryDict
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.utils.translation import get_language
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.http import require_GET

from sso.auth import KEYCLOAK_SID_KEY, auth_login
from sso.auth.utils import get_safe_login_redirect_url
from sso.auth.views import TWO_FACTOR_PARAM, get_success_url
from sso.keycloak.client import KeycloakAdmin, KeycloakError, decode_id_token, endpoint, realm_url, token_request
from sso.keycloak.sync import require_second_factor
from sso.utils.url import get_base_url

logger = logging.getLogger(__name__)

SALT = 'sso.keycloak.login'
COOKIE_PREFIX = 'kc_login_'
COOKIE_PATH = '/keycloak/'  # login and callback
MAX_OPEN_LOGINS = 5
CLOCK_SKEW = 60  # seconds the clock of Keycloak may be behind
LOGIN_MAX_AGE = 1800  # seconds the user has for the login page of Keycloak
# Values of the claim amr that stand for a second factor: one-time password, security key, and passkey or one-time
# password that was just set up. The login flow of the realm has to set them, see keycloak_setup.
AMR_SECOND_FACTOR = {'otp', 'hwk', 'mfa'}


def _cookie_name(state):
    # one cookie for each login, so that logins in two tabs don't overwrite each other
    return f'{COOKIE_PREFIX}{state[:8]}'


def _callback_uri():
    return get_base_url() + reverse('keycloak:callback')


def _check_enabled():
    if not settings.SSO_KEYCLOAK_LOGIN:
        raise Http404()


def _error(request, message, next_url=None):
    logger.warning('Keycloak login failed: %s', message)
    query = f'?{urlencode({REDIRECT_FIELD_NAME: next_url})}' if next_url else ''
    context = {'login_url': reverse('auth:login') + query}
    return TemplateResponse(request, 'sso_keycloak/login_error.html', context, status=400)


def _start_login(next_url, display=None, two_factor=False, reauthenticate=False, is_retry=False):
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip('=')
    params = {'client_id': settings.SSO_KEYCLOAK_CLIENT_ID, 'response_type': 'code', 'scope': 'openid',
              'redirect_uri': _callback_uri(), 'state': state, 'nonce': nonce,
              'code_challenge': challenge, 'code_challenge_method': 'S256', 'ui_locales': get_language() or 'en'}
    # A client of the SSO can ask for a new login. The SSO session is new after the callback, so the request has to
    # reach Keycloak, which otherwise answers from its own session without asking the user.
    client_params = QueryDict(urlsplit(next_url).query)
    reauthenticate = reauthenticate or 'login' in client_params.get('prompt', '').split()
    if reauthenticate:
        params['prompt'] = 'login'
    elif client_params.get('max_age', '').isdecimal():
        params['max_age'] = client_params['max_age']

    response = redirect(f"{endpoint('auth')}?{urlencode(params)}")
    data = {'state': state, 'nonce': nonce, 'verifier': verifier, 'next': next_url, 'display': display,
            'two_factor': two_factor, 'is_retry': is_retry,
            # the user could remove prompt=login from the address, so the callback has to check it
            'min_auth_time': int(time.time()) - CLOCK_SKEW if reauthenticate else 0}
    response.set_cookie(_cookie_name(state), signing.dumps(data, salt=SALT, compress=True), max_age=LOGIN_MAX_AGE,
                        path=COOKIE_PATH, secure=settings.SESSION_COOKIE_SECURE, httponly=True,
                        samesite='Lax')
    return response


@never_cache
@require_GET
def login(request):
    _check_enabled()
    two_factor = request.GET.get(TWO_FACTOR_PARAM, 'False').lower() in ('true', '1', 't')
    # Somebody who is logged in only comes here to confirm the login (admin pages, max_age) or for the second factor
    reauthenticate = request.user.is_authenticated
    response = _start_login(get_safe_login_redirect_url(request), request.GET.get('display'), two_factor, reauthenticate)
    # Logins that were not finished leave their cookie. Too many of them would make the request header too large.
    old_cookies = [name for name in request.COOKIES if name.startswith(COOKIE_PREFIX)]
    if len(old_cookies) >= MAX_OPEN_LOGINS:
        for name in old_cookies:
            response.delete_cookie(name, path=COOKIE_PATH, samesite='Lax')
    return response


@never_cache
@require_GET
def callback(request):
    _check_enabled()
    state = request.GET.get('state', '')
    try:
        login_data = signing.loads(request.COOKIES.get(_cookie_name(state), ''), salt=SALT, max_age=LOGIN_MAX_AGE)
    except signing.BadSignature:  # includes SignatureExpired and a missing cookie
        return _error(request, 'no login was started in this browser, or it took too long')
    response = _finish_login(request, state, login_data)
    response.delete_cookie(_cookie_name(state), path=COOKIE_PATH, samesite='Lax')
    return response


def _finish_login(request, state, login_data):
    next_url = login_data['next']
    if not constant_time_compare(state, login_data['state']):
        return _error(request, 'wrong state', next_url)
    if 'code' not in request.GET:
        return _error(request, f"Keycloak answered with error {request.GET.get('error', '')[:50]!r}", next_url)

    try:
        tokens = token_request(grant_type='authorization_code', code=request.GET['code'],
                               redirect_uri=_callback_uri(), code_verifier=login_data['verifier'])
        claims = decode_id_token(tokens['id_token'])
    except (KeycloakError, jwt.PyJWTError, KeyError, ValueError) as e:
        return _error(request, f'{e.__class__.__name__}: {e}', next_url)
    if not constant_time_compare(claims['nonce'], login_data['nonce']):
        return _error(request, 'wrong nonce', next_url)

    # Only the id identifies the user, never the email address. Unknown users are not created: the SSO is the
    # source of the users.
    try:
        user = get_user_model().objects.get(uuid=UUID(claims['sub']), is_active=True)
    except (ObjectDoesNotExist, ValueError):
        return _error(request, f"no active user with id {claims['sub']}", next_url)

    auth_time = int(claims['auth_time'])
    if auth_time < login_data['min_auth_time']:
        return _error(request, f'user {user.pk} has not logged in again', next_url)

    # The login flow of Keycloak asks everybody for the second factor who has one or needs one. It is missing if the user
    # doesn't need one (but this client demands it), if Keycloak has answered from an older session, or if the role has
    # not been synced yet. In all cases a new login with the role helps, there the user can set up a second factor.
    is_verified = bool(AMR_SECOND_FACTOR.intersection(claims.get('amr') or []))
    if not is_verified and (login_data['two_factor'] or user.is_mfa_required):
        if login_data['is_retry']:
            logger.error('Keycloak has not asked user %s for a second factor. Is the login flow correct?', user.pk)
            return _error(request, f'second factor of user {user.pk} is missing', next_url)
        try:
            require_second_factor(KeycloakAdmin(), user)
        except KeycloakError as e:
            logger.error('User %s could not get the role for the second factor: %s', user.pk, e)
            return _error(request, f'second factor of user {user.pk} is missing', next_url)
        return _start_login(next_url, login_data['display'], login_data['two_factor'], reauthenticate=True, is_retry=True)

    user.backend = settings.DEFAULT_AUTHENTICATION_BACKEND
    user._auth_time = auth_time
    user._auth_keycloak = {'sid': claims.get('sid'), 'is_verified': is_verified}
    auth_login(request, user)
    # last_login becomes the auth_time of the tokens for the clients. auth_login sets it to now, which is wrong when
    # Keycloak answered from an older session.
    last_login = datetime.datetime.fromtimestamp(auth_time, datetime.UTC)
    get_user_model().objects.filter(pk=user.pk).update(last_login=last_login)
    return redirect(get_success_url(user, next_url, login_data['display'], mfa_check=False))


def end_keycloak_session(session_id):
    """
    Logout from the SSO also ends the session at Keycloak. With the admin API, because the end_session endpoint asks
    the user for a confirmation without an id_token_hint, and the id_token is too large for the session cookie.
    """
    try:
        KeycloakAdmin().realm('DELETE', f'/sessions/{session_id}')
    except KeycloakError as e:
        if e.status_code != 404:  # 404: the session has already ended
            logger.error('The Keycloak session could not be ended: %s', e)


@never_cache
@require_GET
@xframe_options_exempt
def frontchannel_logout(request):
    """
    Keycloak loads this page in an iframe when the user logs out there. There is no server-side session that a
    back-channel logout could delete. Only works if both hosts are in the same site (SameSite=Lax).
    """
    _check_enabled()
    session_id = request.session.get(KEYCLOAK_SID_KEY)
    if session_id and request.GET.get('iss') == realm_url() and \
            constant_time_compare(request.GET.get('sid', ''), session_id):
        auth_logout(request)
    return HttpResponse('')
