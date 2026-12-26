"""The API of the SSO also accepts access tokens of Keycloak, for applications that log in there."""
from uuid import UUID

import jwt

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist
from sso.keycloak.client import decode_access_token, realm_url
from sso.oauth2.models import Client


def is_keycloak_token(access_token):
    """Only decides who has to check the token. The issuer is not verified here."""
    if not settings.SSO_KEYCLOAK_URL:
        return False
    try:
        return jwt.decode(access_token, options={'verify_signature': False}).get('iss') == realm_url()
    except (jwt.PyJWTError, ValueError):
        return False


def get_auth_data(access_token):
    """
    (user, client, scopes) of the token. Raises jwt.PyJWTError, ValueError or ObjectDoesNotExist if it is not accepted.

    There is no hash of the password as in the tokens of the SSO: after a change of the password the token is valid until it
    expires. Deactivated users and clients are rejected at once.
    """
    claims = decode_access_token(access_token)
    if not claims['azp']:  # clients that have not been synced have an empty id
        raise ObjectDoesNotExist('the token has no client')
    client = Client.objects.select_related('user', 'application').get(keycloak_client_id=claims['azp'], is_active=True)
    if client.application and not client.application.is_active:
        raise ObjectDoesNotExist(f'the application of client {client.keycloak_client_id} is not active')
    if client.type == 'service':
        # The account of the client has another id in Keycloak than in the SSO. Keycloak adds client_id only if the client
        # got the token for itself (client scope service_account). A user, e.g. with a token from the time before the type of
        # the client was changed, must not get the permissions of the service account.
        if claims.get('client_id') != claims['azp']:
            raise ObjectDoesNotExist(f'the token of the service client {client.keycloak_client_id} is not its own')
        user = client.user
    else:
        user = get_user_model().objects.filter(uuid=UUID(claims['sub'])).first()
    if user is None or not user.is_active:
        raise ObjectDoesNotExist(f"no active user for the token of client {client.keycloak_client_id}, sub {claims['sub']}")
    # The scopes of the client in the SSO count, even if they have not been synced yet.
    return user, client, set(claims['scope'].split()) & set(client.scopes.split())
