import logging
import math
import uuid

import time

from django.conf import settings
from django.contrib.auth import rotate_token, user_logged_in, load_backend, BACKEND_SESSION_KEY, _get_backends
from django.utils.crypto import constant_time_compare, salted_hmac
from sso.auth.utils import get_device_classes_for_user

logger = logging.getLogger(__name__)

SESSION_AUTH_DATE = 'iat'
DEVICE_KEY = 'dev'
SESSION_KEY = 'sub'
# shorter version of django _auth_user_hash
HASH_SESSION_KEY = 'au_hash'
# only set by a login at Keycloak: session id there, and whether a second factor was used
KEYCLOAK_SID_KEY = 'kc_sid'
KEYCLOAK_2FA_KEY = 'kc_2fa'
# time when the session at Keycloak ends
KEYCLOAK_EXPIRES_KEY = 'kc_exp'


def _get_user_session_key(request):
    try:
        return uuid.UUID(request.session[SESSION_KEY]).hex
    except ValueError:
        pass

    return None


def _get_user_key(user):
    if user is not None and user.is_authenticated:
        return user.uuid.hex

    return None


def auth_login(request, user, backend=None):
    """
    Persist a user id and a backend in the request. This way a user doesn't
    have to reauthenticate on every request. Note that data set during
    the anonymous session is retained when the user logs in.
    """
    if user is None:
        user = request.user

    session_auth_hash = get_session_auth_hash(user)
    expiry = getattr(user, '_auth_session_expiry', 0)
    device_id = getattr(user, '_auth_device_id', None)

    if SESSION_KEY in request.session:
        if _get_user_session_key(request) != _get_user_key(user) or (
            session_auth_hash and request.session.get(HASH_SESSION_KEY) != session_auth_hash):
            # To avoid reusing another user's session, create a new, empty
            # session if the existing session corresponds to a different
            # authenticated user.
            request.session.flush()
    else:
        request.session.cycle_key()

    try:
        backend = backend or user.backend
    except AttributeError:
        backends = _get_backends(return_tuples=True)
        if len(backends) == 1:
            _, backend = backends[0]
        else:
            raise ValueError(
                'You have multiple authentication backends configured and '
                'therefore must provide the `backend` argument or set the '
                '`backend` attribute on the user.'
            )

    request.session[SESSION_KEY] = _get_user_key(user)
    request.session[BACKEND_SESSION_KEY] = backend
    request.session[HASH_SESSION_KEY] = session_auth_hash
    # a login at Keycloak can be older than this request
    request.session[SESSION_AUTH_DATE] = getattr(user, '_auth_time', None) or int(time.time())
    if device_id:
        request.session[DEVICE_KEY] = device_id

    # values of a previous login must not survive a login without them
    request.session.pop(KEYCLOAK_SID_KEY, None)
    request.session.pop(KEYCLOAK_2FA_KEY, None)
    request.session.pop(KEYCLOAK_EXPIRES_KEY, None)
    keycloak = getattr(user, '_auth_keycloak', None)
    if keycloak:
        request.session.pop(DEVICE_KEY, None)
        request.session[KEYCLOAK_SID_KEY] = keycloak['sid']
        request.session[KEYCLOAK_2FA_KEY] = keycloak['is_verified']
        request.session[KEYCLOAK_EXPIRES_KEY] = keycloak['expires_at']

    request.session.set_expiry(expiry)

    if hasattr(request, 'user'):
        request.user = user
    rotate_token(request)
    user_logged_in.send(sender=user.__class__, request=request, user=user)


def is_otp_login(user, is_two_factor_required):
    if is_two_factor_required or (hasattr(user, 'sso_auth_profile') and user.sso_auth_profile.is_otp_enabled):
        return get_default_device_cls(user)

    return None


def get_default_device_cls(user):
    device_classes = get_device_classes_for_user(user)
    if not device_classes:
        return None
    default = next(iter(device_classes))

    if hasattr(user, 'sso_auth_profile'):
        profile = user.sso_auth_profile
        if profile.default_device_id is not None:
            return next(filter(lambda d: d.device_id == profile.default_device_id, device_classes), default)

    return default


def auth_logout(request):
    """Ends the session of the SSO and the one at Keycloak, otherwise the next login would not ask for the password."""
    from django.contrib.auth import logout
    keycloak_session_id = request.session.get(KEYCLOAK_SID_KEY)
    logout(request)
    if keycloak_session_id and settings.SSO_KEYCLOAK_LOGIN:
        from sso.keycloak.views import end_keycloak_session
        end_keycloak_session(keycloak_session_id)


def verify_session_auth_hash(data, user, client=None):
    session_hash = data.get(HASH_SESSION_KEY)
    if session_hash:
        auth_hash = get_session_auth_hash(user, client)
        return constant_time_compare(session_hash, auth_hash)
    return False


def get_session_auth_hash(user, client=None):
    # Returns an HMAC of the password and client_secret field.
    if user is None:
        logger.debug("get_session_auth_hash with user == None")
        return ""
    key_salt = HASH_SESSION_KEY
    data = user.password
    # Without a change of the version the hash stays the same as before there was a version.
    if user.session_version:
        data += f'/{user.session_version}'
    # deactivate session when user was deactivated
    # TODO: write test
    if not user.is_active:
        data += "0"
    if client is not None:
        data += client.client_secret

    auth_hash = salted_hmac(key_salt, data, algorithm='sha256').hexdigest()
    return auth_hash[:10]


def is_keycloak_session_ended(session):
    """
    The session here must not outlast the one at Keycloak: Keycloak only reports the logout of sessions that it still knows.
    """
    session_id = session.get(KEYCLOAK_SID_KEY)
    if not session_id:
        return False
    if session.get(KEYCLOAK_EXPIRES_KEY, math.inf) < time.time():
        return True
    from sso.keycloak.models import EndedSession
    return EndedSession.objects.filter(session_id=session_id).exists()


def update_session_auth_hash(request, user):
    """
    Updating a user's password logs out all sessions for the user

    This function takes the current request and the updated user object from
    which the new session hash will be derived and updates the session hash
    appropriately to prevent a password change from logging out the session
    from which the password was changed.
    """
    if request.user == user:
        request.session[HASH_SESSION_KEY] = get_session_auth_hash(user)


def get_user(request, client=None):
    """
    Returns the user model instance associated with the given request session.
    If no user is retrieved an instance of `AnonymousUser` is returned.
    """
    from django.contrib.auth.models import AnonymousUser
    user = None
    try:
        user_id = _get_user_session_key(request)
        backend_path = request.session[BACKEND_SESSION_KEY]
    except KeyError:
        pass
    else:
        if backend_path in settings.AUTHENTICATION_BACKENDS:
            backend = load_backend(backend_path)
            user = backend.get_user(user_id)

            # Verify the session
            session_hash_verified = verify_session_auth_hash(request.session, user, client)
            if not session_hash_verified or is_keycloak_session_ended(request.session):
                request.session.flush()
                user = None

    return user or AnonymousUser()
