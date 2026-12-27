import os

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse
from sso.keycloak.client import ADMIN_SCOPE, API_SCOPES, KeycloakAdmin, KeycloakError, _send, realm_url
from sso.keycloak.sync import (
    CENTER_ATTRIBUTE, COUNTRY_ATTRIBUTE, CREDENTIALS_ATTRIBUTE, MEMBERSHIP_SCOPE, REGION_ATTRIBUTE, SCIM_SCOPE, SECOND_FACTOR_ROLE, USER_MARKER)
from sso.utils.url import get_base_url

# With fine-grained permissions only a realm administrator can give other accounts a role for the APIs of Keycloak, and service
# clients need one to read users, see sync_user_reader.
SERVICE_ACCOUNT_ROLES = ['realm-admin']
FLOW = 'browser with second factor'
# Name of the attribute is_center in the SCIM API
SCIM_IS_CENTER = 'urn:sso:params:scim:schemas:extension:sso:1.0:User:isCenter'


class Command(BaseCommand):
    help = 'Creates a new realm for tests: login flow with a second factor, user profile, the client of ' \
           'the SSO, the scopes for its API and the scope for the center of the user. Needs KEYCLOAK_ADMIN and KEYCLOAK_ADMIN_PASSWORD in the environment. Never changes an existing realm.'

    def handle(self, *args, **options):
        if not settings.SSO_KEYCLOAK_URL or not settings.SSO_KEYCLOAK_CLIENT_SECRET:
            raise CommandError('SSO_KEYCLOAK_URL and SSO_KEYCLOAK_CLIENT_SECRET must be set.')
        try:
            credentials = {'username': os.environ['KEYCLOAK_ADMIN'], 'password': os.environ['KEYCLOAK_ADMIN_PASSWORD']}
        except KeyError as e:
            raise CommandError(f'The environment variable {e} is missing.')

        def get_token():
            url = f'{settings.SSO_KEYCLOAK_URL}/realms/master/protocol/openid-connect/token'
            return _send('POST', url, data={'grant_type': 'password', 'client_id': 'admin-cli', **credentials}).json()

        self.admin = KeycloakAdmin(get_token)
        try:
            self.create_realm()
            self.create_user_profile()
            self.create_browser_flow()
            self.create_reset_flow()
            self.create_sso_client()
            self.create_api_scopes()
            self.create_membership_scope()
            self.create_scim_scope()
        except KeycloakError as e:
            raise CommandError(str(e))
        self.stdout.write(self.style.SUCCESS(f'Realm {settings.SSO_KEYCLOAK_REALM} created.'))

    def create_realm(self):
        self.admin.request('POST', '', json={
            'realm': settings.SSO_KEYCLOAK_REALM, 'enabled': True, 'loginWithEmailAllowed': True,
            'registrationAllowed': False, 'resetPasswordAllowed': True, 'editUsernameAllowed': True,
            'bruteForceProtected': True, 'permanentLockout': False,
            # A session lasts as long as at the SSO. Without "remember me" its cookie is gone when the browser is closed.
            'rememberMe': True, 'ssoSessionIdleTimeout': settings.SESSION_COOKIE_AGE,
            'ssoSessionMaxLifespan': settings.SESSION_COOKIE_AGE,
            # all values: Keycloak uses 0 instead of its defaults for the missing ones of an incomplete policy
            'otpPolicyType': 'totp', 'otpPolicyAlgorithm': 'HmacSHA1', 'otpPolicyDigits': 6, 'otpPolicyPeriod': 30,
            'otpPolicyInitialCounter': 0, 'otpPolicyLookAheadWindow': settings.SSO_TOTP_TOLERANCE,
            'webAuthnPolicyPasswordlessPasskeysEnabled': True,
            # service clients read users with the SCIM API, some of them only those of single centers
            'scimApiEnabled': True, 'adminPermissionsEnabled': True,
            'eventsEnabled': True, 'internationalizationEnabled': True, 'supportedLocales': ['de', 'en']})
        self.admin.realm('POST', '/roles', json={'name': SECOND_FACTOR_ROLE})

    def create_user_profile(self):
        # The SSO is the source of these values: it can change them (the username because of editUsernameAllowed), users can
        # only see them. No rules and nothing required: they would also apply to the sync, and an incomplete profile must not
        # stop the login.
        names = ['username', 'email', 'firstName', 'lastName', 'gender', 'birthdate', 'phoneNumber', 'street', 'postal_code',
                 'locality', 'region', 'country', 'website', 'zoneinfo', 'picture', 'is_subscriber',
                 *settings.SSO_KEYCLOAK_USER_ATTRIBUTES]
        internal_names = ['formatted', 'is_center', USER_MARKER, CREDENTIALS_ATTRIBUTE]
        annotations = {'is_center': {'kc.scim.schema.attribute': SCIM_IS_CENTER}}
        self.admin.realm('PUT', '/users/profile', json={
            'attributes': [{'name': name, 'displayName': name, 'permissions': {'view': view, 'edit': ['admin']},
                            'annotations': annotations.get(name, {})}
                           for view, group in ((['admin', 'user'], names), (['admin'], internal_names)) for name in group],
            # An attribute that is missing here is not lost, but only administrators can see it.
            'unmanagedAttributePolicy': 'ADMIN_EDIT'})

    def create_browser_flow(self):
        """
        Everybody who has a second factor is asked for it. Who has the role SECOND_FACTOR_ROLE and none yet has to set one
        up. A passkey replaces the password and the second factor. Who has one but logs in with the password is asked for it,
        otherwise the password alone would be enough.
        """
        path = '/authentication/flows'
        self.admin.realm('POST', path, json={'alias': FLOW, 'providerId': 'basic-flow', 'topLevel': True,
                                             'builtIn': False})
        self.add_execution(FLOW, 'auth-cookie', 'ALTERNATIVE')
        self.add_flow(FLOW, 'login forms', 'ALTERNATIVE')
        self.add_execution('login forms', 'auth-username-password-form', 'REQUIRED')

        flow = 'second factor'
        self.add_flow('login forms', flow, 'CONDITIONAL')
        self.add_execution(flow, 'conditional-user-configured', 'REQUIRED')
        self.add_condition(flow, 'webauthn-passwordless', included=False)
        self.add_execution(flow, 'auth-otp-form', 'ALTERNATIVE', amr='otp')
        self.add_execution(flow, 'webauthn-authenticator', 'ALTERNATIVE', amr='hwk')
        self.add_execution(flow, 'webauthn-authenticator-passwordless', 'ALTERNATIVE')  # reported below

        flow = 'second factor is mandatory'
        self.add_flow('login forms', flow, 'CONDITIONAL')
        self.add_execution(flow, 'conditional-user-role', 'REQUIRED', condUserRole=SECOND_FACTOR_ROLE, negate='false')
        self.add_condition(flow, 'webauthn-passwordless##otp##webauthn', included=False)
        self.add_execution(flow, 'auth-otp-form', 'REQUIRED')
        # Keycloak doesn't report by itself that a device was set up or a passkey was used, this step does it
        self.add_execution(flow, 'allow-access-authenticator', 'REQUIRED', amr='mfa')

        flow = 'report the passkey'
        self.add_flow('login forms', flow, 'CONDITIONAL')
        self.add_condition(flow, 'webauthn-passwordless', included=True)
        self.add_execution(flow, 'allow-access-authenticator', 'REQUIRED', amr='mfa')

        self.admin.realm('PUT', '', json={'browserFlow': FLOW})

    def create_reset_flow(self):
        """
        Forgotten password: the mail leads to a new password, then the user has to log in as usual. Keycloak's own flow logs
        the user in without the second factor.
        """
        flow = 'reset password and log in again'
        self.admin.realm('POST', '/authentication/flows', json={'alias': flow, 'providerId': 'basic-flow', 'topLevel': True,
                                                                'builtIn': False})
        self.add_execution(flow, 'reset-credentials-choose-user', 'REQUIRED')
        self.add_execution(flow, 'reset-credential-email', 'REQUIRED', **{'force-login': 'true'})
        self.add_execution(flow, 'reset-password', 'REQUIRED')
        self.admin.realm('PUT', '', json={'resetCredentialsFlow': flow})

    def add_condition(self, flow, credentials, included):
        self.add_execution(flow, 'conditional-credential', 'REQUIRED', credentials=credentials, included=str(included).lower())

    def add_flow(self, parent, alias, requirement):
        self.admin.realm('POST', f'/authentication/flows/{parent}/executions/flow',
                         json={'alias': alias, 'type': 'basic-flow', 'provider': 'registration-page-form'})
        return self.set_requirement(parent, 'displayName', alias, requirement)

    def add_execution(self, parent, provider, requirement, amr=None, **config):
        """amr: value for the claim amr of the tokens when this step was successful"""
        self.admin.realm('POST', f'/authentication/flows/{parent}/executions/execution', json={'provider': provider})
        execution = self.set_requirement(parent, 'providerId', provider, requirement)
        if amr:
            config.update({'default.reference.value': amr, 'default.reference.maxAge': str(settings.SESSION_COOKIE_AGE)})
        if config:
            self.admin.realm('POST', f'/authentication/executions/{execution}/config', json={
                'alias': f'{parent} {provider}', 'config': config})

    def set_requirement(self, parent, key, value, requirement):
        path = f'/authentication/flows/{parent}/executions'
        execution = next(e for e in self.admin.get(path) if e['level'] == 0 and e.get(key) == value)
        self.admin.realm('PUT', path, json={**execution, 'requirement': requirement})
        return execution['id']

    def create_sso_client(self):
        base_url = get_base_url()
        self.admin.realm('POST', '/clients', json={
            'clientId': settings.SSO_KEYCLOAK_CLIENT_ID, 'name': 'SSO', 'baseUrl': base_url, 'secret': settings.SSO_KEYCLOAK_CLIENT_SECRET,
            'publicClient': False, 'standardFlowEnabled': True, 'directAccessGrantsEnabled': False,
            'serviceAccountsEnabled': True, 'fullScopeAllowed': False, 'redirectUris': [base_url + reverse('keycloak:callback')],
            'frontchannelLogout': False,
            'attributes': {'pkce.code.challenge.method': 'S256',
                           'backchannel.logout.url': base_url + reverse('keycloak:backchannel-logout'),
                           'backchannel.logout.session.required': 'true'},
            'protocolMappers': [{
                'name': 'amr', 'protocol': 'openid-connect', 'protocolMapper': 'oidc-amr-mapper',
                'config': {'id.token.claim': 'true', 'access.token.claim': 'false'}}]})
        client = self.admin.get('/clients', clientId=settings.SSO_KEYCLOAK_CLIENT_ID)[0]
        account = self.admin.get(f"/clients/{client['id']}/service-account-user")
        management = self.admin.get('/clients', clientId='realm-management')[0]
        roles = [r for r in self.admin.get(f"/clients/{management['id']}/roles") if r['name'] in SERVICE_ACCOUNT_ROLES]
        self.admin.realm('POST', f"/users/{account['id']}/role-mappings/clients/{management['id']}", json=roles)
        # without full scope the roles only get into the token if they are in the scope of the client
        self.admin.realm('POST', f"/clients/{client['id']}/scope-mappings/clients/{management['id']}", json=roles)
        admin_scope = next(scope for scope in self.admin.get('/client-scopes') if scope['name'] == ADMIN_SCOPE)
        self.admin.realm('PUT', f"/clients/{client['id']}/optional-client-scopes/{admin_scope['id']}")

    def create_api_scopes(self):
        """A client that asks for one of these scopes gets a token for the API of the SSO."""
        for name in sorted(API_SCOPES):
            self.admin.realm('POST', '/client-scopes', json={
                'name': name, 'protocol': 'openid-connect',
                'attributes': {'include.in.token.scope': 'true', 'display.on.consent.screen': 'false'},
                'protocolMappers': [{
                    'name': 'audience of the SSO API', 'protocol': 'openid-connect', 'protocolMapper': 'oidc-audience-mapper',
                    'config': {'included.client.audience': settings.SSO_KEYCLOAK_CLIENT_ID, 'access.token.claim': 'true',
                               'id.token.claim': 'false'}}]})

    def create_membership_scope(self):
        """Every client gets it. The center and what is above it come from the groups, the mapper also reads their attributes."""
        claims = [('center', CENTER_ATTRIBUTE, 'String'), ('region', REGION_ATTRIBUTE, 'String'),
                  ('country', COUNTRY_ATTRIBUTE, 'String'), ('is_subscriber', 'is_subscriber', 'boolean')]
        self.admin.realm('POST', '/client-scopes', json={
            'name': MEMBERSHIP_SCOPE, 'protocol': 'openid-connect',
            'attributes': {'include.in.token.scope': 'false', 'display.on.consent.screen': 'false'},
            'protocolMappers': [{
                'name': claim, 'protocol': 'openid-connect', 'protocolMapper': 'oidc-usermodel-attribute-mapper',
                'config': {'user.attribute': attribute, 'claim.name': claim, 'jsonType.label': json_type, 'id.token.claim': 'true',
                           'access.token.claim': 'true', 'userinfo.token.claim': 'true'}} for claim, attribute, json_type in claims]})

    def create_scim_scope(self):
        """Service clients that may read users get it: the SCIM API only accepts tokens with its address in the audience."""
        self.admin.realm('POST', '/client-scopes', json={
            'name': SCIM_SCOPE, 'protocol': 'openid-connect',
            'attributes': {'include.in.token.scope': 'false', 'display.on.consent.screen': 'false'},
            'protocolMappers': [{
                'name': 'audience of the SCIM API', 'protocol': 'openid-connect', 'protocolMapper': 'oidc-audience-mapper',
                'config': {'included.custom.audience': f'{realm_url()}/scim/v2', 'access.token.claim': 'true', 'id.token.claim': 'false'}}]})
