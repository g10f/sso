import logging

from sso.auth.backends import SSOBackend

logger = logging.getLogger(__name__)


class OAuth2Backend(SSOBackend):
    def authenticate(self, request, token=None, **kwargs):
        if token:
            user = token.user
            try:
                # TODO: add otp_device to refresh token
                if hasattr(token, 'otp_device'):
                    user.otp_device = token.otp_device
                    user.is_verified_by_keycloak = token.is_verified_by_keycloak
                # from the code to the refresh token, and from there to the next one
                user.keycloak_session_id = getattr(token, 'keycloak_session_id', '')
            except Exception as e:
                logger.error(e)
            return user

        return None
