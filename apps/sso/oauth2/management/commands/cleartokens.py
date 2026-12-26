from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone
from sso.keycloak.models import EndedSession
from ...models import AuthorizationCode, BearerToken, DeviceCode


class Command(BaseCommand):
    help = "Can be run as a cronjob or directly to clean out expired tokens."

    def handle(self, **options):
        refresh_token_life_time = timezone.now() - timedelta(seconds=settings.SSO_REFRESH_TOKEN_AGE)
        authorization_code_life_time = timezone.now() - timedelta(seconds=settings.SSO_AUTHORIZATION_CODE_AGE)
        # AuthorizationCode are short living, only to create a bearer token
        AuthorizationCode.objects.filter(created_at__lt=authorization_code_life_time).delete()
        # BearerToken are valid for one hour, but are stored for refresh tokens.
        # Refresh Tokens are valid for REFRESH_TOKEN_LIFE_TIME days and are deleted
        # automatically when they BearerToken are deleted.
        BearerToken.objects.filter(created_at__lt=refresh_token_life_time).delete()
        # DeviceCode are short living and deleted when a token is issued, but remain if the device stopped polling
        DeviceCode.objects.filter(expires_at__lt=timezone.now()).delete()
        # The cookies of these sessions have expired, and the refresh tokens if they are affected. One day more, because a token
        # can be created shortly after the end of its session.
        cookie_life_time = timezone.now() - timedelta(seconds=settings.SESSION_COOKIE_AGE)
        EndedSession.objects.filter(revokes_tokens=False, created_at__lt=cookie_life_time).delete()
        EndedSession.objects.filter(created_at__lt=min(cookie_life_time, refresh_token_life_time - timedelta(days=1))).delete()
