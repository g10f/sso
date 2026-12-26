"""
Client ids in Keycloak. An application is one client that only carries its roles (e.g. "shop"), and the clients that log in are
separate ones: <application>-<kind>, and with several of the same kind <application>-<kind>-<detail> (e.g. "shop-web",
"shop-app-ios", "shop-app-android"). The console of Keycloak shows these ids next to every role.
"""
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _
from sso.accounts.models import Application
from sso.oauth2.models import Client

# exist in every realm
BUILT_IN_CLIENT_IDS = {'account', 'account-console', 'admin-cli', 'broker', 'realm-management', 'security-admin-console'}

# words in the name of a client that don't tell it apart from the others
FILLER_WORDS = {'account', 'app', 'application', 'client', 'konto', 'login', 'server', 'service', 'web', 'webapp'}


def _slug(text):
    # every other character separates words: slugify alone would turn "shop.example.com" into "shopexamplecom"
    return slugify(re.sub(r'[\W_]+', ' ', text))[:80].strip('-') or 'app'


def _application_slugs(exclude=None):
    return {_slug(title) for title in Application.objects.exclude(pk=exclude).values_list('title', flat=True)}


def is_reserved(client_id):
    """True if it belongs to Keycloak, to the SSO itself or to the roles of an application."""
    return client_id in BUILT_IN_CLIENT_IDS | {settings.SSO_KEYCLOAK_CLIENT_ID} | _application_slugs()


class ClientIdFormMixin:
    """For the forms of a client in which an administrator can enter the id."""

    def clean_keycloak_client_id(self):
        client_id = self.cleaned_data['keycloak_client_id']
        # only a new value: an application with this name must not prevent other changes of the client
        if client_id and 'keycloak_client_id' in self.changed_data:
            if is_reserved(client_id) or Client.objects.filter(keycloak_client_id=client_id).exclude(pk=self.instance.pk).exists():
                raise ValidationError(_('This client ID is already used by another client, by Keycloak or for the roles of an application.'))
        return client_id


def role_container_id(application):
    """
    Follows the title of the application, no application knows this id. Applications with the same name all get a suffix.
    """
    slug = _slug(application.title)
    if slug in BUILT_IN_CLIENT_IDS | {settings.SSO_KEYCLOAK_CLIENT_ID} | _application_slugs(exclude=application.pk) \
            or Client.objects.filter(keycloak_client_id=slug).exists():
        return f'{slug}-{application.uuid.hex[:8]}'
    return slug


def get_kind(client):
    """
    What the client is. The type in the SSO only tells whether it can keep a secret, so the redirect uris have to help:
    web (site with a server), spa (runs in the browser), app (phone or desktop), device (TV or command line, login with a
    device code) or service (no user).
    """
    if client.type == 'service':
        return 'service'
    uris = [urlsplit(uri) for uri in client.redirect_uris.split()]
    # an app is called with its own scheme, e.g. com.example.app:/callback
    schemes = {uri.scheme in ('http', 'https') for uri in uris if uri.hostname not in ('localhost', '127.0.0.1')}
    if client.type == 'web':
        return 'app' if schemes == {False} else 'web'
    if False in schemes:
        return 'app'
    if not uris and client.device_authorization_grant:
        return 'device'
    # also a desktop app that only uses localhost: it can't be told from a browser app in development
    return 'spa'


def _words(text, ignored):
    return '-'.join(word for word in _slug(text).split('-') if word not in ignored)


def _get_detail(client, prefix):
    """The words of the name that are not in the name of the application, of a host name only the first part."""
    name = re.sub(r'\b(?:www\.)?([\w-]+)(?:\.[\w-]+)+', r'\1', client.name)
    return _words(name, FILLER_WORDS | set(prefix.split('-')) | {prefix.replace('-', '')})


def ensure_client_id(client, current=None):
    """
    Proposes an id for a client that has none yet, and saves it. It must not follow later changes of the names: from the move
    to Keycloak on it is part of the configuration of the application. current is the id that the client has in Keycloak: it is
    used again if the value in the SSO got lost, e.g. because an old version was restored in the admin.
    """
    if client.keycloak_client_id:
        return
    if current and _save_client_id(client, current):
        return
    kind = get_kind(client)
    if client.application:
        prefix = _slug(client.application.title)
        if prefix in _application_slugs(exclude=client.application.pk):
            # otherwise the client would look like one of the other application
            prefix = f'{prefix}-{client.application.uuid.hex[:8]}'
    else:
        prefix = _words(client.name, FILLER_WORDS) or _slug(client.name)
    candidates = [f'{prefix}-{kind}', f'{prefix}-{kind}-{client.uuid.hex[:8]}']
    if client.application and sum(get_kind(other) == kind for other in client.application.client_set.all()) > 1:
        # the kind alone would not tell which one it is
        detail = _get_detail(client, prefix)
        if detail:
            candidates.insert(0, f'{prefix}-{kind}-{detail}')
    for client_id in candidates:
        if not is_reserved(client_id) and _save_client_id(client, client_id):
            return
    raise ValueError('no free client id for Keycloak was found, please enter one')


def _save_client_id(client, client_id):
    """False if another client has it."""
    try:
        with transaction.atomic():
            # update(): no signal, this is called by the sync itself. Only an empty value: an administrator or another process
            # may have entered one in the meantime.
            Client.objects.filter(pk=client.pk, keycloak_client_id='').update(keycloak_client_id=client_id)
    except IntegrityError:
        return False
    client.refresh_from_db(fields=['keycloak_client_id'])
    return True
