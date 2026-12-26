from django.apps import AppConfig


class KeycloakConfig(AppConfig):
    name = 'sso.keycloak'
    label = 'sso_keycloak'
    verbose_name = 'Keycloak'

    def ready(self):
        from django.conf import settings
        if settings.SSO_KEYCLOAK_SYNC:
            from sso.keycloak import on_save
            on_save.connect()
