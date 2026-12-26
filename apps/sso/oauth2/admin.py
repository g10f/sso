import logging

from reversion.admin import VersionAdmin

from django import forms
from django.conf import settings
from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from sso.oauth2.models import CONFIDENTIAL_CLIENTS, CLIENT_RESPONSE_TYPES, CLIENT_TYPES, get_clients_by_response_type

logger = logging.getLogger(__name__)


class ClientAdminForm(forms.ModelForm):
    def clean(self):
        cleaned_data = super().clean()
        client_type = cleaned_data.get("type")
        client_secret = cleaned_data.get("client_secret")
        user = cleaned_data.get("user")
        force_using_pkce = cleaned_data.get("force_using_pkce")
        device_authorization_grant = cleaned_data.get("device_authorization_grant")

        if force_using_pkce and 'code' not in CLIENT_RESPONSE_TYPES[client_type]:
            clients = ', '.join(get_clients_by_response_type('code'))
            self.add_error('force_using_pkce', 'PKCE can only be used for "%s".' % clients)

        if device_authorization_grant and client_type != 'native':
            self.add_error('device_authorization_grant',
                           'The device authorization grant can only be used for "%s".' % dict(CLIENT_TYPES)['native'])

        if client_type and client_secret:
            # Only do something if both fields are valid so far.
            if client_type not in CONFIDENTIAL_CLIENTS and client_secret:
                self.add_error('client_secret', "Client secret must be empty for non-confidential client types")
        keycloak_client_id = cleaned_data.get('keycloak_client_id')
        # only a new value: an application with this name must not prevent changes of the client
        if keycloak_client_id and 'keycloak_client_id' in self.changed_data:
            from sso.keycloak.naming import is_reserved
            if is_reserved(keycloak_client_id):
                self.add_error('keycloak_client_id', 'This client ID is used by Keycloak or for the roles of an application.')

        if client_type == 'service':
            if user is None:
                self.add_error('user', "User is required for service clients")
        else:
            if user is not None:
                self.add_error('user', "User is only used for service clients")


class ClientAdmin(VersionAdmin):
    list_display = ('name', 'uuid', 'application', 'type', 'client_id_format', 'user', 'is_active', 'last_modified')
    list_filter = ('is_active', 'type', 'client_id_format', 'is_trustworthy', 'application')
    fields = ('application', 'type', 'device_authorization_grant', 'name', 'uuid', 'client_secret', 'redirect_uris',
              'post_logout_redirect_uris', 'scopes', 'roles_type', 'user', 'notes', 'is_active', 'last_modified',
              'is_trustworthy', 'force_using_pkce', 'client_id_format', 'keycloak_client_id')
    readonly_fields = ('last_modified', 'client_id_format')
    list_select_related = ('application', 'user')
    form = ClientAdminForm
    search_fields = ('name', 'redirect_uris', 'post_logout_redirect_uris', 'default_redirect_uri', 'uuid', 'keycloak_client_id', 'notes')

    def get_fields(self, request, obj=None):
        fields = super().get_fields(request, obj)
        if not settings.SSO_KEYCLOAK_URL:
            fields = [field for field in fields if field != 'keycloak_client_id']
        return fields


class BearerTokenAdmin(admin.ModelAdmin):
    list_display = ('id', 'client_link', 'user_link', 'created_at')
    list_filter = ('client__application', 'client')
    search_fields = ('user__username', 'user__first_name', 'user__last_name', 'user__uuid', 'user__useremail__email')
    raw_id_fields = ("user",)
    readonly_fields = ('created_at',)
    list_select_related = ('user', 'client')
    date_hierarchy = 'created_at'

    def user_link(self, obj):
        url = reverse('admin:accounts_user_change', args=(obj.user.pk,), current_app=self.admin_site.name)
        return format_html('<a href="{}">{}</a>', url, obj.user)

    user_link.short_description = _('user')
    user_link.admin_order_field = 'user'

    def client_link(self, obj):
        url = reverse('admin:oauth2_client_change', args=(obj.client.pk,), current_app=self.admin_site.name)
        return format_html('<a href="{}">{}</a>', url, obj.client)

    client_link.short_description = _('client')
    client_link.admin_order_field = 'client'


class AuthorizationCodeAdmin(admin.ModelAdmin):
    list_display = ('id', 'client_link', 'user_link', 'code', 'created_at', 'redirect_uri', 'is_valid')
    list_filter = ('client__application', 'client', 'is_valid')
    search_fields = ('user__username', 'user__first_name', 'user__last_name', 'user__uuid', 'user__useremail__email')
    raw_id_fields = ("user",)
    list_select_related = ('user', 'client')
    date_hierarchy = 'created_at'

    def user_link(self, obj):
        url = reverse('admin:accounts_user_change', args=(obj.user.pk,), current_app=self.admin_site.name)
        return format_html('<a href="{}">{}</a>', url, obj.user)

    user_link.short_description = _('user')
    user_link.admin_order_field = 'user'

    def client_link(self, obj):
        url = reverse('admin:oauth2_client_change', args=(obj.client.pk,), current_app=self.admin_site.name)
        return format_html('<a href="{}">{}</a>', url, obj.client)

    client_link.short_description = _('client')
    client_link.admin_order_field = 'client'


class RefreshTokenAdmin(admin.ModelAdmin):
    list_display = ('id', 'bearer_token_link', 'created_at', 'last_modified', 'is_active', 'no_tokens_issued')
    list_filter = ('no_tokens_issued', 'bearer_token__client__application', 'bearer_token__client')
    search_fields = ('bearer_token__user__username', 'bearer_token__user__first_name', 'bearer_token__user__last_name', 'bearer_token__user__uuid',
                     'bearer_token__user__useremail__email', 'bearer_token__client__application__title', 'bearer_token__client__name')
    raw_id_fields = ("bearer_token",)
    readonly_fields = ('created_at',)
    list_select_related = ('bearer_token__user', 'bearer_token__client')
    date_hierarchy = 'created_at'

    def bearer_token_link(self, obj):
        url = reverse('admin:oauth2_bearertoken_change', args=(obj.bearer_token.pk,), current_app=self.admin_site.name)
        return format_html('<a href="{}">{}</a>', url, obj.bearer_token)

    bearer_token_link.short_description = _('bearer token')
    bearer_token_link.admin_order_field = 'bearer_token'


class DeviceCodeAdmin(admin.ModelAdmin):
    list_display = ('id', 'user_code', 'client_link', 'user_link', 'status', 'created_at', 'expires_at')
    list_filter = ('status', 'client__application', 'client')
    search_fields = ('user_code', 'user__username', 'user__first_name', 'user__last_name', 'user__uuid', 'user__useremail__email')
    raw_id_fields = ("user",)
    readonly_fields = ('device_code', 'created_at', 'last_polled_at')
    list_select_related = ('user', 'client')
    date_hierarchy = 'created_at'

    def user_link(self, obj):
        if not obj.user:
            return ''
        url = reverse('admin:accounts_user_change', args=(obj.user.pk,), current_app=self.admin_site.name)
        return format_html('<a href="{}">{}</a>', url, obj.user)

    user_link.short_description = _('user')
    user_link.admin_order_field = 'user'

    def client_link(self, obj):
        url = reverse('admin:oauth2_client_change', args=(obj.client.pk,), current_app=self.admin_site.name)
        return format_html('<a href="{}">{}</a>', url, obj.client)

    client_link.short_description = _('client')
    client_link.admin_order_field = 'client'
