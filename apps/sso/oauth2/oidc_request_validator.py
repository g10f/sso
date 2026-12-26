import base64
import logging
from datetime import timedelta
from uuid import UUID

from django.utils.crypto import constant_time_compare
from jwt import InvalidTokenError

from django.conf import settings
from django.contrib.auth import authenticate
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db.models import Exists, F, OuterRef
from django.utils import timezone
from django.utils.encoding import force_bytes
from oauthlib.oauth2 import InvalidClientError
from oauthlib.oauth2.rfc6749 import errors
from oauthlib.oauth2.rfc8628.grant_types import DeviceCodeGrant
from oauthlib.openid.connect.core.request_validator import RequestValidator
from . import userinfo
from .crypt import loads_jwt
from .models import BearerToken, RefreshToken, AuthorizationCode, Client, DeviceCode, check_redirect_uri, \
    CONFIDENTIAL_CLIENTS, CLIENT_RESPONSE_TYPES, DEVICE_CODE_GRANT_TYPE, get_client_id_format
from .oidc_token import get_idtoken_finalizer
from ..api.response import same_origin
from ..auth import verify_session_auth_hash
from ..keycloak.models import EndedSession

logger = logging.getLogger(__name__)


def get_client_id_and_secret_from_auth_header(request):
    """
    client_id and client_secret from a HTTP Basic Authorization header,
    or None if there is no such header or it can not be parsed
    """
    if 'Authorization' not in request.headers:
        return None
    http_authorization = request.headers['Authorization'].split(' ')
    if len(http_authorization) != 2 or http_authorization[0] != 'Basic':
        # e.g. a Bearer token
        return None
    try:
        data = base64.b64decode(force_bytes(http_authorization[1])).decode()
    except ValueError:
        # no base64 (binascii.Error) or no UTF-8 (UnicodeDecodeError), both are ValueErrors
        return None
    # only the first colon separates id and secret, the secret may contain colons (RFC 7617)
    client_id, separator, client_secret = data.partition(':')
    if not separator:
        return None
    return client_id, client_secret


def set_client_credentials_from_auth_header(request):
    # leaves the values from the request body untouched, when the header has no usable credentials
    credentials = get_client_id_and_secret_from_auth_header(request)
    if credentials is not None:
        request.client_id, request.client_secret = credentials


def _session_not_ended():
    """
    Checked when a code or token is used, and not only once when Keycloak reports the end of the session: a request that is just
    being processed at this moment would still create a new token afterwards.
    """
    return ~Exists(EndedSession.objects.filter(session_id=OuterRef('keycloak_session_id'), revokes_tokens=True))


def valid_authorization_codes():
    # authorization codes are short living, see also cleartokens command
    min_created_at = timezone.now() - timedelta(seconds=settings.SSO_AUTHORIZATION_CODE_AGE)
    # With the user in the same query: the token gets the hash of the version that was compared here.
    return AuthorizationCode.objects.filter(_session_not_ended(), is_valid=True, created_at__gte=min_created_at,
                                            session_version=F('user__session_version')).select_related('user')


def valid_refresh_tokens():
    min_created_at = timezone.now() - timedelta(seconds=settings.SSO_REFRESH_TOKEN_AGE)
    return RefreshToken.objects.filter(_session_not_ended(), is_active=True, created_at__gte=min_created_at)


class OIDCRequestValidator(RequestValidator):
    def _get_client(self, client_id, request):
        if request.client:
            # The client was already authenticated (e.g. by the Basic authorization header). A different or
            # malformed client_id in the request body is a client error, not a server error.
            try:
                is_same_client = request.client.uuid == UUID(client_id)
            except (ValueError, TypeError, AttributeError):
                is_same_client = False
            if not is_same_client:
                raise InvalidClientError(description='The client_id does not match the authenticated client.')
        else:
            try:
                request.client = Client.objects.get(uuid=client_id, is_active=True)
            except (ValidationError, ObjectDoesNotExist):
                # InvalidClientError is a FatalClientError (never redirected to the client) with error code
                # 'invalid_client'; a plain FatalClientError has no error code ("error": null).
                raise InvalidClientError(description='Invalid client_id.')
            self._record_client_id_format(client_id, request.client)
        return request.client

    @staticmethod
    def _record_client_id_format(client_id, client):
        # Record whether the client sends its client_id with or without dashes, to find the clients configured
        # with the dashed format. Only written when it changes, and with update() to keep last_modified.
        client_id_format = get_client_id_format(client_id, client)
        if client.client_id_format != client_id_format:
            Client.objects.filter(pk=client.pk).update(client_id_format=client_id_format)
            client.client_id_format = client_id_format

    @staticmethod
    def _normalize_client_id(client, request):
        # oauthlib >= 4 raises ServerError if request.client_id differs from client.client_id, so a client_id
        # sent in another notation of the same UUID (e.g. with dashes) is normalized. The client_id as sent is
        # kept for the aud claim of the id_token, see finalize_id_token.
        if not hasattr(request, 'sent_client_id'):
            request.sent_client_id = request.client_id
        request.client_id = client.client_id

    def is_pkce_required(self, client_id, request):
        client = self._get_client(client_id, request)
        return client.force_using_pkce

    def is_origin_allowed(self, client_id, origin, request, *args, **kwargs):
        client = self._get_client(client_id, request)
        for redirect_uri in client.redirect_uris.split():
             if same_origin(redirect_uri, origin):
                 return True

        return False

    def get_code_challenge(self, code, request):
        return request.client.authorization_code.code_challenge or None

    def get_code_challenge_method(self, code, request):
        return request.client.authorization_code.code_challenge_method or None

    def get_jwt_bearer_token(self, token, token_handler, request):
        raise NotImplementedError()

    def validate_jwt_bearer_token(self, token, scopes, request):
        raise NotImplementedError()

    def validate_id_token(self, token, scopes, request):
        raise NotImplementedError()

    def introspect_token(self, token, token_type_hint, request, *args, **kwargs):
        try:
            refresh_token = valid_refresh_tokens().select_related("bearer_token__user").get(token=token)
            if refresh_token.bearer_token.user.is_active and refresh_token.no_tokens_issued == 0:
                return {'username': refresh_token.user.username, 'token_type': 'refresh_token'}
            else:
                return None

        except RefreshToken.DoesNotExist:
            pass

        try:
            data = loads_jwt(token)
            data.update({'token_type': 'access_token'})
            return data
        except (InvalidTokenError, NotImplementedError, ValueError, KeyError):
            # loads_jwt raises a ValueError for a kid that is no UUID or belongs to no key
            pass

        return None

    # Ordered roughly in order of appearance in the authorization grant flow
    # Pre- and Post-authorization.
    def validate_client_id(self, client_id, request, *args, **kwargs):
        try:
            self._get_client(client_id, request)
            return True
        except (ObjectDoesNotExist, ValueError, ValidationError):
            logger.warning("validate_client_id failed for client_id: %s", client_id)
            return False

    def validate_redirect_uri(self, client_id, redirect_uri, request, *args, **kwargs):
        # We use the pre registered default uri
        client = self._get_client(client_id, request)
        return check_redirect_uri(client, redirect_uri)

    def get_default_redirect_uri(self, client_id, request, *args, **kwargs):
        return request.client.default_redirect_uri

    def validate_scopes(self, client_id, scopes, client, request, *args, **kwargs):
        requested_scopes = set(scopes)
        valid_scopes = set(client.scopes.split())
        if requested_scopes.issubset(valid_scopes):
            return True
        else:
            return False

    def get_default_scopes(self, client_id, request, *args, **kwargs):
        client = self._get_client(client_id, request)
        return client.scopes.split()

    def validate_response_type(self, client_id, response_type, client, request, *args, **kwargs):
        # currently we support "code", "token" and "id_token token"
        return response_type in CLIENT_RESPONSE_TYPES[client.type]

    # Post-authorization
    def save_authorization_code(self, client_id, code, request, *args, **kwargs):
        # Remember to associate it with request.scopes, request.redirect_uri
        # request.client, request.state and request.user (the last is passed in
        # post_authorization credentials, i.e. { 'user': request.user}.
        self._get_client(client_id, request)
        client = request.client
        nonce = request.nonce or ''
        state = request.state or ''

        code_challenge = request.code_challenge or ''
        if code_challenge:
            code_challenge_method = request.code_challenge_method or 'plain'
        else:
            code_challenge_method = ''

        otp_device = getattr(request.user, 'otp_device', None)
        authorization_code = AuthorizationCode(client=client, code=code['code'], user=request.user,
                                               otp_device=otp_device,
                                               is_verified_by_keycloak=getattr(request.user, 'is_verified_by_keycloak', False),
                                               keycloak_session_id=getattr(request.user, 'keycloak_session_id', ''),
                                               session_version=request.user.session_version,
                                               redirect_uri=request.redirect_uri, state=state,
                                               scopes=' '.join(request.scopes), code_challenge=code_challenge,
                                               code_challenge_method=code_challenge_method, nonce=nonce)
        authorization_code.save()

    # Token request
    def authenticate_client(self, request, *args, **kwargs):
        # is called for confidential clients
        # Whichever authentication method suits you, HTTP Basic might work
        if request.grant_type in ['client_credentials', 'password', 'refresh_token']:
            # http://tools.ietf.org/html/rfc6749#section-4.4
            if 'Authorization' in request.headers:
                set_client_credentials_from_auth_header(request)
        try:
            # 1. check the client_id
            client = self._get_client(request.client_id, request)
            # see oauthlib 4.0.0 oauth2/rfc6749/grant_types/base.py:197 (validate_client_confidential)
            self._normalize_client_id(client, request)
            # 2. check client_secret
            if not constant_time_compare(client.client_secret, request.client_secret):
                raise ObjectDoesNotExist('client_secret does not match')

            # 3. check that a user is associated to the client for grant_type == 'client_credentials'
            if request.grant_type == 'client_credentials':
                user = request.client.user
                if user:
                    user.last_login = timezone.now()
                    user.save(update_fields=['last_login'])
                    request.user = user
                    return True
                else:
                    # client misconfiguration (a client_credentials client without an
                    # associated user): authentication fails below. Log at warning so it
                    # does not trigger an admin email (mail_admins filters on ERROR).
                    logger.warning(
                        "missing user for client %s in authenticate_client with grant_type 'client_credentials'",
                        request.client)
            else:
                return True
        except (ObjectDoesNotExist, ValueError):
            logger.warning("authenticate_client failed for client_id: %s", request.client_id, exc_info=True)
            pass

        return False

    def authenticate_client_id(self, client_id, request, *args, **kwargs):
        # is called for non-confidential clients
        # Ensure client_id belong to a non-confidential client.
        client = self._get_client(client_id, request)
        if client.type in CONFIDENTIAL_CLIENTS:
            return False
        else:
            # see oauthlib 4.0.0 oauth2/rfc6749/grant_types/base.py:217 (validate_client_public)
            self._normalize_client_id(client, request)
            return True

    def validate_code(self, client_id, code, client, request, *args, **kwargs):
        # Validate the code belongs to the client. Add associated scopes
        # and user to request.scopes and request.user.
        try:
            if not hasattr(client, 'authorization_code'):
                # save the authorization_code for using in confirm_redirect_uri
                client.authorization_code = valid_authorization_codes().get(code=request.code, client__uuid=client_id)
            authorization_code = client.authorization_code
            request.user = authenticate(token=authorization_code)
            request.scopes = authorization_code.scopes.split()
            request.nonce = authorization_code.nonce

            return True
        except ObjectDoesNotExist:
            return False

    def confirm_redirect_uri(self, client_id, code, redirect_uri, client, *args, **kwargs):
        # You did save the redirect uri with the authorization code right?
        try:
            authorization_code = client.authorization_code
            # AuthorizationCode.objects.get(code=code, client__uuid=client_id, is_valid=True)
            if authorization_code.redirect_uri == redirect_uri:
                return True
            else:
                return False
        except ObjectDoesNotExist:
            return False

    def validate_grant_type(self, client_id, grant_type, client, request, *args, **kwargs):
        # Clients should only be allowed to use one type of grant.
        # In this case, it must be "authorization_code" or "refresh_token"
        client_type = client.type
        if client_type in ['web', 'native'] and grant_type in ["authorization_code", "refresh_token"]:
            return True
        elif client_type == 'service' and grant_type == 'client_credentials':
            return True
        elif client_type == 'trusted' and grant_type == 'password':
            return True
        elif client_type == 'native' and grant_type == DEVICE_CODE_GRANT_TYPE and client.device_authorization_grant:
            return True
        else:
            logger.warning("client_type and grant_type combination is invalid (%s, %s)", client_type, grant_type)

            return False

    def save_bearer_token(self, token, request, *args, **kwargs):
        if 'access_token' in token:
            bearer_token = BearerToken.objects.create(client=request.client, access_token=token['access_token'],
                                                      user=request.user)
            if 'refresh_token' in token:
                otp_device = getattr(request.user, 'otp_device', None)
                RefreshToken.objects.create(token=token['refresh_token'],
                                            keycloak_session_id=getattr(request.user, 'keycloak_session_id', ''),
                                            bearer_token=bearer_token)  # , otp_device=otp_device)

    def invalidate_authorization_code(self, client_id, code, request, *args, **kwargs):
        # Authorization codes are used once, invalidate it when a Bearer token
        # has been acquired.
        AuthorizationCode.objects.filter(code=code, is_valid=True).update(is_valid=False)

    # Device Authorization Grant (RFC 8628), called from oauthlib's DeviceCodeGrant.validate_token_request
    def validate_device_code(self, client_id, code, request, *args, **kwargs):
        """
        Look up a DeviceCode by its device_code and return its RFC 8628 3.5 polling status,
        which oauthlib maps to the error response: None for an unknown/mismatched code
        (invalid_grant), expired (expired_token), denied (access_denied), pending
        (authorization_pending) or slow_down if polled again before `interval` seconds have
        passed. Once the verification page ("device" view) has approved the code, request.user
        and request.scopes are set to what was approved. The approved code is deleted here,
        before the token is issued, so that it can only be redeemed once.
        """
        try:
            device_code_obj = DeviceCode.objects.select_related('client', 'user', 'otp_device').get(
                device_code=code)
        except DeviceCode.DoesNotExist:
            return None

        if device_code_obj.client.client_id != client_id:
            return None

        if device_code_obj.is_expired:
            device_code_obj.delete()
            return DeviceCodeGrant.DEVICE_CODE_EXPIRED

        if device_code_obj.status == DeviceCode.STATUS_DENIED:
            device_code_obj.delete()
            return DeviceCodeGrant.DEVICE_CODE_DENIED

        if device_code_obj.status == DeviceCode.STATUS_PENDING:
            interval = getattr(settings, 'SSO_DEVICE_CODE_INTERVAL', 5)
            now = timezone.now()
            if device_code_obj.last_polled_at and (now - device_code_obj.last_polled_at).total_seconds() < interval:
                return DeviceCodeGrant.DEVICE_CODE_SLOW_DOWN
            device_code_obj.last_polled_at = now
            device_code_obj.save(update_fields=['last_polled_at'])
            return DeviceCodeGrant.DEVICE_CODE_PENDING

        # approved: device codes are single-use, a concurrent request that deleted it first wins
        deleted = DeviceCode.objects.filter(pk=device_code_obj.pk, status=DeviceCode.STATUS_APPROVED).delete()[0]
        if not deleted:
            return None
        if device_code_obj.session_version != device_code_obj.user.session_version:
            return None  # all sessions of the user were ended after the approval
        if not device_code_obj.scopes:
            # oauthlib would fall back to the scope of the token request or the default scopes of the client,
            # which were not approved
            return None
        # used for the acr claim, see OAuth2Backend for the authorization code
        device_code_obj.user.otp_device = device_code_obj.otp_device
        device_code_obj.user.is_verified_by_keycloak = device_code_obj.is_verified_by_keycloak
        # the scopes and user approved on the verification page
        request.user = device_code_obj.user
        request.scopes = device_code_obj.scopes.split()
        return DeviceCodeGrant.DEVICE_CODE_AUTHORIZED

    # Protected resource request
    def validate_bearer_token(self, token, scopes, request):
        """
        Validate the token in the same way as for the api (see sso.oauth2.middleware),
        including expiration, signature and session hash, and check that the token has all required scopes.
        """
        # imported here, because the middleware imports the views, which import this module
        from .middleware import get_auth_data_from_token
        user, client, token_scopes = get_auth_data_from_token(token)
        if not user.is_authenticated or client is None or not client.is_active:
            return False
        if not set(scopes).issubset(token_scopes):
            return False
        request.user = user
        request.client = client
        request.scopes = list(token_scopes)
        return True

    def get_userinfo_claims(self, request):
        return userinfo.get_userinfo_claims(request)

    # Token refresh request
    def validate_refresh_token(self, refresh_token, client, request, *args, **kwargs):
        """
        Ensure the Bearer token is valid and authorized access to scopes.

        OBS! The request.user attribute should be set to the resource owner
        associated with this refresh token.
        """
        try:
            refresh_token = valid_refresh_tokens().select_related("bearer_token__user").get(token=refresh_token)
            if refresh_token.bearer_token.client_id != client.pk:
                logger.warning(f'Refresh token {refresh_token.pk} was not issued to client {client}.')
                return False
            if not refresh_token.bearer_token.user.is_active:
                logger.warning(f'User {refresh_token.bearer_token.user} is not active.')
                return False
            # The access token that was issued together with the refresh token carries the hash of the user's
            # password and the client secret (au_hash). When one of them was changed since then, the refresh
            # token is no longer valid, the same way the access token and the session cookie are not.
            if not self._is_auth_hash_valid(refresh_token.bearer_token, client):
                logger.warning(f'Refresh token {refresh_token.pk} was issued before the password of the user '
                               f'or the client secret was changed.')
                return False
            # mark the token as used in one atomic update, so that concurrent requests can not use it twice
            if RefreshToken.objects.filter(pk=refresh_token.pk, no_tokens_issued=0).update(
                    no_tokens_issued=F('no_tokens_issued') + 1) != 1:
                logger.warning(f'Refresh token was already used.')
                return False

            request.user = authenticate(token=refresh_token)
        except RefreshToken.DoesNotExist:
            return False
        return True

    @staticmethod
    def _is_auth_hash_valid(bearer_token, client):
        try:
            # the token comes from our own database, the signing key may be rotated away by now
            data = loads_jwt(bearer_token.access_token, options={'verify_signature': False})
        except InvalidTokenError as e:
            logger.warning(e)
            return False
        return verify_session_auth_hash(data, bearer_token.user, client)

    # Token refresh request
    def get_original_scopes(self, refresh_token, request, *args, **kwargs):
        # Obtain the token associated with the given refresh_token and
        # return its scopes, these will be passed on to the refreshed
        # access token if the client did not specify a scope during the
        # request.
        try:
            access_token = BearerToken.objects.get(refresh_token__token=refresh_token).access_token
            data = loads_jwt(access_token, options={'verify_signature': False})
            return data['scope'].split()
        except Exception as e:
            # best-effort scope lookup in the refresh-token flow; a bad/expired
            # refresh token is client input, not a server fault
            logger.warning('confirm_scopes Error: %s' % e)
        return []

    def validate_user(self, username, password, client, request, *args, **kwargs):
        if settings.SSO_KEYCLOAK_LOGIN:
            # the passwords in the SSO are outdated, and there would be no second factor
            logger.warning('grant_type=password is not possible with the login at Keycloak')
            return False
        # legacy client's can use grant_type=password
        # http://tools.ietf.org/html/rfc6749#section-4.3
        user = authenticate(username=username, password=password)
        # authenticate also returns deactivated users (the login form needs them for its error message),
        # so the check for is_active has to be done here
        if user and user.is_active:
            request.user = user
            return True
        return False

    def client_authentication_required(self, request, *args, **kwargs):
        if not request.client_id:
            if 'Authorization' in request.headers:
                # client credentials grant type
                set_client_credentials_from_auth_header(request)

        client = self._get_client(request.client_id, request)
        if client.type in CONFIDENTIAL_CLIENTS:
            return True
        else:
            return False

    def revoke_token(self, token, token_type_hint, request, *args, **kwargs):
        # a client can only revoke its own tokens (RFC 7009 section 2.1)
        RefreshToken.objects.filter(token=token, bearer_token__client=request.client).update(is_active=False)

    def finalize_id_token(self, id_token, token, token_handler, request):
        # oauthlib sets aud to request.client_id. Keep the client_id as sent by the client (see
        # _normalize_client_id), clients compare aud with their configured client_id.
        id_token['aud'] = getattr(request, 'sent_client_id', id_token['aud'])
        # Finalize OpenID Connect ID token & Sign or Encrypt.
        return get_idtoken_finalizer()(id_token, token, token_handler, request)

    def validate_silent_authorization(self, request):
        # we have not consent required
        return True

    def validate_silent_login(self, request):
        # We have no option for users to deny silent login
        return True

    def validate_user_match(self, id_token_hint, scopes, claims, request):
        if id_token_hint:
            # https://openid.net/specs/openid-connect-core-1_0.html#AuthRequest
            if request.user and request.user.is_authenticated:
                try:
                    # ID Token can be expired
                    id_token = loads_jwt(id_token_hint, options={'verify_exp': False, 'verify_aud': False})
                    if id_token['sub'] == request.user.uuid.hex:
                        return True
                except (InvalidTokenError, ValueError, KeyError) as e:
                    # loads_jwt raises a ValueError for a kid that is no UUID or belongs to no key,
                    # and a token without sub is a KeyError
                    logger.warning(e)
            return False
        return True

    def get_authorization_code_scopes(self, client_id, code, redirect_uri, request):
        # Validate the code belongs to the client. Add associated scopes
        # and user to request.scopes and request.user.
        try:
            request.scopes = ()
            authorization_code = valid_authorization_codes().get(code=request.code)

            if client_id:
                if authorization_code.client.uuid == UUID(client_id):
                    client = self._get_client(client_id, request)
                    # check if code belongs to client
                    # save the authorization_code for using later
                    client.authorization_code = authorization_code
                    request.scopes = authorization_code.scopes.split()
                    request.user = authorization_code.user
                else:
                    logger.warning("authorization code does not belong to client")
            else:
                # client is authenticating client_id is not required https://tools.ietf.org/html/rfc6749#page-29
                request.scopes = authorization_code.scopes.split()
        except ObjectDoesNotExist:
            logger.warning("authorization code not found")
        return request.scopes

    def get_authorization_code_nonce(self, client_id, code, redirect_uri, request):
        return request.nonce
