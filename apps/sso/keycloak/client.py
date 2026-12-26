"""HTTP access to Keycloak: the admin API (as the service account of the SSO client) and the OIDC endpoints."""
import time
from functools import lru_cache

import jwt
import requests

from django.conf import settings

TIMEOUT = (3, 10)  # seconds to connect and to wait for an answer
# Keycloak only accepts tokens with this scope at the admin API. It is an optional scope of the client, so that the
# tokens of the logins don't have it.
ADMIN_SCOPE = 'kc-admin-api'


class KeycloakError(Exception):
    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class KeycloakNotReachable(KeycloakError):
    """There is no point in trying the next object."""


def realm_url():
    return f'{settings.SSO_KEYCLOAK_URL}/realms/{settings.SSO_KEYCLOAK_REALM}'


def endpoint(name):
    return f'{realm_url()}/protocol/openid-connect/{name}'


def _send(method, url, session=requests, **kwargs):
    try:
        response = session.request(method, url, timeout=TIMEOUT, **kwargs)
    except requests.RequestException as e:
        raise KeycloakNotReachable(f'Keycloak is not reachable: {e.__class__.__name__}') from e
    if not response.ok:
        # only the answer: the request can contain secrets and password hashes
        raise KeycloakError(f'{method} {url}: HTTP {response.status_code} {response.text[:300]}', response.status_code)
    return response


def token_request(**data):
    data.update(client_id=settings.SSO_KEYCLOAK_CLIENT_ID, client_secret=settings.SSO_KEYCLOAK_CLIENT_SECRET)
    return _send('POST', endpoint('token'), data=data).json()


@lru_cache()
def _jwks_client(url):
    # keeps the keys and fetches them again for an unknown kid
    return jwt.PyJWKClient(url, timeout=TIMEOUT[1])


def decode_id_token(id_token):
    """Raises jwt.PyJWTError if the token is invalid or the keys can't be fetched."""
    key = _jwks_client(endpoint('certs')).get_signing_key_from_jwt(id_token).key
    return jwt.decode(id_token, key, algorithms=['RS256'], audience=settings.SSO_KEYCLOAK_CLIENT_ID,
                      issuer=realm_url(), leeway=10, options={'require': ['exp', 'iat', 'sub', 'nonce', 'auth_time']})


class KeycloakAdmin:
    """
    Admin API of one realm, by default as the service account of the SSO client. keycloak_setup passes its own
    get_token for the bootstrap admin.
    """

    def __init__(self, get_token=None):
        self._get_token = get_token or (lambda: token_request(grant_type='client_credentials', scope=ADMIN_SCOPE))
        self._session = requests.Session()  # keeps the connection open, a full sync has many requests
        self._token = None
        self._expires_at = 0

    def _authorization(self):
        if time.time() > self._expires_at:
            data = self._get_token()
            self._token = data['access_token']
            self._expires_at = time.time() + data['expires_in'] - 10
        return {'Authorization': f'Bearer {self._token}'}

    def request(self, method, path, **kwargs):
        url = f'{settings.SSO_KEYCLOAK_URL}/admin/realms{path}'
        return _send(method, url, session=self._session, headers=self._authorization(), **kwargs)

    def realm(self, method, path, **kwargs):
        return self.request(method, f'/{settings.SSO_KEYCLOAK_REALM}{path}', **kwargs)

    def get(self, path, **params):
        return self.realm('GET', path, params=params).json()

    def get_or_none(self, path):
        try:
            return self.get(path)
        except KeycloakError as e:
            if e.status_code == 404:
                return None
            raise
