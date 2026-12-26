"""With the login at Keycloak the passwords and second factors are managed there, and the pages of the SSO for them are closed."""
import logging
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils.translation import gettext as _
from sso.keycloak import sync
from sso.keycloak.client import KeycloakAdmin, KeycloakError, realm_url

logger = logging.getLogger(__name__)


def security_page():
    """Password and second factors of the user"""
    return f'{realm_url()}/account/account-security/signing-in'


def login_page():
    """It has the link for a forgotten password"""
    return reverse('keycloak:login')


def managed_by_keycloak(page):
    """
    Decorator for the views that change passwords or second factors, or log in with them: they redirect to the page
    of Keycloak instead. GET and POST, because what the view would check or save is outdated.
    """
    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if settings.SSO_KEYCLOAK_LOGIN:
                return HttpResponseRedirect(page())
            return view(request, *args, **kwargs)
        return wrapped
    return decorator


def reset_second_factor(user, request):
    """Returns the number of devices that were removed in Keycloak, or None with a message for the admin if it failed."""
    try:
        return sync.reset_second_factor(KeycloakAdmin(), user)
    except (KeycloakError, ValueError) as e:
        logger.error('The second factor of user %s could not be reset: %s', user.pk, e)
        if isinstance(e, ValueError):
            message = _('The user is not yet in Keycloak, so there is no 2-step verification to reset.')
        else:
            message = _('The 2-step verification could not be reset, or only some of the devices were deleted. Please try again.')
        messages.error(request, message, fail_silently=True)
        return None


def end_sessions(user):
    """Returns False if the sessions at Keycloak could not be ended."""
    try:
        sync.end_sessions(KeycloakAdmin(), user)
    except KeycloakError as e:
        logger.error('The sessions of user %s at Keycloak could not be ended: %s', user.pk, e)
        return False
    return True


def send_password_email(user, request):
    """For a new user: Keycloak sends the mail with the link to set the password."""
    try:
        admin = KeycloakAdmin()
        # the user may be new and not yet in Keycloak
        for change in sync.sync_user(admin, user, sync.Lookup(admin)):
            if change.startswith('WARNING'):
                logger.error('Keycloak sync, user %s: %s', user.pk, change)
        sync.send_password_email(admin, user)
    except (KeycloakError, ValueError) as e:
        # The user is saved in the SSO. Somebody has to know that the mail is missing.
        logger.error('User %s got no mail to set a password: %s', user.pk, e)
        messages.error(request, _('The mail to set a password could not be sent. The user can request one on the login '
                                  'page with "Forgot password".'), fail_silently=True)
