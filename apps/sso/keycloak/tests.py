"""
The tests of KeycloakTests need a running Keycloak and are skipped without it:

docker run -d --name keycloak-test -p 127.0.0.1:18080:8080 -e KC_BOOTSTRAP_ADMIN_USERNAME=admin \
  -e KC_BOOTSTRAP_ADMIN_PASSWORD=admin quay.io/keycloak/keycloak:26.8.4 start-dev
SSO_KEYCLOAK_TEST_URL=http://127.0.0.1:18080 KEYCLOAK_ADMIN=admin KEYCLOAK_ADMIN_PASSWORD=admin \
  ./manage.py test sso.keycloak

Every run creates its own realm and deletes it afterwards. The test with a mail also needs a Mailpit that Keycloak can
reach, e.g. in the same docker network with the name mail: SSO_KEYCLOAK_TEST_SMTP=mail:1025
SSO_KEYCLOAK_TEST_MAIL=http://127.0.0.1:18025
"""
import json
import os
import re
import tempfile
import threading
import time
from base64 import b32encode
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
from unittest import skipUnless
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit
from uuid import uuid4

import jwt
import pyotp
import requests
from cryptography.hazmat.primitives.asymmetric import rsa
from PIL import Image
from pyquery import PyQuery

from django.apps import apps
from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import Argon2PasswordHasher, make_password
from django.contrib.auth.models import AnonymousUser, Permission
from django.core import mail
from django.core.management import CommandError, call_command
from django.forms import modelform_factory
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.contrib.auth.tokens import default_token_generator
from django.utils.crypto import get_random_string, salted_hmac
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from l10n.models import Country
from sso.accounts.email import send_account_created_email
from sso.accounts.forms.application import ClientForm
from sso.accounts.models import Application, ApplicationRole, Role, RoleProfile
from sso.accounts.models.user_data import Membership, UserAddress, UserAttribute, UserPhoneNumber
from sso.auth import KEYCLOAK_EXPIRES_KEY, KEYCLOAK_SID_KEY, SESSION_AUTH_DATE, get_session_auth_hash
from sso.admin import sso_admin_site
from sso.auth.middleware import OTPMiddleware
from sso.auth.models import Profile, TOTPDevice
from sso.auth.utils import random_hex
from sso.keycloak import credentials, naming, on_save, sync
from sso.keycloak.account import security_page
from sso.keycloak.client import LOGOUT_EVENT, KeycloakAdmin, KeycloakError, _JWKClient, _send, endpoint, realm_url
from sso.keycloak.management.commands.keycloak_setup import Command as SetupCommand
from sso.keycloak.models import EndedSession
from sso.keycloak.sync import Lookup, sync_application, sync_client, sync_groups, sync_role_profiles, sync_user, sync_user_reader
from sso.oauth2.keys import clear_cache
from sso.oauth2.models import Client, RefreshToken
from sso.oauth2.oidc_request_validator import OIDCRequestValidator
from sso.organisations.models import AdminRegion, Association, Organisation, OrganisationCountry
from sso.test.client import SSOClient

TEST_URL = os.getenv('SSO_KEYCLOAK_TEST_URL')
TEST_MAIL = os.getenv('SSO_KEYCLOAK_TEST_MAIL')
# Address of this computer for Keycloak, for the logout messages. In a container it is the gateway of the docker network.
TEST_HOST = os.getenv('SSO_KEYCLOAK_TEST_HOST', '127.0.0.1')
PASSWORD = 'Pässwört-€1'
HASHERS = ['django.contrib.auth.hashers.PBKDF2PasswordHasher', 'django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher',
           'django.contrib.auth.hashers.Argon2PasswordHasher']


class Browser(requests.Session):
    """Like a browser on localhost: cookies with the Secure flag are also sent over http."""
    def request(self, *args, **kwargs):
        response = super().request(*args, **kwargs)
        for cookie in self.cookies:
            cookie.secure = False
        return response


class CredentialTests(SimpleTestCase):
    def test_unusable_password(self):
        self.assertIsNone(credentials.password_to_keycloak(make_password(None)))
        self.assertIsNone(credentials.password_to_keycloak(''))

    def test_unsupported_hash(self):
        with self.assertRaises(ValueError):
            credentials.password_to_keycloak('md5$salt$value')

    def test_totp_round_trip(self):
        device = TOTPDevice(key='00ff' * 10, digits=8, step=30)
        values = credentials.totp_from_keycloak(credentials.totp_to_keycloak(device))
        self.assertEqual(values, {'key': '00ff' * 10, 'digits': 8, 'step': 30})


@override_settings(SSO_KEYCLOAK_LOGIN=True, SSO_KEYCLOAK_URL='https://idp.example.com', SSO_KEYCLOAK_REALM='test')
class LoginRedirectTests(TestCase):
    client_class = SSOClient
    session_age = 1000

    def setUp(self):
        clear_cache()  # the signing key of the previous test was rolled back

    def get_params(self, next_url, **params):
        response = self.client.get(reverse('auth:login'), {'next': next_url, **params})
        self.assertRedirects(response, response.url, fetch_redirect_response=False)
        response = self.client.get(response.url)
        self.assertTrue(response.url.startswith('https://idp.example.com/realms/test/protocol/openid-connect/auth?'))
        return dict(parse_qsl(urlsplit(response.url).query))

    def test_password_form_is_closed(self):
        response = self.client.post(reverse('auth:login'), {'username': 'a', 'password': 'b'})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse('keycloak:login')))

    def test_request_of_the_client_reaches_keycloak(self):
        self.assertNotIn('prompt', self.get_params('/'))
        self.assertEqual(self.get_params('/oauth2/authorize/?prompt=login')['prompt'], 'login')
        self.assertEqual(self.get_params('/oauth2/authorize/?max_age=60')['max_age'], '60')

    def test_reauthentication(self):
        user = get_user_model().objects.create_user('user', PASSWORD)
        self.client.login(username=user.username, password=PASSWORD)
        self.assertEqual(self.get_params('/')['prompt'], 'login')

    def test_pages_for_passwords_are_closed(self):
        user = get_user_model().objects.create_user('user', PASSWORD)
        uid, token = urlsafe_base64_encode(force_bytes(user.pk)), default_token_generator.make_token(user)
        login = reverse('keycloak:login')
        for url, target in ((reverse('accounts:password_reset'), login),
                            (reverse('accounts:password_reset_confirm', args=[uid, token]), login),
                            (reverse('accounts:password_create_confirm', args=[uid, token]), login),
                            (reverse('auth:token', args=[1, 'x']), login),
                            (reverse('accounts:password_change'), security_page()),
                            (reverse('auth:mfa-detail'), security_page()),
                            (reverse('auth:totp_add_device'), security_page())):
            for method in (self.client.get, self.client.post):
                self.assertRedirects(method(url), target, fetch_redirect_response=False)
        self.assertTrue(self.client.get(reverse('home')).wsgi_request.user.is_anonymous)

    def test_password_in_the_admin_is_closed(self):
        admin = get_user_model().objects.create_superuser('admin', PASSWORD)
        user = get_user_model().objects.create_user('user', PASSWORD)
        request = RequestFactory().post('/', {'password1': 'new-pässword', 'password2': 'new-pässword'})
        request.user, request._messages = admin, Mock()
        response = sso_admin_site._registry[get_user_model()].user_change_password(request, str(user.pk))
        self.assertEqual(response.url, reverse('admin:accounts_user_change', args=[user.pk]))
        request._messages.add.assert_called_once()
        user.refresh_from_db()
        self.assertTrue(user.check_password(PASSWORD))

    def reset_second_factor(self, is_center=False, **patched):
        """An admin opens the user form, follows the link and confirms. Returns the user and the messages for the admin."""
        get_user_model().objects.create_superuser('admin', PASSWORD)
        self.client.login(username='admin', password=PASSWORD)
        user = get_user_model().objects.create_user('lost', PASSWORD, is_center=is_center)
        user.create_primary_email('lost@example.com', confirmed=True)
        TOTPDevice.objects.create(user=user, name='lost phone', confirmed=True, key='00')
        Profile.objects.create(user=user, is_otp_enabled=True)
        url = reverse('accounts:reset_second_factor', args=[user.uuid.hex])
        page = self.client.get(reverse('accounts:update_user', args=[user.uuid.hex]))
        self.assertContains(page, url)
        self.assertContains(self.client.get(url), 'method="post"')
        with patch('sso.keycloak.sync.reset_second_factor', **{'return_value': 1, **patched}):
            response = self.client.post(url, follow=True)
        return user, [str(message) for message in response.context['messages']]

    def assertLogged(self, user, message):
        self.assertTrue(LogEntry.objects.filter(object_id=user.pk, change_message__contains=message).exists())

    def test_reset_of_the_second_factor(self):
        user, messages = self.reset_second_factor()
        self.assertEqual(len(messages), 1)
        self.assertIn('was reset', messages[0])
        self.assertFalse(TOTPDevice.objects.exists())
        self.assertFalse(Profile.objects.filter(user=user).exists())
        user.refresh_from_db()
        self.assertEqual(user.session_version, 1)  # sessions with the lost device have ended
        self.assertEqual([m.to for m in mail.outbox], [['lost@example.com']])
        self.assertIn(security_page(), mail.outbox[0].body)
        self.assertLogged(user, '"2fa reset"')

    @override_settings(SSO_KEYCLOAK_LOGIN=False)
    def test_reset_without_keycloak(self):
        with patch('sso.keycloak.account.KeycloakAdmin') as admin:
            user, messages = self.reset_second_factor(side_effect=AssertionError)
        admin.assert_not_called()
        self.assertIn('was reset', messages[0])
        self.assertFalse(TOTPDevice.objects.exists())
        user.refresh_from_db()
        self.assertEqual(user.session_version, 0)
        self.assertIn(f"http://testserver{reverse('auth:mfa-detail')}", mail.outbox[0].body)
        self.assertLogged(user, '"2fa reset"')
        # without a device there is no button any more
        self.assertNotContains(self.client.get(reverse('accounts:update_user', args=[user.uuid.hex])), '/2fa/reset/')

    def test_reset_for_a_center_account(self):
        self.assertIn('was reset', self.reset_second_factor(is_center=True)[1][0])

    def test_reset_without_mail(self):
        """The devices are deleted in Keycloak, so an error of the mail server must not undo the rest."""
        with patch('sso.accounts.models.user.send_mail', side_effect=OSError), self.assertLogs('sso.accounts.email', 'ERROR'):
            user, messages = self.reset_second_factor()
        self.assertEqual(len(messages), 2)
        self.assertFalse(TOTPDevice.objects.exists())
        self.assertLogged(user, '"2fa reset"')

    def test_reset_that_fails(self):
        with self.assertLogs('sso.keycloak.account', 'ERROR'):
            user, messages = self.reset_second_factor(side_effect=KeycloakError('x'))
        self.assertIn('try again', messages[0])
        self.assertTrue(TOTPDevice.objects.exists())
        self.assertFalse(any(m.to == ['lost@example.com'] for m in mail.outbox))
        self.assertLogged(user, '"2fa reset failed"')

    def test_nothing_to_reset(self):
        user, _ = self.reset_second_factor()
        mail.outbox.clear()
        with patch('sso.keycloak.sync.reset_second_factor', return_value=0):
            self.client.post(reverse('accounts:reset_second_factor', args=[user.uuid.hex]))
        self.assertEqual(mail.outbox, [])

    def test_reset_only_up_to_the_own_level(self):
        association = Association.objects.create(name='a')
        country = OrganisationCountry.objects.create(association=association, country=Country.objects.create(
            name='A', printable_name='A', iso2_code='XA', iso3_code='XA', continent='EU'))
        region = AdminRegion.objects.create(name='North', organisation_country=country, slug='north')
        center = Organisation.objects.create(name='c', association=association, organisation_country=country, admin_region=region)
        reset, everybody = (Permission.objects.get(codename=name) for name in ('reset_user_2fa', 'access_all_users'))

        def create(name, relation=None, scope=None, permissions=()):
            user = get_user_model().objects.create_user(name, PASSWORD)
            Membership.objects.create(user=user, organisation=center, primary=True)
            if relation:
                getattr(user, relation).add(scope)
            user.user_permissions.add(*permissions)
            return get_user_model().objects.get(pk=user.pk)  # without cached permissions

        users = [create('user'), create('region', 'admin_regions', region, [reset]),
                 create('country', 'admin_organisation_countries', country, [reset]),
                 create('association', 'admin_associations', association, [reset]), create('global', permissions=[reset, everybody])]
        for level, admin in enumerate(users):
            self.assertEqual(admin.admin_level, level)
            allowed = [user.username for user in users if admin.can_reset_2fa(user)]
            # the first one has no permission at all
            self.assertEqual(allowed, [user.username for user in users[:level + 1]] if level else [])

        # another admin of the same level, and the page itself
        self.assertTrue(users[1].can_reset_2fa(create('region2', 'admin_regions', region)))
        self.client.login(username='region', password=PASSWORD)
        for user, status in ((users[0], 200), (users[2], 403)):
            url = reverse('accounts:reset_second_factor', args=[user.uuid.hex])
            self.assertEqual(self.client.get(url).status_code, status)
        self.assertEqual(self.client.post(url).status_code, 403)

    def test_second_factor_belongs_to_the_user_of_the_session(self):
        self.finish_login(amr=['otp'])
        request = self.client.get(reverse('home')).wsgi_request
        request.user = get_user_model().objects.create_user('other', PASSWORD)  # as with an access token
        OTPMiddleware(Mock()).process_request(request)
        self.assertFalse(request.user.is_verified)

    def test_password_grant_is_closed(self):
        get_user_model().objects.create_user('user', PASSWORD)
        validator, request = OIDCRequestValidator(), Mock()
        self.assertFalse(validator.validate_user('user', PASSWORD, None, request))
        with self.settings(SSO_KEYCLOAK_LOGIN=False):
            self.assertTrue(validator.validate_user('user', PASSWORD, None, request))

    def finish_login(self, **claims):
        url = self.client.get(reverse('keycloak:login'), {'next': '/'}).url
        params = dict(parse_qsl(urlsplit(url).query))
        user = get_user_model().objects.create_user('user', PASSWORD)
        claims = {'sub': str(user.uuid), 'nonce': params['nonce'], 'auth_time': int(time.time()), **claims}
        with patch('sso.keycloak.views.token_request', return_value={'id_token': '', 'refresh_expires_in': self.session_age}), \
                patch('sso.keycloak.views.decode_id_token', return_value=claims), \
                patch('sso.keycloak.views.KeycloakAdmin') as admin:
            admin.return_value.get.return_value = [{'type': 'password', 'createdDate': 1}]
            response = self.client.get(reverse('keycloak:callback'), {'state': params['state'], 'code': 'x'})
        return response, self.client.get(reverse('home')).wsgi_request.user

    def test_callback(self):
        response, user = self.finish_login()
        self.assertEqual((response.status_code, user.username, user.is_verified), (302, 'user', False))

    def test_session_ends_with_the_one_at_keycloak(self):
        self.assertFalse(self.finish_login(sid='a')[1].is_anonymous)
        self.assertAlmostEqual(self.client.session[KEYCLOAK_EXPIRES_KEY], time.time() + self.session_age, delta=5)
        with patch('sso.auth.time.time', return_value=time.time() + self.session_age + 5):
            self.assertTrue(self.client.get(reverse('home')).wsgi_request.user.is_anonymous)

    def test_login_after_a_logout_that_keycloak_has_not_carried_out(self):
        EndedSession.objects.create(session_id='a')
        EndedSession.objects.create(session_id='b', revokes_tokens=True)
        self.assertFalse(self.finish_login(sid='a')[1].is_anonymous)
        self.assertEqual(EndedSession.objects.get().session_id, 'b')

    def test_end_sessions(self):
        """An administrator logs the user out everywhere."""
        user = self.finish_login(sid='a')[1]
        user_browser, self.client = self.client, SSOClient()
        get_user_model().objects.create_superuser('admin', PASSWORD)
        self.client.login(username='admin', password=PASSWORD)
        url = reverse('accounts:end_sessions', args=[user.uuid.hex])
        self.assertContains(self.client.get(reverse('accounts:update_user', args=[user.uuid.hex])), url)
        self.assertContains(self.client.get(url), 'method="post"')
        self.assertFalse(user_browser.get(reverse('home')).wsgi_request.user.is_anonymous)
        with patch('sso.keycloak.sync.end_sessions') as end_sessions:
            self.client.post(url)
        end_sessions.assert_called_once()
        self.assertTrue(user_browser.get(reverse('home')).wsgi_request.user.is_anonymous)
        self.assertFalse(self.client.get(reverse('home')).wsgi_request.user.is_anonymous)
        self.assertLogged(user, '"sessions ended"')

        # if Keycloak is not reachable, at least the sessions of the SSO end
        with patch('sso.keycloak.sync.end_sessions', side_effect=KeycloakError('x')), self.assertLogs('sso.keycloak.account', 'ERROR'):
            response = self.client.post(url, follow=True)
        self.assertIn('try again', str(list(response.context['messages'])[0]))
        user.refresh_from_db()
        self.assertEqual(user.session_version, 2)

        self.client.login(username='user', password=PASSWORD)
        self.assertEqual(self.client.post(url).status_code, 403)
        with self.settings(SSO_KEYCLOAK_LOGIN=False):
            self.assertEqual(self.client.post(url).status_code, 404)

    def test_hash_without_a_new_version(self):
        """An update of the SSO must not log out everybody."""
        user = get_user_model()(password='x')
        self.assertEqual(get_session_auth_hash(user), salted_hmac('au_hash', 'x', algorithm='sha256').hexdigest()[:10])

    def test_callback_with_second_factor(self):
        self.assertTrue(self.finish_login(amr=['otp'])[1].is_verified)

    def test_callback_with_wrong_nonce(self):
        response, user = self.finish_login(nonce='x')
        self.assertEqual((response.status_code, user.is_anonymous), (400, True))

    def test_callback_without_login(self):
        response = self.client.get(reverse('keycloak:callback'), {'state': 'x', 'code': 'y'})
        self.assertEqual(response.status_code, 400)
        response = self.client.get(reverse('keycloak:callback'))
        self.assertEqual(response.status_code, 400)

    @override_settings(SSO_KEYCLOAK_LOGIN=False)
    def test_disabled(self):
        for name in ('login', 'callback'):
            self.assertEqual(self.client.get(reverse(f'keycloak:{name}')).status_code, 404)
        self.assertEqual(self.client.post(reverse('keycloak:backchannel-logout')).status_code, 404)
        self.assertEqual(self.client.get(reverse('auth:login')).status_code, 200)


@override_settings(PASSWORD_HASHERS=HASHERS)
class ImportCredentialsTests(TestCase):
    """The way back. The export has the format of Keycloak 26.8."""

    def import_file(self, user, created_date, credentials=(), **options):
        hasher = Argon2PasswordHasher()
        algorithm, variety, version, costs, salt, value = hasher.encode(PASSWORD, 'c2FsdHNhbHQ').split('$')
        costs = dict(item.split('=') for item in costs.split(','))
        password = {
            'type': 'password', 'createdDate': created_date, 'secretData': json.dumps({'value': value, 'salt': salt}),
            'credentialData': json.dumps({'algorithm': 'argon2', 'hashIterations': int(costs['t']), 'additionalParameters': {
                'type': ['id'], 'version': ['1.3'], 'memory': [costs['m']], 'parallelism': [costs['p']]}})}
        otp = {'type': 'otp', 'createdDate': created_date, 'secretData': json.dumps({'value': 'A' * 20}),
               'credentialData': json.dumps({'subType': 'totp', 'algorithm': 'HmacSHA1', 'digits': 6, 'period': 30})}
        with tempfile.NamedTemporaryFile('w', suffix='.json') as f:
            json.dump({'users': [{'id': str(user.uuid), 'credentials': credentials or [password, otp]}]}, f)
            f.flush()
            call_command('keycloak_import_credentials', f.name, since='2030-01-01T00:00:00Z', stdout=StringIO(), **options)
        user.refresh_from_db()

    def test_import(self):
        user = get_user_model().objects.create_user('user', 'old')
        before, cutover = user.password, 1893456000000
        self.import_file(user, cutover - 1, apply=True)
        self.assertEqual(user.password, before)
        self.import_file(user, cutover)
        self.assertEqual(user.password, before)
        self.assertFalse(TOTPDevice.objects.exists())

        for _ in range(2):  # can be repeated
            self.import_file(user, cutover, apply=True)
        self.assertTrue(user.password.startswith('argon2$'))
        self.assertTrue(user.check_password(PASSWORD))
        self.assertTrue(user.password.startswith('pbkdf2_sha256$'))
        self.assertEqual(TOTPDevice.objects.get().bin_key, b'A' * 20)
        self.assertTrue(user.sso_auth_profile.is_otp_enabled)

    def test_device_that_was_removed_in_keycloak(self):
        user = get_user_model().objects.create_user('user', 'old')
        TOTPDevice.objects.create(user=user, name='lost', confirmed=True, key=random_hex(20).decode())
        Profile.objects.create(user=user, is_otp_enabled=True)
        self.import_file(user, 1893456000000, apply=True)
        self.assertEqual([d.bin_key for d in TOTPDevice.objects.all()], [b'A' * 20])

    def test_device_that_was_replaced_by_a_security_key(self):
        """The key can't be taken over. Without the old device there would be no second factor at all."""
        user = get_user_model().objects.create_user('user', 'old')
        TOTPDevice.objects.create(user=user, name='phone', confirmed=True, key=random_hex(20).decode())
        Profile.objects.create(user=user, is_otp_enabled=True)
        with self.assertRaises(CommandError):
            self.import_file(user, 1893456000000, [{'type': 'webauthn', 'createdDate': 1893456000000}], apply=True, stderr=StringIO())
        self.assertEqual(TOTPDevice.objects.count(), 1)
        self.assertTrue(Profile.objects.get(user=user).is_otp_enabled)


class NamingTests(TestCase):
    def create_client(self, name, application=None, **kwargs):
        client = Client.objects.create(name=name, application=application, **kwargs)
        naming.ensure_client_id(client)
        client.refresh_from_db()
        return client

    def test_proposals(self):
        shop = Application.objects.create(title='Der Shöp.example')
        self.assertEqual(naming.role_container_id(shop), 'der-shop-example')
        first = self.create_client('Website', shop)
        self.assertEqual(first.keycloak_client_id, 'der-shop-example-web')
        # more than one of this kind: the name of the client tells them apart
        self.assertEqual(self.create_client('Der Shöp.example Backend', shop).keycloak_client_id, 'der-shop-example-web-backend')
        self.assertEqual(self.create_client('stock.example.com', shop).keycloak_client_id, 'der-shop-example-web-stock')
        self.assertEqual(self.create_client('App', shop, type='native').keycloak_client_id, 'der-shop-example-spa')
        for name in ('Backend', 'Shöp Login Client'):  # the same detail again, and no detail
            client = self.create_client(name, shop)
            self.assertEqual(client.keycloak_client_id, f'der-shop-example-web-{client.uuid.hex[:8]}')
        self.assertEqual(self.create_client('Mail Service Client', type='service').keycloak_client_id, 'mail-service')
        self.assertEqual(self.create_client('Login', type='service').keycloak_client_id, 'login-service')

        # an existing one doesn't follow the names
        first.name = shop.title = 'New'
        shop.save()
        naming.ensure_client_id(first)
        self.assertEqual(first.keycloak_client_id, 'der-shop-example-web')

    def test_kinds(self):
        for kind, client_type, redirect_uris, device in (
                ('web', 'web', 'https://example.com/cb http://localhost/cb', False),
                ('web', 'web', 'http://localhost/cb', False),
                ('web', 'web', 'https://example.com/cb com.example.app:/cb', False),
                ('app', 'web', 'com.example.app:/cb', False),
                ('app', 'native', 'com.example.app:/cb https://example.com/cb', False),
                ('app', 'native', 'com.example.app://cb http://localhost/cb', True),
                ('spa', 'native', 'https://example.com/cb', True),
                ('spa', 'native', 'http://localhost/cb', False),
                ('spa', 'javascript', 'https://example.com/cb', False),
                ('device', 'native', '', True),
                ('service', 'service', 'https://example.com/cb', False)):
            client = Client(type=client_type, redirect_uris=redirect_uris, device_authorization_grant=device)
            self.assertEqual(naming.get_kind(client), kind, (client_type, redirect_uris))

    def test_link_in_the_account_console(self):
        shop = Application(title='Shop', url='https://shop.example.com/')
        for link, application, client_type, redirect_uris in (
                (shop.url, shop, 'web', 'https://shop.example.com/cb'),
                (shop.url, shop, 'javascript', 'https://shop.example.com/cb'),
                (shop.url, shop, 'native', 'https://shop.example.com/cb'),  # a browser app as well
                ('', shop, 'native', 'com.example.shop:/cb'),
                ('', shop, 'service', ''),
                ('', Application(title='No address'), 'web', 'https://shop.example.com/cb'),
                ('', None, 'web', 'https://shop.example.com/cb')):
            client = Client(application=application, type=client_type, redirect_uris=redirect_uris)
            self.assertEqual(sync.client_representation(client)['baseUrl'], link, (application, client_type, redirect_uris))

    def test_ids_that_are_taken(self):
        for title in ('Account', settings.SSO_KEYCLOAK_CLIENT_ID, '小店'):
            application = Application.objects.create(title=title)
            Application.objects.create(title=f'{title}!')
            self.assertTrue(naming.role_container_id(application).endswith(f'-{application.uuid.hex[:8]}'))
        application = Application.objects.create(title='Shop')
        Application.objects.create(title='Shop Web')
        client = self.create_client('x', application)
        self.assertEqual(client.keycloak_client_id, f'shop-web-{client.uuid.hex[:8]}')
        # entered by hand before the application existed
        Client.objects.create(name='y', keycloak_client_id='blog')
        blog = Application.objects.create(title='Blog')
        self.assertEqual(naming.role_container_id(blog), f'blog-{blog.uuid.hex[:8]}')

    def test_admin_form(self):
        from sso.oauth2.admin import ClientAdminForm
        Application.objects.create(title='Shop')
        Client.objects.create(name='y', keycloak_client_id='shop-web')
        form_class = modelform_factory(Client, form=ClientAdminForm, fields=('name', 'type', 'client_secret', 'keycloak_client_id'))
        for value, is_valid in (('', True), ('shop-app', True), ('shop-web', False), ('shop', False), ('account', False),
                                ('Shop App', False), ('shop--app', False)):
            form = form_class({'name': 'x', 'type': 'web', 'client_secret': 'x', 'keycloak_client_id': value})
            self.assertEqual(form.is_valid(), is_valid, (value, form.errors))

        # an application with this name must not prevent other changes of the client
        client = Client.objects.get(keycloak_client_id='shop-web')
        Application.objects.create(title='Shop Web')
        form = form_class({'name': 'new', 'type': 'web', 'client_secret': 'x', 'keycloak_client_id': 'shop-web'}, instance=client)
        self.assertTrue(form.is_valid(), form.errors)

    def test_admin_shows_it_only_with_keycloak(self):
        model_admin = sso_admin_site._registry[Client]
        for url in ('', 'https://idp.example.com'):
            with self.settings(SSO_KEYCLOAK_URL=url):
                self.assertEqual('keycloak_client_id' in model_admin.get_fields(None), bool(url))

    def test_value_that_was_entered_in_the_meantime(self):
        client = Client.objects.create(name='x')
        Client.objects.filter(pk=client.pk).update(keycloak_client_id='mine')
        naming.ensure_client_id(client)
        self.assertEqual(client.keycloak_client_id, 'mine')

    def test_applications_with_the_same_name(self):
        Application.objects.create(title='Shop')
        application = Application.objects.create(title='Shop!')
        self.assertEqual(self.create_client('x', application).keycloak_client_id, f'shop-{application.uuid.hex[:8]}-web')

    def get_form(self, is_global_app_admin, client=None, application=None, **data):
        if data:
            data = {'name': 'x', 'type': 'web', 'client_secret': 'x', 'redirect_uris': 'http://localhost/cb', 'is_active': 'on', **data}
        return ClientForm(data or None, instance=client, application=application, user=Mock(is_global_app_admin=is_global_app_admin), initial={})

    @override_settings(SSO_KEYCLOAK_URL='https://idp.example.com')
    def test_admins_of_one_application_can_only_see_it(self):
        application = Application.objects.create(title='Shop')
        self.assertNotIn('keycloak_client_id', self.get_form(False, application=application).fields)
        client = self.create_client('x', application, redirect_uris='http://localhost/cb')
        form = self.get_form(False, client, keycloak_client_id='other')
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        client.refresh_from_db()
        self.assertEqual(client.keycloak_client_id, 'shop-web')
        self.assertIn('shop-web', str(self.get_form(False, client)['keycloak_client_id']))

    @override_settings(SSO_KEYCLOAK_URL='https://idp.example.com')
    def test_admins_of_all_applications_can_enter_it(self):
        application = Application.objects.create(title='Shop')
        for value, is_valid in (('', True), ('shop-mail', True), ('shop-mail', False), ('shop', False), ('account', False), ('Shop Mail', False)):
            form = self.get_form(True, application=application, keycloak_client_id=value)
            self.assertEqual(form.is_valid(), is_valid, (value, form.errors))
            if is_valid:
                form.save()
            else:
                self.assertEqual(list(form.errors), ['keycloak_client_id'])
        client = Client.objects.get(keycloak_client_id='shop-mail')
        for value in ('shop-mail', 'shop-new'):  # unchanged and changed
            form = self.get_form(True, client, keycloak_client_id=value)
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
            client.refresh_from_db()
            self.assertEqual(client.keycloak_client_id, value)

    def test_forms_without_keycloak(self):
        client = self.create_client('x', Application.objects.create(title='Shop'), redirect_uris='http://localhost/cb')
        with self.settings(SSO_KEYCLOAK_URL=''):
            form = self.get_form(True, client, name='new')
            self.assertNotIn('keycloak_client_id', form.fields)
            form.save()
        client.refresh_from_db()
        self.assertEqual((client.name, client.keycloak_client_id), ('new', 'shop-web'))

    @override_settings(SSO_KEYCLOAK_URL='https://idp.example.com', SSO_KEYCLOAK_LOGIN=False)
    def test_pages(self):
        get_user_model().objects.create_superuser('admin', 'admin')
        browser = SSOClient()
        self.assertTrue(browser.login(username='admin', password='admin'))
        application = Application.objects.create(title='Shop')
        url = reverse('accounts:client_add', args=[application.uuid.hex])
        self.assertContains(browser.get(url), 'name="keycloak_client_id"')
        browser.post(url, {'name': 'x', 'type': 'web', 'client_secret': 'x', 'redirect_uris': 'http://localhost/cb', 'keycloak_client_id': 'shop-mail'})
        client = application.client_set.get()
        self.assertEqual(client.keycloak_client_id, 'shop-mail')
        self.assertContains(browser.get(reverse('accounts:client_update', args=[client.uuid.hex])), 'value="shop-mail"')


@override_settings(SSO_KEYCLOAK_URL='https://idp.example.com', SSO_KEYCLOAK_REALM='test')
class ApiTokenTests(TestCase):
    """Access tokens of Keycloak at the API of the SSO, without Keycloak: signed with an own key"""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.user = get_user_model().objects.create_user('user')
        self.sso_client = Client.objects.create(name='x', type='web', scopes='openid profile picture', keycloak_client_id='shop-web')
        jwks_client = Mock()
        jwks_client.return_value.get_signing_key_from_jwt.return_value.key = self.key.public_key()
        self.enterContext(patch('sso.keycloak.client._jwks_client', jwks_client))

    def get(self, key=None, remove=(), **claims):
        now = int(time.time())
        claims = {'iss': realm_url(), 'aud': ['sso', 'account'], 'typ': 'Bearer', 'azp': 'shop-web', 'sub': str(self.user.uuid),
                  'scope': 'openid picture', 'iat': now, 'exp': now + 60, **claims}
        for name in remove:
            del claims[name]
        token = jwt.encode(claims, key or self.key, algorithm='RS256', headers={'kid': 'x'})
        return self.client.get(reverse('api:v2_picture_me'), headers={'Authorization': f'Bearer {token}'})

    def assertRejected(self, response):
        self.assertIsInstance(response.wsgi_request.user._wrapped, AnonymousUser)
        self.assertEqual(set(response.wsgi_request.scopes), set())
        self.assertIn(response.status_code, (401, 403))

    def test_accepted(self):
        response = self.get(scope='openid picture users')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.wsgi_request.user, self.user)
        self.assertEqual(response.wsgi_request.client, self.sso_client)
        # users is not allowed for the client in the SSO
        self.assertEqual(set(response.wsgi_request.scopes), {'openid', 'picture'})

    def test_rejected_tokens(self):
        other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        for name in ('not synced 1', 'not synced 2'):
            Client.objects.create(name=name, type='web')
        for kwargs in ({'key': other_key}, {'aud': 'shop-web'}, {'remove': ['aud']}, {'typ': 'ID'}, {'typ': 'Refresh'},
                       {'remove': ['typ']}, {'exp': 1}, {'remove': ['exp']}, {'iss': 'https://idp.example.com/realms/other'},
                       {'azp': 'unknown'}, {'azp': ''}, {'azp': None}, {'remove': ['azp']}, {'sub': 'x'}, {'sub': str(uuid4())}, {'remove': ['scope']}):
            with self.subTest(kwargs):
                self.assertRejected(self.get(**kwargs))

    def test_without_keycloak(self):
        with self.settings(SSO_KEYCLOAK_URL=''):
            self.assertRejected(self.get(iss='/realms/test'))

    def test_keys_can_not_be_fetched(self):
        with patch('sso.keycloak.client._jwks_client') as jwks_client:
            jwks_client.return_value.get_signing_key_from_jwt.side_effect = jwt.PyJWKClientConnectionError('no connection')
            self.assertRejected(self.get())

    def test_inactive_client(self):
        Client.objects.update(is_active=False)
        self.assertRejected(self.get())

    def test_inactive_application(self):
        Client.objects.update(application=Application.objects.create(title='Shop', is_active=False))
        self.assertRejected(self.get())

    def test_inactive_user(self):
        get_user_model().objects.update(is_active=False)
        self.assertRejected(self.get())

    def test_only_for_the_api(self):
        token = self.get(scope='openid profile picture').wsgi_request.headers['Authorization']
        response = self.client.get(reverse('oauth2:userinfo'), headers={'Authorization': token})
        self.assertIn(response.status_code, (401, 403))

    def test_service_client(self):
        """The account in Keycloak has another id"""
        Client.objects.update(type='service')
        self.assertRejected(self.get())
        self.sso_client.refresh_from_db()
        self.sso_client.ensure_service_user_exists()
        # the token of a user, and one that another client got for itself
        self.assertRejected(self.get())
        self.assertRejected(self.get(client_id='other'))
        response = self.get(sub=str(uuid4()), client_id='shop-web')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.wsgi_request.user, self.sso_client.user)


@override_settings(SSO_KEYCLOAK_URL='https://idp.example.com', SSO_KEYCLOAK_REALM='test', SSO_KEYCLOAK_LOGIN=True)
class LogoutTokenTests(TestCase):
    """Without Keycloak: signed with an own key"""
    key = ApiTokenTests.key

    def setUp(self):
        self.user = get_user_model().objects.create_user('user')
        jwks_client = Mock()
        jwks_client.return_value.get_signing_key_from_jwt.return_value.key = self.key.public_key()
        self.enterContext(patch('sso.keycloak.client._jwks_client', jwks_client))

    def post(self, key=None, remove=(), **claims):
        now = int(time.time())
        claims = {'iss': realm_url(), 'aud': 'sso', 'sub': str(self.user.uuid), 'sid': 'a', 'iat': now, 'exp': now + 60,
                  'events': {LOGOUT_EVENT: {}}, **claims}
        for name in remove:
            del claims[name]
        token = jwt.encode(claims, key or self.key, algorithm='RS256')
        return self.client.post(reverse('keycloak:backchannel-logout'), {'logout_token': token}).status_code

    def test_accepted(self):
        self.client.handler.enforce_csrf_checks = True
        for _ in range(2):  # Keycloak may repeat it
            self.assertEqual(self.post(), 200)
        ended = EndedSession.objects.get()
        self.assertEqual((ended.session_id, ended.user, ended.revokes_tokens), ('a', self.user, True))
        self.assertEqual(self.post(sid='b', sub=str(uuid4())), 200)  # a user that was deleted in the SSO

    def test_rejected(self):
        now = int(time.time())
        other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        for claims in ({'key': other_key}, {'iss': 'https://evil.example.com'}, {'aud': 'shop-web'}, {'exp': now - 60}, {'nonce': 'x'},
                       {'events': {}}, {'sub': 'x'}, {'remove': ['sid']}, {'remove': ['events']}, {'remove': ['exp']}):
            with self.subTest(claims), self.assertLogs('sso.keycloak.views', 'WARNING'):
                self.assertEqual(self.post(**claims), 400)
        with self.assertLogs('sso.keycloak.views', 'WARNING'):
            self.assertEqual(self.client.post(reverse('keycloak:backchannel-logout')).status_code, 400)
        self.assertEqual(self.client.get(reverse('keycloak:backchannel-logout')).status_code, 405)
        self.assertFalse(EndedSession.objects.exists())

    def test_after_a_logout_at_the_sso(self):
        EndedSession.objects.create(session_id='a')
        self.assertEqual(self.post(), 200)
        ended = EndedSession.objects.get()
        self.assertEqual((ended.user, ended.revokes_tokens), (self.user, False))

    def test_keys_not_available(self):
        with patch('sso.keycloak.client._jwks_client', side_effect=jwt.PyJWKClientConnectionError('x')), \
                self.assertLogs('sso.keycloak.views', 'ERROR'):
            self.assertEqual(self.post(), 503)

    def test_password_date_is_counted_once(self):
        """The sync has read the user before the login with the new password."""
        admin = Mock()
        admin.get.return_value = [{'type': 'password', 'createdDate': 2}]
        get_user_model().objects.filter(pk=self.user.pk).update(keycloak_password_date=1)
        at_login, in_sync = (get_user_model().objects.get(pk=self.user.pk) for _ in range(2))
        self.assertEqual(len(sync.check_password_date(admin, at_login)), 1)
        self.assertEqual(at_login.session_version, 1)
        self.assertEqual(sync.check_password_date(admin, in_sync), [])
        self.assertEqual((in_sync.session_version, in_sync.keycloak_password_date), (1, 2))

    def test_cleartokens(self):
        for sid, age, revokes_tokens in (('old', 15, False), ('new', 13, False), ('old tokens', 92, True), ('new tokens', 90, True)):
            EndedSession.objects.create(session_id=sid, revokes_tokens=revokes_tokens)
            EndedSession.objects.filter(session_id=sid).update(created_at=timezone.now() - timedelta(days=age))
        call_command('cleartokens')
        self.assertEqual({session.session_id for session in EndedSession.objects.all()}, {'new', 'new tokens'})


class KeysTests(SimpleTestCase):
    """Keycloak does not answer"""

    def setUp(self):
        self.client = _JWKClient('https://idp.example.com/certs')

    def test_only_one_request_waits(self):
        for error in (TimeoutError(), ConnectionResetError(), ValueError()):
            with self.subTest(error), patch('jwt.PyJWKClient.fetch_data', side_effect=error) as fetch_data:
                self.client._failed_at = None
                for _ in range(3):
                    with self.assertRaises(jwt.PyJWTError):
                        self.client.get_signing_key('x')
                self.assertEqual(fetch_data.call_count, 1)
                self.client._failed_at -= self.client.RETRY_AFTER + 1
                with self.assertRaises(jwt.PyJWTError):
                    self.client.get_signing_key('x')
                self.assertEqual(fetch_data.call_count, 2)

    def test_last_keys_are_kept(self):
        key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(ApiTokenTests.key.public_key()))
        with patch('jwt.PyJWKClient.fetch_data', return_value={'keys': [{**key, 'kid': 'x', 'use': 'sig'}]}):
            self.client.get_signing_key('x')
        with patch('jwt.PyJWKClient.fetch_data', side_effect=TimeoutError()) as fetch_data:
            self.client.jwk_set_cache.jwk_set_with_timestamp = None  # expired
            self.assertEqual(self.client.get_signing_key('x').key_id, 'x')
            self.assertEqual(fetch_data.call_count, 1)


class OnSaveTests(TestCase):
    """Without Keycloak: what is noticed, and that problems stay in the log"""

    def setUp(self):
        on_save.connect()
        self.user = get_user_model().objects.create_user('user', PASSWORD)
        on_save.forget_changes()

    def get_changed_users(self):
        pks = set(on_save.changes.pks[get_user_model()])
        on_save.forget_changes()
        return pks

    def test_changes_that_are_noticed(self):
        profile = RoleProfile.objects.create(name='p')
        self.user.role_profiles.add(profile)
        application_role = ApplicationRole.objects.create(application=Application.objects.create(title='a'),
                                                          role=Role.objects.create(name='r'))
        self.get_changed_users()
        profile.application_roles.add(application_role)
        self.assertTrue(on_save.changes.role_profiles)
        self.assertEqual(self.get_changed_users(), {self.user.pk})
        self.assertFalse(on_save.changes.role_profiles)
        application_role.roleprofile_set.remove(profile)
        self.assertEqual(self.get_changed_users(), {self.user.pk})
        device = TOTPDevice.objects.create(user=self.user, name='x', key='00')
        self.assertEqual(self.get_changed_users(), {self.user.pk})
        device.delete()
        self.assertEqual(self.get_changed_users(), {self.user.pk})
        UserAttribute.objects.create(user=self.user, name='x', value='y')
        self.assertEqual(self.get_changed_users(), {self.user.pk})
        self.user.save(update_fields=['last_login'])
        self.assertEqual(self.get_changed_users(), set())
        profile.save()
        self.assertTrue(on_save.changes.role_profiles)

    def test_switched_off(self):
        for is_enabled in (False, True):
            with self.settings(SSO_KEYCLOAK_SYNC=is_enabled), patch('sso.keycloak.on_save.connect') as connect:
                apps.get_app_config('sso_keycloak').ready()
            self.assertEqual(connect.called, is_enabled)

    @override_settings(SSO_KEYCLOAK_SYNC=True, SSO_KEYCLOAK_URL='http://127.0.0.1:1')
    def test_not_reachable(self):
        for name in 'abc':
            get_user_model().objects.create_user(name, PASSWORD)
        with self.assertLogs('sso.keycloak.on_save', 'ERROR') as logs:
            on_save.sync_changes()
        self.assertEqual(len(logs.records), 1)

    @override_settings(SSO_KEYCLOAK_SYNC=True)
    def test_broken_object_does_not_stop_the_others(self):
        get_user_model().objects.create_user('b', PASSWORD)
        self.user.save()
        with patch('sso.keycloak.sync.sync_user', side_effect=[KeyError('x'), []]) as sync_user, \
                self.assertLogs('sso.keycloak.on_save', 'ERROR'):
            on_save.sync_changes()
        self.assertEqual(sync_user.call_count, 2)


class SyncCommandReportTests(TestCase):
    """Without Keycloak: an incomplete run is reported with one error, which is one mail to the admins"""

    def run_command(self, results):
        def sync_all(command, admin, options):
            for number, result in enumerate(results):
                command.run(number, Mock(side_effect=[result]))

        out = StringIO()
        with patch('sso.keycloak.management.commands.keycloak_sync.Command.sync_all', sync_all):
            call_command('keycloak_sync', stdout=out, stderr=out)

    def test_problems(self):
        results = [KeycloakError('refused'), KeyError('x'), ['WARNING look'], ['user updated']]
        with self.assertLogs('sso.keycloak', 'ERROR') as logs, self.assertRaises(CommandError):
            self.run_command(results)
        self.assertEqual(len(logs.records), 1)
        message = logs.records[0].getMessage()
        for problem in ('3 problems', '0: refused', '1: KeyError', '2: WARNING look'):
            self.assertIn(problem, message)
        self.assertNotIn('user updated', message)

    def test_long_list_is_shortened(self):
        with self.assertLogs('sso.keycloak', 'ERROR') as logs, self.assertRaises(CommandError):
            self.run_command([KeycloakError('refused')] * 25)
        self.assertIn('... and 5 more', logs.records[0].getMessage())

    def test_no_problem(self):
        with self.assertNoLogs('sso.keycloak', 'ERROR'):
            self.run_command([['user updated'], []])

    @override_settings(SSO_KEYCLOAK_URL='http://127.0.0.1:1')
    def test_not_reachable(self):
        with self.assertLogs('sso.keycloak', 'ERROR') as logs, self.assertRaises(CommandError):
            call_command('keycloak_sync', stdout=StringIO(), stderr=StringIO())
        self.assertEqual(len(logs.records), 1)
        self.assertIn('not reachable', logs.records[0].getMessage())


class LogoutReceiver(ThreadingHTTPServer):
    """Keycloak can't reach the test client, so the messages to the SSO are collected here."""
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.server.messages.append(self.rfile.read(int(self.headers['Content-Length'])).decode())
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    def __init__(self):
        super().__init__((TEST_HOST, 0), self.Handler)
        self.messages = []
        threading.Thread(target=self.serve_forever, daemon=True).start()


@skipUnless(TEST_URL, 'SSO_KEYCLOAK_TEST_URL is not set')
@override_settings(PASSWORD_HASHERS=HASHERS)
class KeycloakTests(TestCase):
    client_class = SSOClient

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.enterClassContext(override_settings(
            SSO_KEYCLOAK_LOGIN=True, SSO_KEYCLOAK_URL=TEST_URL, SSO_KEYCLOAK_REALM=f'test-{uuid4().hex[:8]}',
            SSO_KEYCLOAK_CLIENT_SECRET=get_random_string(30)))
        command = SetupCommand(stdout=open(os.devnull, 'w'))
        cls.addClassCleanup(lambda: command.admin.realm('DELETE', ''))
        call_command(command)
        cls.admin = KeycloakAdmin()
        cls.logouts = LogoutReceiver()
        cls.addClassCleanup(cls.logouts.server_close)
        cls.addClassCleanup(cls.logouts.shutdown)
        client = cls.admin.get('/clients', clientId=settings.SSO_KEYCLOAK_CLIENT_ID)[0]
        assert client['attributes']['backchannel.logout.url'].endswith(reverse('keycloak:backchannel-logout'))
        client['attributes']['backchannel.logout.url'] = f'http://{TEST_HOST}:{cls.logouts.server_port}/'
        cls.admin.realm('PUT', f"/clients/{client['id']}", json=client)
        if TEST_MAIL:
            host, _, port = os.environ['SSO_KEYCLOAK_TEST_SMTP'].partition(':')
            cls.admin.realm('PUT', '', json={'smtpServer': {'host': host, 'port': port, 'from': 'sso@example.com'}})

    def setUp(self):
        clear_cache()  # the signing key of the previous test was rolled back
        self.logouts.messages.clear()
        self.browser = Browser()  # the browser at Keycloak, self.client is the browser at the SSO
        self.user = self.create_user()

    def create_user(self, hasher='default', **kwargs):
        user = get_user_model().objects.create_user(f'User-{uuid4().hex[:8]}', None, first_name='Ä', **kwargs)
        user.password = make_password(PASSWORD, hasher=hasher)
        user.save()
        user.create_primary_email(f'{user.username}@example.com', confirmed=True)
        return get_user_model().objects.get(pk=user.pk)

    def add_totp(self, user):
        device = TOTPDevice.objects.create(user=user, name='phone', confirmed=True, key=random_hex(20).decode())
        Profile.objects.create(user=user, is_otp_enabled=True)
        return device

    def sync(self, user):
        return sync_user(self.admin, user, Lookup(self.admin))

    # Steps of a browser

    def open_login(self, next_url='/', **params):
        """The answer of Keycloak to a login at the SSO: a page, or the redirect back"""
        response = self.client.get(reverse('keycloak:login'), {'next': next_url, **params})
        return self.browser.get(response.url, allow_redirects=False)

    def submit(self, page, **data):
        self.assertEqual(page.status_code, 200, page.text[:500])
        action = PyQuery(page.text)('form').attr('action')
        return self.browser.post(action, data=data, allow_redirects=False)

    def submit_password(self, page, user, password=PASSWORD):
        return self.submit(page, username=user.username, password=password)

    def back_to_sso(self, response):
        self.assertEqual(response.status_code, 302, PyQuery(response.text)('body').text()[:300])
        url = urlsplit(response.headers['Location'])
        self.assertEqual(url.path, reverse('keycloak:callback'))
        return self.client.get(f'{url.path}?{url.query}')

    @staticmethod
    def token(device):
        return pyotp.TOTP(b32encode(device.bin_key).decode()).now()

    def assertLoggedIn(self, user, is_verified=False):
        request = self.client.get(reverse('home')).wsgi_request
        self.assertEqual(request.user, user)
        self.assertEqual(request.user.is_verified, is_verified)

    # Login

    def test_login_with_imported_hashes(self):
        for hasher in ('pbkdf2_sha256', 'pbkdf2_sha1'):
            with self.subTest(hasher):
                self.client, self.browser = SSOClient(), Browser()
                user = self.create_user(hasher)
                self.sync(user)
                self.assertEqual(self.submit_password(self.open_login(), user, 'wrong').status_code, 200)
                response = self.back_to_sso(self.submit_password(self.open_login('/privacy/'), user))
                self.assertRedirects(response, '/privacy/', fetch_redirect_response=False)
                self.assertLoggedIn(user)

    def make_admin(self, user):
        """get_user_model().is_mfa_required depends on it"""
        get_user_model().objects.filter(pk=user.pk).update(is_staff=True)
        return get_user_model().objects.get(pk=user.pk)

    def set_up_totp(self, page):
        while page.status_code == 302:
            self.assertNotIn(reverse('keycloak:callback'), page.headers['Location'])
            page = self.browser.get(page.headers['Location'], allow_redirects=False)
        secret = PyQuery(page.text)('#totpSecret').attr('value')
        code = pyotp.TOTP(b32encode(secret.encode()).decode()).now()
        return self.submit(page, totp=code, totpSecret=secret, userLabel='phone')

    def test_login_with_imported_totp(self):
        device = self.add_totp(self.user)
        self.sync(self.user)
        page = self.submit_password(self.open_login(), self.user)
        self.back_to_sso(self.submit(page, otp=self.token(device)))
        self.assertLoggedIn(self.user, is_verified=True)

        # another SSO session in the same browser: still verified, without a new question
        self.client = SSOClient()
        self.back_to_sso(self.open_login())
        self.assertLoggedIn(self.user, is_verified=True)

    def test_devices_with_the_same_name(self):
        self.add_totp(self.user)
        TOTPDevice.objects.create(user=self.user, name='phone', confirmed=True, key=random_hex(20).decode())
        self.assertEqual(self.sync(self.user), ['user created with 3 credentials'])

    def test_disabled_second_factor_is_not_imported(self):
        self.add_totp(self.user)
        Profile.objects.filter(user=self.user).update(is_otp_enabled=False)
        user = get_user_model().objects.get(pk=self.user.pk)
        self.assertEqual(self.sync(user), ['user created with 1 credentials'])
        self.back_to_sso(self.submit_password(self.open_login(), user))
        self.assertLoggedIn(user)

    def test_second_factor_that_can_not_be_imported(self):
        """A user with only a passkey in the SSO has to set up a new second factor."""
        Profile.objects.create(user=self.user, is_otp_enabled=True)
        self.assertIn('second factor is mandatory', self.sync(self.user))
        self.back_to_sso(self.set_up_totp(self.submit_password(self.open_login(), self.user)))
        self.assertLoggedIn(self.user, is_verified=True)

    @override_settings(SSO_ADMIN_MFA_REQUIRED=True)
    def test_passkey_is_the_second_factor_after_the_password(self):
        """Somebody with the password must not get in, or be able to set up an own second factor."""
        admin = self.make_admin(self.user)
        self.sync(admin)
        path = f'/users/{admin.uuid}'
        passkey = {'credentialId': 'AAAA', 'aaguid': str(uuid4()), 'credentialPublicKey': 'AAAA', 'counter': 0,
                   'attestationStatementFormat': 'none', 'transports': []}
        self.admin.realm('PUT', path, json={**self.admin.get(path), 'credentials': [{
            'type': 'webauthn-passwordless', 'userLabel': 'key', 'secretData': '{}', 'credentialData': json.dumps(passkey)}]})
        page = self.submit_password(self.open_login(), admin)
        while page.status_code == 302:
            self.assertNotIn(reverse('keycloak:callback'), page.headers['Location'])
            page = self.browser.get(page.headers['Location'], allow_redirects=False)
        self.assertNotIn('totpSecret', page.text)
        self.assertTrue(PyQuery(page.text)('form#webauth'))

    @override_settings(SSO_ADMIN_MFA_REQUIRED=True)
    def test_reset_of_the_second_factor(self):
        device = self.add_totp(self.user)
        admin = self.make_admin(self.user)
        self.sync(admin)
        page = self.submit_password(self.open_login(), admin)
        self.back_to_sso(self.submit(page, otp=self.token(device)))

        path = f'/users/{admin.uuid}'
        key = {'credentialId': 'AAAA', 'aaguid': str(uuid4()), 'credentialPublicKey': 'AAAA', 'counter': 0,
               'attestationStatementFormat': 'none', 'transports': []}
        self.admin.realm('PUT', path, json={**self.admin.get(path), 'credentials': [
            {'type': kind, 'userLabel': kind, 'secretData': '{}', 'credentialData': json.dumps(key)}
            for kind in ('webauthn', 'webauthn-passwordless')]})
        self.assertEqual(sync.reset_second_factor(self.admin, admin), 3)
        self.assertEqual([c['type'] for c in self.admin.get(f'/users/{admin.uuid}/credentials')], ['password'])
        self.assertEqual(self.admin.get(f'/users/{admin.uuid}/sessions'), [])
        self.assertEqual(sync.reset_second_factor(self.admin, admin), 0)  # can be repeated
        with self.assertRaises(ValueError):
            sync.reset_second_factor(self.admin, self.create_user())  # not synced

        # an administrator still has to have a second factor
        self.client, self.browser = SSOClient(), Browser()
        self.back_to_sso(self.set_up_totp(self.submit_password(self.open_login(), admin)))
        self.assertLoggedIn(admin, is_verified=True)

    def test_user_can_use_the_account_console(self):
        self.sync(self.user)
        roles = self.admin.get(f'/users/{self.user.uuid}/role-mappings/clients/'
                               f"{self.admin.get('/clients', clientId='account')[0]['id']}/composite")
        self.assertIn('manage-account', [role['name'] for role in roles])

    def test_user_can_see_but_not_change_the_profile(self):
        UserPhoneNumber.objects.create(user=self.user, phone_type='home', phone='+49 1', primary=True)
        self.sync(self.user)
        # every attribute of the sync is declared (the language is an attribute of Keycloak itself)
        declared = {attribute['name'] for attribute in self.admin.get('/users/profile')['attributes']}
        self.assertEqual(sync.user_representation(self.user)['attributes'].keys() - declared - {'locale'}, set())

        # the account console: a public client of Keycloak
        client = self.admin.get('/clients', clientId='account-console')[0]
        redirect_uri = f"{realm_url()}/account/"
        params = {'client_id': client['clientId'], 'response_type': 'code', 'scope': 'openid', 'redirect_uri': redirect_uri,
                  'code_challenge': 'E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM', 'code_challenge_method': 'S256'}
        response = self.submit_password(self.browser.get(f"{endpoint('auth')}?{urlencode(params)}"), self.user)
        code = parse_qs(urlsplit(response.headers['Location']).query)['code'][0]
        # the verifier belongs to the challenge above, both are the example of RFC 7636
        token = _send('POST', endpoint('token'), data={
            'grant_type': 'authorization_code', 'code': code, 'redirect_uri': redirect_uri, 'client_id': client['clientId'],
            'code_verifier': 'dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk'}).json()['access_token']
        headers = {'Authorization': f'Bearer {token}', 'Accept': 'application/json'}
        account = _send('GET', redirect_uri, headers=headers).json()
        self.assertEqual(account['attributes']['phoneNumber'], ['+49 1'])
        self.assertFalse(account['attributes'].keys() & {'is_center', 'sso_managed', 'sso_credentials'})
        account['attributes']['phoneNumber'] = ['+49 2']
        requests.post(redirect_uri, json=account, headers=headers, timeout=10)
        self.assertEqual(self.admin.get(f'/users/{self.user.uuid}')['attributes']['phoneNumber'], ['+49 1'])

    @override_settings(SSO_ADMIN_MFA_REQUIRED=True)
    def test_new_admin_has_to_set_up_a_second_factor(self):
        self.sync(self.user)
        self.back_to_sso(self.submit_password(self.open_login(), self.user))
        self.assertLoggedIn(self.user)

        admin = self.make_admin(self.user)
        self.assertEqual(self.sync(admin), ['second factor is mandatory'])
        self.assertEqual(self.sync(admin), [])
        # the old session at Keycloak has ended
        self.client = SSOClient()
        self.back_to_sso(self.set_up_totp(self.submit_password(self.open_login(), admin)))
        self.assertLoggedIn(admin, is_verified=True)

        get_user_model().objects.filter(pk=admin.pk).update(is_staff=False)
        self.assertEqual(self.sync(get_user_model().objects.get(pk=admin.pk)), ['second factor is optional'])

    @override_settings(SSO_ADMIN_MFA_REQUIRED=True)
    def test_admin_that_was_not_synced(self):
        """Keycloak doesn't know yet that the user needs a second factor. The login makes up for it."""
        self.sync(self.user)
        admin = self.make_admin(self.user)
        response = self.back_to_sso(self.submit_password(self.open_login(), admin))
        self.assertTrue(response.url.startswith(endpoint('auth')))
        self.assertTrue(self.client.get(reverse('home')).wsgi_request.user.is_anonymous)
        page = self.browser.get(response.url, allow_redirects=False)
        self.back_to_sso(self.set_up_totp(self.submit_password(page, admin)))
        self.assertLoggedIn(admin, is_verified=True)

    def test_client_demands_second_factor(self):
        self.sync(self.user)
        self.back_to_sso(self.submit_password(self.open_login(), self.user))
        self.assertLoggedIn(self.user)
        response = self.back_to_sso(self.submit_password(self.open_login(two_factor='1'), self.user))
        page = self.browser.get(response.url, allow_redirects=False)
        self.back_to_sso(self.set_up_totp(self.submit_password(page, self.user)))
        self.assertLoggedIn(self.user, is_verified=True)
        self.assertEqual(self.sync(self.user), ['second factor is optional'])

    def test_second_factor_in_the_tokens_for_clients(self):
        device = self.add_totp(self.user)
        self.sync(self.user)
        page = self.submit_password(self.open_login(), self.user)
        self.back_to_sso(self.submit(page, otp=self.token(device)))
        client = Client.objects.create(name='c', redirect_uris='http://localhost/cb', scopes='openid', type='web')
        parameters = {'client_id': client.uuid.hex, 'redirect_uri': 'http://localhost/cb'}
        response = self.client.get(reverse('oauth2:authorize'), {
            **parameters, 'response_type': 'code', 'scope': 'openid', 'state': 's', 'nonce': 'n',
            'claims': '{"id_token": {"acr": {"values": ["2"]}}}'})
        code = parse_qs(urlsplit(response.url).query)['code'][0]
        response = self.client.post(reverse('oauth2:token'), {
            **parameters, 'grant_type': 'authorization_code', 'code': code, 'client_secret': client.client_secret})
        for name in ('id_token', 'access_token'):
            self.assertEqual(jwt.decode(response.json()[name], options={'verify_signature': False})['acr'], '2')

    def test_removed_prompt_is_noticed(self):
        self.sync(self.user)
        self.back_to_sso(self.submit_password(self.open_login(), self.user))
        # somebody else at the open browser, some time later
        with patch('sso.keycloak.views.time.time', return_value=time.time() + 300):
            response = self.client.get(reverse('keycloak:login'), {'next': '/oauth2/authorize/?prompt=login'})
        self.assertIn('prompt=login', response.url)
        page = self.browser.get(response.url.replace('&prompt=login', ''), allow_redirects=False)
        self.assertEqual(self.back_to_sso(page).status_code, 400)

    def test_credentials_until_the_login_is_at_keycloak(self):
        self.sync(self.user)
        self.user.set_password('new')
        self.user.save()
        self.assertEqual(self.sync(self.user), [])  # the login is at Keycloak, the password there is valid

        with self.settings(SSO_KEYCLOAK_LOGIN=False):
            device = self.add_totp(self.user)
            user = get_user_model().objects.get(pk=self.user.pk)
            self.assertEqual(self.sync(user), ['2 credentials transferred'])
            self.assertEqual(self.sync(user), [])
        page = self.submit_password(self.open_login(), user, 'new')
        self.back_to_sso(self.submit(page, otp=self.token(device)))
        self.assertLoggedIn(user, is_verified=True)

        # a deleted device is removed
        device.delete()
        with self.settings(SSO_KEYCLOAK_LOGIN=False):
            user = get_user_model().objects.get(pk=self.user.pk)
            self.assertIn('1 credentials transferred', self.sync(user))
        self.assertEqual([c['type'] for c in self.admin.get(f'/users/{user.uuid}/credentials')], ['password'])

    @skipUnless(TEST_MAIL, 'SSO_KEYCLOAK_TEST_MAIL is not set')
    def test_new_user_sets_password(self):
        request = self.client.get('/').wsgi_request
        request.user = self.user
        send_account_created_email(self.user, request)
        self.assertEqual(len(mail.outbox), 0)
        page = self.browser.get(self.get_link_from_mail())
        link = PyQuery(page.text)('#kc-info-message a').attr('href')
        if link:  # "click here to proceed"
            page = self.browser.get(link)
        self.submit(page, **{'password-new': 'set-by-user', 'password-confirm': 'set-by-user'})
        self.browser = Browser()
        self.back_to_sso(self.submit_password(self.open_login(), self.user, 'set-by-user'))
        self.assertLoggedIn(self.user)

    def get_link_from_mail(self):
        messages = requests.get(f'{TEST_MAIL}/api/v1/search', params={'query': f'to:{self.user.primary_email()}'}).json()['messages']
        text = requests.get(f"{TEST_MAIL}/api/v1/message/{messages[0]['ID']}").json()['Text']
        return re.search(r'https?://\S+', text)[0]

    @skipUnless(TEST_MAIL, 'SSO_KEYCLOAK_TEST_MAIL is not set')
    def test_forgotten_password_does_not_replace_the_second_factor(self):
        device = self.add_totp(self.user)
        self.sync(self.user)
        page = self.open_login()
        link = next(PyQuery(a).attr('href') for a in PyQuery(page.text)('a') if 'reset-credentials' in PyQuery(a).attr('href'))
        page = self.browser.get(requests.compat.urljoin(page.url, link))
        self.submit(page, username=self.user.username)
        page = self.browser.get(self.get_link_from_mail())
        page = self.submit(page, **{'password-new': 'set-by-user', 'password-confirm': 'set-by-user'})
        while page.status_code == 302:
            self.assertNotIn(reverse('keycloak:callback'), page.headers['Location'])
            page = self.browser.get(page.headers['Location'], allow_redirects=False)
        self.assertNotIn('totpSecret', page.text)

        page = self.submit_password(self.open_login(), self.user, 'set-by-user')
        self.back_to_sso(self.submit(page, otp=self.token(device)))
        self.assertLoggedIn(self.user, is_verified=True)

    def test_mail_that_can_not_be_sent_is_reported(self):
        request = self.client.get('/').wsgi_request
        request.user = self.user
        with self.assertLogs('sso.keycloak.account', 'ERROR'), override_settings(SSO_KEYCLOAK_URL='http://127.0.0.1:1'):
            send_account_created_email(self.user, request)

    def test_reauthentication(self):
        self.sync(self.user)
        self.back_to_sso(self.submit_password(self.open_login(), self.user))
        first = self.client.session[SESSION_AUTH_DATE]
        time.sleep(2)

        # another SSO session gets the age of the Keycloak session, not a new one
        self.client = SSOClient()
        self.back_to_sso(self.open_login())
        self.assertEqual(self.client.session[SESSION_AUTH_DATE], first)
        self.user.refresh_from_db()
        self.assertEqual(int(self.user.last_login.timestamp()), first)

        # a login while logged in asks for the password again
        page = self.open_login()
        self.back_to_sso(self.submit(page, username=self.user.username, password=PASSWORD))
        self.assertGreaterEqual(self.client.session[SESSION_AUTH_DATE], first + 2)

    def test_unknown_and_inactive_user(self):
        self.sync(self.user)
        get_user_model().objects.filter(pk=self.user.pk).update(is_active=False)
        response = self.back_to_sso(self.submit_password(self.open_login(), self.user))
        self.assertEqual(response.status_code, 400)
        self.assertTrue(self.client.get(reverse('home')).wsgi_request.user.is_anonymous)

    def test_code_is_bound_to_the_browser(self):
        self.sync(self.user)
        response = self.submit_password(self.open_login(), self.user)
        self.client = SSOClient()
        self.assertEqual(self.back_to_sso(response).status_code, 400)

    # Logout

    def test_logout_at_the_sso(self):
        self.sync(self.user)
        self.back_to_sso(self.submit_password(self.open_login(), self.user))
        self.assertEqual(self.open_login().status_code, 200)  # reauthentication
        self.client.get(reverse('auth:logout'))
        self.assertEqual(self.admin.get(f'/users/{self.user.uuid}/sessions'), [])
        self.assertEqual(self.open_login().status_code, 200)

    @override_settings(SSO_ADMIN_MAX_AGE=1000)
    def test_logout_in_the_admin(self):
        get_user_model().objects.filter(pk=self.user.pk).update(is_staff=True)
        self.sync(self.user)
        for is_recent in (True, False):  # the logout also works if the login is too old for the admin
            with self.subTest(is_recent=is_recent):
                self.back_to_sso(self.submit_password(self.open_login(), self.user))
                self.assertEqual(len(self.admin.get(f'/users/{self.user.uuid}/sessions')), 1)
                self.assertEqual(self.client.get(reverse('admin:logout')).status_code, 405)
                self.assertLoggedIn(self.user)
                with patch('sso.admin.is_recent_auth_time', return_value=is_recent):
                    self.assertEqual(self.client.post(reverse('admin:logout')).status_code, 200)
                self.assertEqual(self.admin.get(f'/users/{self.user.uuid}/sessions'), [])
                self.assertTrue(self.client.get(reverse('home')).wsgi_request.user.is_anonymous)

    def test_logout_at_keycloak(self):
        self.sync(self.user)
        self.back_to_sso(self.submit_password(self.open_login(), self.user))
        page = self.browser.get(endpoint('logout'))
        self.assertEqual(page.status_code, 200)
        form = PyQuery(page.text)('form')
        data = {PyQuery(i).attr('name'): PyQuery(i).attr('value') for i in form('input') if PyQuery(i).attr('name')}
        self.assertLoggedIn(self.user)
        self.browser.post(requests.compat.urljoin(page.url, form.attr('action')), data=data)
        self.deliver_logouts(1)
        self.assertTrue(self.client.get(reverse('home')).wsgi_request.user.is_anonymous)

    def deliver_logouts(self, number):
        self.assertEqual(len(self.logouts.messages), number)
        for message in self.logouts.messages:
            response = SSOClient().post(reverse('keycloak:backchannel-logout'), message, content_type='application/x-www-form-urlencoded')
            self.assertEqual(response.status_code, 200)
        self.logouts.messages.clear()

    def login_with_new_browser(self, password=PASSWORD):
        self.client, self.browser = SSOClient(), Browser()
        self.back_to_sso(self.submit_password(self.open_login(), self.user, password))
        self.assertLoggedIn(self.user)
        return self.client

    def is_logged_in(self, client):
        return not client.get(reverse('home')).wsgi_request.user.is_anonymous

    def test_logout_of_another_device(self):
        self.sync(self.user)
        phone, laptop = self.login_with_new_browser(), self.login_with_new_browser()
        self.admin.realm('DELETE', f'/sessions/{phone.session[KEYCLOAK_SID_KEY]}')
        self.deliver_logouts(1)
        self.assertEqual((self.is_logged_in(phone), self.is_logged_in(laptop)), (False, True))
        tablet = self.login_with_new_browser()
        sync.end_sessions(self.admin, self.user)
        self.deliver_logouts(2)
        self.assertEqual((self.is_logged_in(laptop), self.is_logged_in(tablet)), (False, False))
        self.user.refresh_from_db()
        self.assertEqual(self.user.session_version, 0)

    def get_code(self, client, user_client):
        response = user_client.get(reverse('oauth2:authorize'), {
            'client_id': client.uuid.hex, 'redirect_uri': client.redirect_uris, 'response_type': 'code', 'scope': client.scopes,
            'state': 's', 'nonce': 'n'})
        return parse_qs(urlsplit(response.url).query)['code'][0]

    @staticmethod
    def request_token(client, **data):
        return SSOClient().post(reverse('oauth2:token'), {
            'client_id': client.uuid.hex, 'client_secret': client.client_secret, 'redirect_uri': client.redirect_uris, **data})

    def test_refresh_tokens_of_the_clients(self):
        app = Client.objects.create(name='c', redirect_uris='http://localhost/cb', scopes='openid offline_access', type='web')

        def login_to_app(user_client):
            response = self.request_token(app, grant_type='authorization_code', code=self.get_code(app, user_client))
            return response.json()['refresh_token']

        def refresh(token):
            response = self.request_token(app, grant_type='refresh_token', refresh_token=token)
            return response.json().get('refresh_token') if response.status_code == 200 else None

        self.sync(self.user)
        phone, laptop, tablet = (self.login_with_new_browser() for _ in range(3))
        phone_token, laptop_token, tablet_token = (login_to_app(client) for client in (phone, laptop, tablet))
        phone_token = refresh(phone_token)  # the new token belongs to the same session
        self.assertEqual(RefreshToken.objects.get(token=phone_token).keycloak_session_id, phone.session[KEYCLOAK_SID_KEY])

        # a logout at the SSO only ends the session, although Keycloak reports it as well
        laptop.get(reverse('auth:logout'))
        self.deliver_logouts(1)
        laptop_token = refresh(laptop_token)
        self.assertTrue(laptop_token)

        # the user signs out all devices
        unused_code = self.get_code(app, phone)
        sync.end_sessions(self.admin, self.user)
        messages = list(self.logouts.messages)
        self.deliver_logouts(2)
        self.assertIsNone(refresh(phone_token))
        self.assertIsNone(refresh(tablet_token))
        self.assertEqual(self.request_token(app, grant_type='authorization_code', code=unused_code).status_code, 400)
        self.assertTrue(refresh(laptop_token))  # its session had ended before, Keycloak doesn't know it any more

        # The session ends while a request is being processed. The token is still created, but it can't be used.
        for grant_type in ('authorization_code', 'refresh_token'):
            with self.subTest(grant_type):
                user_client = self.login_with_new_browser()
                data = {'code': self.get_code(app, user_client)} if grant_type == 'authorization_code' else \
                    {'refresh_token': login_to_app(user_client)}
                save_bearer_token = OIDCRequestValidator.save_bearer_token

                def save(*args, **kwargs):
                    sync.end_sessions(self.admin, self.user)
                    self.deliver_logouts(1)
                    return save_bearer_token(*args, **kwargs)

                with patch.object(OIDCRequestValidator, 'save_bearer_token', save):
                    response = self.request_token(app, grant_type=grant_type, **data)
                self.assertEqual(response.status_code, 200)
                self.assertIsNone(refresh(response.json()['refresh_token']))

        # a repeated message has no effect on anything else
        new = login_to_app(self.login_with_new_browser())
        self.logouts.messages.extend(messages)
        self.deliver_logouts(2)
        self.assertTrue(refresh(new))

    def test_logout_at_the_sso_without_keycloak(self):
        """The session goes on at Keycloak, so that it can still be ended there together with the refresh tokens."""
        self.sync(self.user)
        def logout(cause):
            client = self.login_with_new_browser()
            with patch('sso.keycloak.client.KeycloakAdmin.realm') as realm, self.assertLogs('sso.keycloak.views', 'ERROR'):
                realm.side_effect = KeycloakError('x')
                realm.side_effect.__cause__ = cause
                client.get(reverse('auth:logout'))
            self.assertFalse(self.is_logged_in(client))

        logout(requests.ConnectTimeout())
        self.assertFalse(EndedSession.objects.exists())

        # Maybe Keycloak still ends it and reports it. If not, the next login uses this session again.
        logout(requests.ReadTimeout())
        self.assertFalse(EndedSession.objects.get().revokes_tokens)
        self.client = SSOClient()
        self.back_to_sso(self.open_login())
        self.assertLoggedIn(self.user)

    def test_change_of_the_password(self):
        def change_password(password):
            self.admin.realm('PUT', f'/users/{self.user.uuid}/reset-password', json={'type': 'password', 'value': password, 'temporary': False})

        self.sync(self.user)
        phone, laptop = self.login_with_new_browser(), self.login_with_new_browser()
        self.assertTrue(self.is_logged_in(phone))  # the login of the laptop has not changed anything

        # noticed at the next login
        change_password('new-pässword-1')
        laptop = self.login_with_new_browser('new-pässword-1')
        self.assertEqual((self.is_logged_in(phone), self.is_logged_in(laptop)), (False, True))

        # noticed by the regular sync, because Keycloak has reported ended sessions of the user
        phone = self.login_with_new_browser('new-pässword-1')
        change_password('new-pässword-2')
        self.assertNotIn(self.user, sync.users_with_ended_sessions())
        self.admin.realm('DELETE', f'/sessions/{phone.session[KEYCLOAK_SID_KEY]}')
        self.deliver_logouts(1)
        self.assertTrue(self.is_logged_in(laptop))
        user = sync.users_with_ended_sessions().get()
        self.assertEqual(sync.check_password_date(self.admin, user), ['password changed, all sessions ended'])
        self.assertEqual(sync.check_password_date(self.admin, user), [])
        self.assertFalse(self.is_logged_in(laptop))

    def test_change_of_the_password_before_the_first_login(self):
        """The sessions from the time before the login was at Keycloak end as well."""
        with self.settings(SSO_KEYCLOAK_LOGIN=False):
            self.sync(self.user)
            old = SSOClient()
            self.assertTrue(old.login(username=self.user.username, password=PASSWORD))
        self.assertTrue(self.is_logged_in(old))
        self.admin.realm('PUT', f'/users/{self.user.uuid}/reset-password', json={'type': 'password', 'value': 'new-pässword', 'temporary': False})
        self.login_with_new_browser('new-pässword')
        self.assertFalse(self.is_logged_in(old))

    def test_remember_me(self):
        self.sync(self.user)
        for data, is_kept in (({}, False), ({'rememberMe': 'on'}, True)):
            with self.subTest(data):
                self.client, self.browser = SSOClient(), Browser()
                self.back_to_sso(self.submit(self.open_login(), username=self.user.username, password=PASSWORD, **data))
                self.assertAlmostEqual(self.client.session[KEYCLOAK_EXPIRES_KEY], time.time() + settings.SESSION_COOKIE_AGE, delta=60)
                self.client = SSOClient()
                self.browser.cookies.clear_session_cookies()  # the browser is closed
                self.assertEqual(self.open_login().status_code, 302 if is_kept else 200)

    # Sync

    def test_sync_user(self):
        application = Application.objects.create(title=uuid4().hex)
        roles = [ApplicationRole.objects.create(application=application, role=Role.objects.create(name=uuid4().hex))
                 for _ in range(2)]
        sync_application(self.admin, application)
        self.assertEqual(sync_application(self.admin, application), [])

        profile = self.create_role_profile(roles[0])
        name = profile.name
        self.user.role_profiles.add(profile)
        # Not in Keycloak yet: the user gets the role directly.
        self.assertEqual(self.sync(self.user), ['user created with 1 credentials', f'WARNING role profile {profile.name} is missing in Keycloak',
                                                f'roles added: {roles[0].role.name}'])
        self.assertEqual(self.sync_role_profiles(), [f'role {name} created', f'{name}: roles added: {roles[0].role.name}'])
        self.assertEqual(self.sync_role_profiles(), [])
        self.assertEqual(self.sync(self.user), [f'role profiles added: {name}', f'roles removed: {roles[0].role.name}'])
        self.assertEqual(self.get_roles(), {roles[0].role.name})
        self.assertEqual(self.admin.get(f'/users/{self.user.uuid}')['id'], str(self.user.uuid))
        self.assertEqual(self.sync(self.user), [])

        # a change of the profile reaches the user, although the user itself is not synced
        profile.application_roles.set([roles[1]])
        self.assertEqual(self.sync_role_profiles(), [f'{name}: roles added: {roles[1].role.name}', f'{name}: roles removed: {roles[0].role.name}'])
        self.assertEqual(self.get_roles(), {roles[1].role.name})
        self.assertEqual(self.sync(self.user), [])

        # given individually as well: stays when the user loses the profile
        self.user.application_roles.add(roles[1])
        self.assertEqual(self.sync(self.user), [f'roles added: {roles[1].role.name}'])
        self.user.role_profiles.clear()
        self.assertEqual(self.sync(self.user), [f'role profiles removed: {name}'])
        self.assertEqual(self.get_roles(), {roles[1].role.name})
        self.user.role_profiles.add(profile)
        self.sync(self.user)

        # deleted in the SSO: gone in Keycloak and with it from the user
        roles[1].delete()
        self.assertEqual(sync_application(self.admin, application), [f'role {roles[1].role.name} removed'])
        self.assertEqual(self.sync_role_profiles() + self.sync(self.user), [])
        self.assertEqual(self.get_roles(), set())

    def create_role_profile(self, *application_roles, name=None):
        profile = RoleProfile.objects.create(name=name or uuid4().hex)
        profile.application_roles.set(application_roles)
        return profile

    def sync_role_profiles(self, **kwargs):
        return sync_role_profiles(self.admin, Lookup(self.admin), **{'max_removed': 100, **kwargs})

    def remove_groups(self):
        """The other tests count the groups."""
        for group in Lookup(self.admin).groups.values():
            if group['parent'] is None:  # the groups below are removed with it
                self.admin.realm('DELETE', f"/groups/{group['id']}")

    def get_roles(self):
        """Names of all roles of self.user for applications, also those that come from a role profile"""
        path = f'/users/{self.user.uuid}/role-mappings/clients'
        return {role['name'] for application in Application.objects.all() if self.admin.get_or_none(f'/clients/{application.uuid}')
                for role in self.admin.get(f'{path}/{application.uuid}/composite')}

    def test_role_profiles(self):
        application = self.create_shop()[0]
        application_role = application.applicationrole_set.get()
        first, second = self.create_role_profile(application_role, name='First / A'), self.create_role_profile(name='Second')
        # the application is missing in Keycloak: a warning, and the role is given as soon as it is there
        changes = self.sync_role_profiles()
        self.assertIn(f'WARNING role {application.uuid}/Admin is missing in Keycloak', changes)
        sync_application(self.admin, application)
        self.assertEqual(self.sync_role_profiles(), ['First / A: roles added: Admin'])

        self.user.role_profiles.add(first)
        self.sync(self.user)
        ids = {uuid: role['id'] for uuid, role in Lookup(self.admin).role_profiles.items()}

        # swapped names, the users keep their roles
        RoleProfile.objects.filter(pk=first.pk).update(name='Second')
        RoleProfile.objects.filter(pk=second.pk).update(name='First / A')
        self.sync_role_profiles()
        self.assertEqual(self.sync_role_profiles() + self.sync(self.user), [])
        roles = Lookup(self.admin).role_profiles
        self.assertEqual({uuid: role['id'] for uuid, role in roles.items()}, ids)
        self.assertEqual([roles[p.uuid.hex]['name'] for p in (first, second)], ['Second', 'First / A'])

        # two with the same name
        RoleProfile.objects.filter(pk=second.pk).update(name='Second')
        self.sync_role_profiles()
        roles = Lookup(self.admin).role_profiles
        self.assertEqual({roles[p.uuid.hex]['name'] for p in (first, second)}, {f'Second ({p.uuid.hex[:8]})' for p in (first, second)})

        # Roles that an administrator has added in the console stay. Realm roles without the marker are not touched.
        foreign = uuid4().hex
        self.admin.realm('POST', '/roles', json={'name': foreign})
        role = self.admin.get(f'/roles/{foreign}')
        self.admin.realm('POST', f"/roles-by-id/{ids[first.uuid.hex]}/composites", json=[role])
        self.assertEqual(self.sync_role_profiles(), [])
        self.assertIn(foreign, [r['name'] for r in self.admin.get(f"/roles-by-id/{ids[first.uuid.hex]}/composites")])

        # A name that Keycloak refuses, or too many deleted ones: the role is taken away nevertheless.
        self.admin.realm('POST', '/roles', json={'name': 'taken'})
        RoleProfile.objects.filter(pk=first.pk).update(name='taken')
        first.application_roles.clear()
        changes = self.sync_role_profiles()
        self.assertTrue(any(change.startswith('WARNING') and 'was not renamed' in change for change in changes), changes)
        self.assertEqual(self.get_roles(), set())
        RoleProfile.objects.filter(pk=first.pk).update(name='First')
        self.sync_role_profiles()

        # renamed since the start of a full sync: Keycloak looks for the name of the role
        lookup = Lookup(self.admin)
        self.assertIn(second.uuid.hex, lookup.role_profiles)
        RoleProfile.objects.filter(pk=second.pk).update(name='Renamed')
        self.sync_role_profiles()
        self.user.role_profiles.add(second)
        self.assertEqual(sync_user(self.admin, self.user, lookup), ['role profiles added: Renamed'])

        third = self.create_role_profile(application_role)
        self.sync_role_profiles()
        third.application_roles.clear()
        RoleProfile.objects.filter(pk__in=[first.pk, second.pk]).delete()
        with self.assertRaises(KeycloakError):
            self.sync_role_profiles(max_removed=1)
        self.assertEqual(Lookup(self.admin).get_profile_roles(third.uuid.hex), {})
        self.assertEqual(len(self.sync_role_profiles()), 2)
        self.assertEqual(self.get_roles(), set())
        self.assertEqual(self.sync(self.user), [])
        self.assertEqual(self.admin.get(f'/roles/{foreign}')['id'], role['id'])

    @override_settings(SSO_KEYCLOAK_USER_ATTRIBUTES=['member_since'])
    def test_claims(self):
        """Everything about the user that a client gets in its tokens. A role profile looks like the single roles."""
        self.addCleanup(self.remove_groups)
        association = Association.objects.create(name='a')
        germany = Country.objects.create(name='A', printable_name='A', iso2_code='XC', iso3_code='XC', continent='EU')
        country = OrganisationCountry.objects.create(association=association, country=germany)
        region = AdminRegion.objects.create(name='North', organisation_country=country, slug='north')
        center = Organisation.objects.create(name='c', association=association, organisation_country=country, admin_region=region)
        application = Application.objects.create(title=uuid4().hex, url='https://shop.example.com/', order=3)
        other = Application.objects.create(title=uuid4().hex)
        roles = [ApplicationRole.objects.create(application=a, role=Role.objects.create(name=uuid4().hex)) for a in (application, other)]
        client = Client.objects.create(name='c', application=application, redirect_uris='http://localhost/cb', scopes='openid profile address phone')

        user = self.user
        user.role_profiles.add(self.create_role_profile(*roles))
        user.gender, user.dob, user.timezone, user.language, user.is_subscriber = 'f', date(1980, 1, 2), 'Europe/Berlin', 'de', True
        user.homepage, user.picture = 'https://example.com/', 'image/x.png'
        user.save()
        Membership.objects.create(user=user, organisation=center, primary=True)
        UserAttribute.objects.create(user=user, name='member_since', value='2020')
        UserAttribute.objects.create(user=user, name='internal', value='x')
        UserAddress.objects.create(user=user, address_type='work', addressee='x', city='Other', country=germany)
        address = UserAddress.objects.create(user=user, address_type='home', addressee='x', street_address='Street 1', city='City',
                                             postal_code='123', region='Region', country=germany, primary=True)
        UserPhoneNumber.objects.create(user=user, phone_type='home', phone='+49 1')
        UserPhoneNumber.objects.create(user=user, phone_type='mobile', phone='+49 2', primary=True)
        for item in (application, other):
            sync_application(self.admin, item)
        self.sync_role_profiles()
        sync_client(self.admin, client)
        sync_groups(self.admin, max_removed=100)
        self.sync(user)
        self.assertEqual(self.sync(user), [])

        def get_claims(token='id_token'):
            return jwt.decode(self.get_access_token(client, 'openid profile address phone')[token], options={'verify_signature': False})

        claims = get_claims()
        expected = {
            'center': str(center.uuid), 'region': str(region.uuid), 'country': 'XC', 'is_subscriber': True, 'roles': [roles[0].role.name],
            'gender': 'female', 'birthdate': '1980-01-02', 'zoneinfo': 'Europe/Berlin', 'locale': 'de', 'website': 'https://example.com/',
            'phone_number': '+49 2'}
        self.assertEqual({name: claims.get(name) for name in expected}, expected)
        self.assertTrue(claims['picture'].startswith('http'), claims['picture'])
        self.assertEqual({k: v for k, v in claims['address'].items() if k != 'formatted'}, {
            'street_address': 'Street 1', 'locality': 'City', 'region': 'Region', 'postal_code': '123', 'country': 'XC'})
        self.assertEqual(get_claims('access_token')['roles'], [roles[0].role.name])
        attributes = self.admin.get(f'/users/{user.uuid}')['attributes']
        self.assertEqual((attributes['member_since'], attributes['is_center']), (['2020'], ['false']))
        self.assertNotIn('internal', attributes)
        container = self.admin.get(f'/clients/{application.uuid}')
        self.assertEqual((container['baseUrl'], container['attributes']['sso.order'], container['attributes']['sso.navigation']),
                         ('https://shop.example.com/', '3', 'true'))

        # deleted in the SSO
        address.delete()
        user.useraddress_set.all().delete()
        user.userphonenumber_set.all().delete()
        user.userattribute_set.all().delete()
        user.gender, user.language = '', ''
        user.save()
        self.assertEqual(self.sync(user), ['user updated'])
        self.assertEqual(self.sync(user), [])
        claims = get_claims()
        self.assertFalse(claims.keys() & {'gender', 'phone_number'})
        self.assertFalse(claims.get('address'))
        self.assertNotIn('member_since', self.admin.get(f'/users/{user.uuid}')['attributes'])
        self.assertEqual(claims['locale'], 'de')  # the language of the pages of Keycloak stays

    def test_groups_from_before_the_claims(self):
        """Groups that only have the marker get the other attribute."""
        self.addCleanup(self.remove_groups)
        association = Association.objects.create(name='a')
        center = Organisation.objects.create(name=uuid4().hex, association=association)
        sync_groups(self.admin, max_removed=100)
        group = Lookup(self.admin).groups[center.uuid.hex]
        self.admin.realm('PUT', f"/groups/{group['id']}", json={'name': center.name, 'attributes': {'sso_uuid': [center.uuid.hex]}})
        self.assertEqual(sync_groups(self.admin), [f'group {center.name} updated'])
        self.assertEqual(sync_groups(self.admin), [])

    def test_client_ids(self):
        title = f'Shop.{uuid4().hex[:8]}'
        slug = title.lower().replace('.', '-')

        def create(title, client_name='Website'):
            application = Application.objects.create(title=title)
            ApplicationRole.objects.create(application=application, role=role)
            return application, Client.objects.create(name=client_name, application=application, redirect_uris='http://localhost/cb')

        def sync_items():
            for application, client in items:
                sync_application(self.admin, application)
                client.refresh_from_db()
                sync_client(self.admin, client)
            for application, client in items:
                self.assertEqual(sync_application(self.admin, application) + sync_client(self.admin, client), [])

        def client_ids():
            return [self.admin.get(f'/clients/{item.uuid}')['clientId'] for item in items[0]]

        def roles(application):
            return self.admin.get(f'/users/{self.user.uuid}/role-mappings')['clientMappings'][application]['mappings']

        role = Role.objects.create(name='Admin')
        items = [create(title)]
        application, client = items[0]
        sync_items()
        self.assertEqual(client_ids(), [slug, f'{slug}-web'])
        self.user.application_roles.add(application.applicationrole_set.get())
        self.sync(self.user)
        self.assertEqual([role['name'] for role in roles(slug)], ['Admin'])

        # a new title: the roles stay with the user and get into the tokens, the client id for the login doesn't change
        application.title = f'{title} new'
        application.save()
        sync_items()
        self.assertEqual(client_ids(), [f'{slug}-new', f'{slug}-web'])
        self.assertEqual([role['name'] for role in roles(f'{slug}-new')], ['Admin'])
        self.assertEqual(self.sync(self.user), [])
        mapper = next(m for m in self.admin.get(f'/clients/{client.uuid}')['protocolMappers'] if m['name'] == 'roles')
        self.assertEqual(mapper['config']['usermodel.clientRoleMapping.clientId'], f'{slug}-new')

        # another application with the same name
        items.append(create(f'{title} NEW'))
        sync_items()
        self.assertEqual(client_ids(), [f'{slug}-new-{application.uuid.hex[:8]}', f'{slug}-web'])
        self.assertEqual(self.sync(self.user), [])

        # deleted and created again
        other, other_client = items.pop()
        old = other.uuid
        for deleted in (other_client, other):
            uuid = deleted.uuid
            deleted.delete()
            self.assertEqual(len(sync.disable_client(self.admin, uuid)), 1)
            self.assertEqual(sync.disable_client(self.admin, uuid), [])
        self.assertIn('-deleted-', self.admin.get(f'/clients/{old}')['clientId'])
        items.append(create(f'{title} NEW'))
        sync_items()
        self.assertEqual(items[1][1].keycloak_client_id, f'{slug}-new-{items[1][0].uuid.hex[:8]}-web')

    def create_shop(self, title=None, **kwargs):
        """An application with one role that belongs to the service account of its client"""
        application = Application.objects.create(title=title or f'Shop {uuid4().hex[:8]}')
        application_role = ApplicationRole.objects.create(application=application, role=Role.objects.get_or_create(name='Admin')[0])
        client = Client.objects.create(name='x', application=application, type='service', **kwargs)
        client.ensure_service_user_exists()
        client.user.application_roles.add(application_role)
        return application, client

    def sync_shop(self, application, client):
        client.refresh_from_db()
        return sync_application(self.admin, application) + sync_client(self.admin, client)

    def get_token_roles(self, client):
        client_id = self.admin.get(f'/clients/{client.uuid}')['clientId']
        token = _send('POST', endpoint('token'), data={'grant_type': 'client_credentials', 'client_id': client_id,
                                                       'client_secret': client.client_secret}).json()['access_token']
        return jwt.decode(token, options={'verify_signature': False}).get('roles')

    def test_deactivated_before_it_was_deleted(self):
        application, client = self.create_shop()
        self.sync_shop(application, client)
        client_id = client.keycloak_client_id
        application.is_active = client.is_active = False
        application.save()
        client.save()
        self.sync_shop(application, client)
        # deactivated is not deleted
        self.assertEqual(self.admin.get(f'/clients/{client.uuid}')['clientId'], client_id)
        client.delete()
        application.delete()
        changes = sync.disable_missing_clients(self.admin)
        self.assertIn(f'client {client_id} disabled, it does not exist in the SSO', changes)
        self.assertEqual(sync.disable_missing_clients(self.admin), [])
        new, new_client = self.create_shop(application.title)
        self.sync_shop(new, new_client)
        self.assertEqual(new_client.keycloak_client_id, client_id)

    def test_deleted_and_created_again_in_one_run(self):
        application, client = self.create_shop()
        self.sync_shop(application, client)
        client.delete()
        application.delete()
        new, new_client = self.create_shop(application.title)
        out = StringIO()
        call_command('keycloak_sync', username=[self.user.username], max_removed=100, stdout=out, stderr=out)
        self.assertEqual(self.admin.get(f'/clients/{new_client.uuid}')['clientId'], client.keycloak_client_id)

        with override_settings(SSO_KEYCLOAK_SYNC=True):
            on_save.connect()
            on_save.changes.clear()
            new_client.delete()
            new.delete()
            last, last_client = self.create_shop(application.title)
            on_save.sync_changes()
        self.assertEqual(self.admin.get(f'/clients/{last_client.uuid}')['clientId'], client.keycloak_client_id)
        self.assertEqual(self.get_token_roles(last_client), ['Admin'])

    def test_swapped_titles(self):
        shops = [self.create_shop(), self.create_shop()]
        for shop in shops:
            self.sync_shop(*shop)
        (a, a_client), (b, b_client) = shops
        titles = a.title, b.title
        Application.objects.filter(pk=a.pk).update(title='x')
        Application.objects.filter(pk=b.pk).update(title=titles[0])
        Application.objects.filter(pk=a.pk).update(title=titles[1])
        for application, _ in shops:
            application.refresh_from_db()
            sync_application(self.admin, application)
            # already now, before the clients are synced
            self.assertEqual([self.get_token_roles(client) for _, client in shops], [['Admin'], ['Admin']])
        slugs = [self.admin.get(f'/clients/{application.uuid}')['clientId'] for application, _ in shops]
        self.assertEqual(slugs, [title.lower().replace(' ', '-') for title in reversed(titles)])
        for shop in shops:
            self.assertEqual(self.sync_shop(*shop), [])

    def test_roles_if_the_client_can_not_be_synced(self):
        application, client = self.create_shop()
        self.sync_shop(application, client)
        client.post_logout_redirect_uris = 'https://*'
        client.save()
        application.title += ' new'
        application.save()
        sync_application(self.admin, application)
        self.assertEqual(self.get_token_roles(client), ['Admin'])
        # the same if it was missed before
        path = f'/clients/{client.uuid}'
        mapper = next(m for m in self.admin.get(path)['protocolMappers'] if m['name'] == 'roles')
        mapper['config']['usermodel.clientRoleMapping.clientId'] = 'old'
        self.admin.realm('PUT', f"{path}/protocol-mappers/models/{mapper['id']}", json=mapper)
        self.assertIsNone(self.get_token_roles(client))
        with self.assertRaises(ValueError):
            sync_client(self.admin, client)
        self.assertEqual(self.get_token_roles(client), ['Admin'])

    def test_lost_client_id(self):
        application, client = self.create_shop()
        self.sync_shop(application, client)
        client_id = client.keycloak_client_id
        application.title += ' new'
        application.save()
        Client.objects.filter(pk=client.pk).update(keycloak_client_id='')
        self.sync_shop(application, client)
        self.assertEqual(client.keycloak_client_id, client_id)

    def test_foreign_client_is_not_changed(self):
        application, client = self.create_shop()
        client.keycloak_client_id = f'foreign-{uuid4().hex[:8]}'
        client.save()
        sync_application(self.admin, application)
        path = '/clients/' + self.admin.realm('POST', '/clients', json={'clientId': client.keycloak_client_id}).headers['Location'].rsplit('/', 1)[1]
        before = self.admin.get(path)
        with self.assertRaises(KeycloakError):
            sync_client(self.admin, client)
        self.assertEqual(self.admin.get(path), before)

    def test_changed_username(self):
        self.sync(self.user)
        self.user.username = f'New-{uuid4().hex[:8]}'
        self.assertEqual(self.sync(self.user), ['user updated'])
        self.assertEqual(self.sync(self.user), [])
        self.back_to_sso(self.submit_password(self.open_login(), self.user))

    def test_deactivated_user_is_logged_out(self):
        self.sync(self.user)
        self.back_to_sso(self.submit_password(self.open_login(), self.user))
        self.user.is_active = False
        self.assertEqual(self.sync(self.user), ['user updated'])
        self.assertFalse(self.admin.get(f'/users/{self.user.uuid}')['enabled'])
        self.assertEqual(self.admin.get(f'/users/{self.user.uuid}/sessions'), [])

    def test_missing_users_and_clients_are_disabled(self):
        client = Client.objects.create(name='c', redirect_uris='http://localhost/cb')
        sync_client(self.admin, client)
        self.sync(self.user)
        other = self.create_user()
        self.sync(other)
        client_id, client_pk, user_id = client.keycloak_client_id, client.uuid, str(self.user.uuid)
        UserPhoneNumber.objects.create(user=self.user, phone_type='home', phone='+49 1', primary=True)
        self.assertEqual(self.sync(self.user), ['user updated'])
        center = Organisation.objects.create(name=uuid4().hex, association=Association.objects.create(name='a'))
        Membership.objects.create(user=self.user, organisation=center)
        sync_groups(self.admin, max_removed=100)
        self.sync(self.user)
        self.assertEqual(len(self.admin.get(f'/users/{user_id}/groups')), 1)
        client.delete()
        self.user.delete()
        # the realm also has the clients and users of the other tests, which do not exist any more
        self.assertIn(f'client {client_id} disabled, it does not exist in the SSO', sync.disable_missing_clients(self.admin))
        self.assertIn(user_id, ' '.join(sync.disable_missing_users(self.admin, max_removed=100)))
        deleted = self.admin.get(f'/users/{user_id}')
        self.assertEqual(deleted['attributes'], {'sso_managed': ['true']})
        self.assertFalse(any(deleted.get(name) for name in ('email', 'firstName', 'lastName')))
        self.assertEqual(self.admin.get(f'/users/{user_id}/groups'), [])
        self.assertEqual(sync.disable_missing_users(self.admin), [])
        self.assertFalse(self.admin.get(f'/clients/{client_pk}')['enabled'])
        self.assertFalse(self.admin.get(f'/users/{user_id}')['enabled'])
        self.assertTrue(self.admin.get(f'/users/{other.uuid}')['enabled'])
        self.assertTrue(self.admin.get('/clients', clientId='sso')[0]['enabled'])

    def test_centers(self):
        association = Association.objects.create(name='a')
        countries = [OrganisationCountry.objects.create(association=association, country=Country.objects.create(
            name=name, printable_name=name, iso2_code=code, iso3_code=code, continent='EU')) for name, code in (('Aland', 'XA'), ('Bland', 'XB'))]
        region = AdminRegion.objects.create(name='North', organisation_country=countries[0], slug='north')
        in_region = Organisation.objects.create(name='In / region', association=association, organisation_country=countries[0], admin_region=region)
        in_country = Organisation.objects.create(name='In country', association=association, organisation_country=countries[0])
        foreign = self.admin.realm('POST', '/groups', json={'name': uuid4().hex}).headers['Location'].rsplit('/', 1)[1]

        self.assertEqual(len(sync_groups(self.admin)), 5)
        self.assertEqual(sync_groups(self.admin), [])

        Membership.objects.create(user=self.user, organisation=in_region, primary=True)
        self.assertIn('center added: In / region', self.sync(self.user))
        self.admin.realm('PUT', f'/users/{self.user.uuid}/groups/{foreign}')
        self.assertEqual(self.sync(self.user), [])

        # moving and renaming keeps the group and its members
        pk = Lookup(self.admin).groups[in_region.uuid.hex]['id']
        AdminRegion.objects.filter(pk=region.pk).update(organisation_country=countries[1])
        Organisation.objects.filter(pk=in_region.pk).update(name='New name')
        self.assertEqual(sorted(sync_groups(self.admin)), ['group In / region renamed to New name', 'group North moved'])
        group = Lookup(self.admin).groups[in_region.uuid.hex]
        self.assertEqual((group['id'], group['name']), (pk, 'New name'))
        self.assertEqual(self.sync(self.user), [])

        Membership.objects.filter(user=self.user).update(organisation=in_country)
        self.assertEqual(self.sync(self.user), ['center added: In country', 'center removed: New name'])
        # the region is gone, its center is moved and not deleted with it
        AdminRegion.objects.filter(pk=region.pk).update(is_active=False)
        self.assertEqual(sorted(sync_groups(self.admin)), ['group New name moved', 'group North removed'])
        self.assertEqual(Lookup(self.admin).groups[in_region.uuid.hex]['id'], pk)
        ids = {g['id'] for g in self.admin.get(f'/users/{self.user.uuid}/groups')}
        self.assertIn(foreign, ids)

        Organisation.objects.all().delete()
        with self.assertRaises(KeycloakError):
            sync_groups(self.admin, max_removed=1)
        sync_groups(self.admin, max_removed=2)

    def test_countries_at_the_top_level(self):
        self.addCleanup(self.remove_groups)
        association = Association.objects.create(name='a')
        country = OrganisationCountry.objects.create(association=association, country=Country.objects.create(
            name='Cland', printable_name='Cland', iso2_code='XC', iso3_code='XC', continent='EU'))
        center = Organisation.objects.create(name=uuid4().hex, association=association, organisation_country=country)
        Membership.objects.create(user=self.user, organisation=center, primary=True)
        sync_groups(self.admin, max_removed=100)
        self.sync(self.user)
        before = Lookup(self.admin).groups
        self.assertIsNone(before[country.uuid.hex]['parent'])

        # A country below another group moves to the top level with its centers and their members.
        name = uuid4().hex
        foreign = self.admin.realm('POST', '/groups', json={'name': name}).headers['Location'].rsplit('/', 1)[1]
        self.addCleanup(self.admin.realm, 'DELETE', f'/groups/{foreign}')
        self.admin.realm('POST', f'/groups/{foreign}/children', json={'id': before[country.uuid.hex]['id'], 'name': 'Cland'})
        self.assertEqual(Lookup(self.admin).groups[country.uuid.hex]['parent'], foreign)
        self.assertEqual(sync_groups(self.admin), ['group Cland moved'])
        self.assertEqual(Lookup(self.admin).groups, before)
        self.assertEqual([g['path'] for g in self.admin.get(f'/users/{self.user.uuid}/groups')], [f'/Cland/{center.name}'])
        self.assertEqual(self.admin.get(f'/groups/{foreign}')['name'], name)

        # The name of a group that does not come from the SSO: a warning, and that group stays as it is.
        Country.objects.filter(pk=country.country_id).update(name=name, printable_name=name)
        changes = sync_groups(self.admin)
        self.assertEqual(len(changes), 1, changes)
        self.assertTrue(changes[0].startswith(f'WARNING group {name}'), changes)
        self.assertEqual(Lookup(self.admin).groups, before)

    def test_centers_with_the_same_name(self):
        """Keycloak refuses two groups with the same name below the same parent."""
        association = Association.objects.create(name='a')
        country = OrganisationCountry.objects.create(association=association, country=Country.objects.create(
            name='Aland', printable_name='Aland', iso2_code='XA', iso3_code='XA', continent='EU'))
        regions = [AdminRegion.objects.create(name=name, organisation_country=country, slug=name) for name in ('North', 'South')]

        def create(region):
            return Organisation.objects.create(name='Same', association=association, organisation_country=country, admin_region=region)

        def names():
            groups = Lookup(self.admin).groups
            return [groups[o.uuid.hex]['name'] if o.uuid.hex in groups else None for o in (first, second, other)]

        def suffixed(organisation):
            return f'Same ({organisation.uuid.hex[:8]})'

        def sync():
            changes = sync_groups(self.admin)
            self.assertFalse([change for change in changes if change.startswith('WARNING')])
            self.assertEqual(sync_groups(self.admin), [])

        first, other = create(regions[0]), create(regions[1])
        second = Organisation(uuid=uuid4())
        sync()
        self.assertEqual(names(), ['Same', None, 'Same'])  # different parents
        ids = {uuid: group['id'] for uuid, group in Lookup(self.admin).groups.items()}

        second = create(regions[0])
        sync()
        self.assertEqual(names(), [suffixed(first), suffixed(second), 'Same'])

        # each of the two moves to the other region, where the name exists as well
        for organisation, expected in ((first, [suffixed(first), 'Same', suffixed(other)]),
                                       (second, [suffixed(first), suffixed(second), suffixed(other)])):
            Organisation.objects.filter(pk=organisation.pk).update(admin_region=regions[1])
            sync()
            self.assertEqual(names(), expected)
        Organisation.objects.filter(pk=first.pk).update(admin_region=regions[0])
        sync()
        self.assertEqual(names(), ['Same', suffixed(second), suffixed(other)])

        # the remaining one gets the plain name again, although the old group is removed after that
        Organisation.objects.filter(pk=second.pk).update(is_active=False)
        sync()
        self.assertEqual(names(), ['Same', None, 'Same'])
        groups = Lookup(self.admin).groups
        self.assertEqual([groups[o.uuid.hex]['id'] for o in (first, other)], [ids[o.uuid.hex] for o in (first, other)])

        # deleted and created again
        first.delete()
        first = create(regions[0])
        sync()
        self.assertEqual(names(), ['Same', None, 'Same'])

    @override_settings(SSO_KEYCLOAK_SYNC=True)
    def test_changes_are_synced_after_the_request(self):
        on_save.connect()
        application = Application.objects.create(title=uuid4().hex)
        application_role = ApplicationRole.objects.create(application=application, role=Role.objects.create(name=uuid4().hex))
        client = Client.objects.create(name='c', application=application, redirect_uris='http://localhost/cb')
        self.user.role_profiles.add(self.create_role_profile(application_role))
        on_save.sync_changes()
        self.assertEqual(self.get_roles(), {application_role.role.name})
        self.assertEqual(self.admin.get(f'/clients/{client.uuid}')['name'], 'c')
        self.assertEqual(self.sync(self.user), [])

        client.name = 'new'
        client.save()
        self.client.get(reverse('home'))  # request_started forgets, what was changed outside of a request
        self.assertEqual(self.admin.get(f'/clients/{client.uuid}')['name'], 'c')

        application.is_active = False
        application.save()
        client.save()
        on_save.sync_changes()
        self.assertFalse(self.admin.get(f'/clients/{client.uuid}')['enabled'])

        with self.settings(SSO_KEYCLOAK_URL='http://127.0.0.1:1'), self.assertLogs('sso.keycloak.on_save', 'ERROR'):
            client.save()
            on_save.sync_changes()

    def test_sync_does_not_reset_the_password(self):
        self.sync(self.user)
        before = self.admin.get(f'/users/{self.user.uuid}/credentials')
        self.user.last_name = 'New'
        self.assertEqual(self.sync(self.user), ['user updated'])
        self.assertEqual(self.admin.get(f'/users/{self.user.uuid}/credentials'), before)

    def test_sync_leaves_foreign_users(self):
        self.admin.realm('POST', '/partialImport', json={'ifResourceExists': 'FAIL', 'users': [
            {'id': str(self.user.uuid), 'username': 'foreign', 'enabled': True}]})
        with self.assertRaises(KeycloakError):
            self.sync(self.user)

    def test_sync_command(self):
        application = Application.objects.create(title=uuid4().hex)
        ApplicationRole.objects.create(application=application, role=Role.objects.create(name=uuid4().hex))
        out = StringIO()
        call_command('keycloak_sync', username=[self.user.username], stdout=out)
        self.assertIn('user created with 1 credentials', out.getvalue())
        out = StringIO()
        call_command('keycloak_sync', username=[self.user.username], stdout=out)
        self.assertNotIn("'changed': 1", out.getvalue().replace("'unchanged'", ''))

    def test_service_account_with_roles_of_a_later_application(self):
        client = self.create_shop()[1]
        later = self.create_shop()[0]
        client.user.application_roles.add(later.applicationrole_set.get())
        out = StringIO()
        # raises CommandError if there are warnings
        call_command('keycloak_sync', username=[self.user.username], max_removed=100, stdout=out)
        self.assertIn("'warnings': 0", out.getvalue())
        account = self.admin.get(f'/clients/{client.uuid}/service-account-user')
        roles = self.admin.get(f"/users/{account['id']}/role-mappings")['clientMappings']
        self.assertIn(str(later.uuid), [mapping['id'] for mapping in roles.values()])

    def test_client_gets_roles_and_id(self):
        """A migrated client: roles as a list, sub is the UUID of the SSO with dashes."""
        application = Application.objects.create(title=uuid4().hex)
        client = Client.objects.create(name='c', application=application, redirect_uris='http://localhost/cb')
        application_role = ApplicationRole.objects.create(application=application, role=Role.objects.create(name=uuid4().hex))
        # the role is on the application, a second client gets it as well
        sync_application(self.admin, application)
        sync_client(self.admin, Client.objects.create(name='other', application=application, redirect_uris='http://localhost/other'))
        sync_client(self.admin, client)
        self.assertEqual(sync_client(self.admin, client), [])
        self.user.application_roles.add(application_role)
        self.sync(self.user)

        params = {'client_id': client.keycloak_client_id, 'response_type': 'code', 'scope': 'openid', 'redirect_uri': 'http://localhost/cb'}
        page = self.browser.get(f"{endpoint('auth')}?{urlencode(params)}")
        response = self.submit_password(page, self.user)
        code = parse_qs(urlsplit(response.headers['Location']).query)['code'][0]
        tokens = _send('POST', endpoint('token'), data={
            'grant_type': 'authorization_code', 'code': code, 'redirect_uri': 'http://localhost/cb',
            'client_id': client.keycloak_client_id, 'client_secret': client.client_secret}).json()
        claims = jwt.decode(tokens['id_token'], options={'verify_signature': False})
        self.assertEqual(claims['roles'], [application_role.role.name])
        self.assertEqual(claims['sub'], str(self.user.uuid))

    def get_access_token(self, client, scope):
        """Login of self.user at an application that uses Keycloak"""
        params = {'client_id': client.keycloak_client_id, 'response_type': 'code', 'scope': scope, 'redirect_uri': 'http://localhost/cb'}
        page = self.browser.get(f"{endpoint('auth')}?{urlencode(params)}", allow_redirects=False)
        response = self.submit_password(page, self.user) if page.status_code == 200 else page
        code = parse_qs(urlsplit(response.headers['Location']).query)['code'][0]
        return _send('POST', endpoint('token'), data={
            'grant_type': 'authorization_code', 'code': code, 'redirect_uri': 'http://localhost/cb',
            'client_id': client.keycloak_client_id, 'client_secret': client.client_secret}).json()

    def test_api_with_token_of_keycloak(self):
        client = Client.objects.create(name=uuid4().hex, type='web', redirect_uris='http://localhost/cb', scopes='openid profile role picture')
        sync_client(self.admin, client)
        self.sync(self.user)
        url = reverse('api:v2_picture_me')
        image = BytesIO()
        Image.new('RGB', (300, 300)).save(image, 'PNG')

        def upload(token):
            return SSOClient().post(url, image.getvalue(), content_type='image/png', headers={'Authorization': f'Bearer {token}'})

        tokens = self.get_access_token(client, 'openid picture')
        self.assertEqual(upload(tokens['access_token']).status_code, 201)
        self.user.refresh_from_db()
        self.assertTrue(self.user.picture)
        self.assertNotEqual(upload(tokens['id_token']).status_code, 201)
        # the token has to be for the API, and for the picture
        for scope, status_code in (('openid profile', 401), ('openid role', 200)):
            token = self.get_access_token(client, scope)['access_token']
            self.assertNotEqual(upload(token).status_code, 201)
            response = SSOClient().get(url, headers={'Authorization': f'Bearer {token}'})
            self.assertEqual(response.status_code, status_code, scope)

    def test_api_with_service_account(self):
        application, client = self.create_shop(scopes='openid users')
        client.user.user_permissions.add(Permission.objects.get(codename='read_user'))
        self.sync_shop(application, client)
        token = _send('POST', endpoint('token'), data={
            'grant_type': 'client_credentials', 'scope': 'users', 'client_id': client.keycloak_client_id,
            'client_secret': client.client_secret}).json()['access_token']
        response = SSOClient().get(reverse('api:v2_users'), headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.wsgi_request.user, client.user)

    def test_service_client_reads_users_with_scim(self):
        association = Association.objects.create(name='a')
        center, other_center = (Organisation.objects.create(name=uuid4().hex, association=association) for _ in range(2))
        users = [self.create_user() for _ in range(4)]
        users[2].is_active = False
        users[2].save()
        for user, organisation in zip(users, (center, other_center, center)):
            Membership.objects.create(user=user, organisation=organisation)
        sync_groups(self.admin, max_removed=100)
        for user in users:
            self.sync(user)
        application, client = self.create_shop(scopes='openid users')
        self.sync_shop(application, client)

        def sync_reader():
            fresh = Client.objects.get(pk=client.pk)  # the permissions of a user are cached
            changes = sync_client(self.admin, fresh) + sync_user_reader(self.admin, fresh, Lookup(self.admin))
            self.assertEqual(sync_client(self.admin, fresh) + sync_user_reader(self.admin, fresh, Lookup(self.admin)), [])
            return changes

        def scim(path):
            token = _send('POST', endpoint('token'), data={
                'grant_type': 'client_credentials', 'client_id': client.keycloak_client_id, 'client_secret': client.client_secret}).json()['access_token']
            return requests.get(f'{realm_url()}/scim/v2/{path}', headers={'Authorization': f'Bearer {token}'})

        def found():
            return {user['id'] for user in scim('Users').json()['Resources']} & {str(user.uuid) for user in users}

        # no permission in the SSO
        self.assertEqual(sync_reader(), [])
        self.assertEqual(scim('Users').status_code, 401)

        # the users of one center
        client.user.user_permissions.add(Permission.objects.get(codename='read_user'))
        Membership.objects.create(user=client.user, organisation=center)
        self.assertEqual(sync_reader(), ['default scopes: acr basic membership scim service_account', 'may read users: query-users',
                                         'may read the users of 1 centers'])
        self.assertEqual(found(), {str(users[0].uuid), str(users[2].uuid)})
        self.assertEqual(scim(f'Users/{users[1].uuid}').status_code, 403)
        user = next(user for user in scim('Users?attributes=userName,name,emails,active,groups').json()['Resources'] if user['id'] == str(users[0].uuid))
        self.assertEqual((user['userName'], user['active'], user['name']['givenName'], user['emails'][0]['value']),
                         (users[0].username.lower(), True, 'Ä', str(users[0].primary_email()).lower()))
        self.assertEqual([group['value'] for group in user['groups']], [str(center.uuid)])
        self.assertIn('"isCenter":"false"', scim(f'Users/{users[0].uuid}').text)

        # another center
        Membership.objects.filter(user=client.user).update(organisation=other_center)
        self.assertEqual(sync_reader(), ['may read the users of 1 centers'])
        self.assertEqual(found(), {str(users[1].uuid)})

        # a new service account, because the type was changed and changed back
        Client.objects.filter(pk=client.pk).update(type='web')
        sync_client(self.admin, Client.objects.get(pk=client.pk))
        Client.objects.filter(pk=client.pk).update(type='service')
        self.assertIn('permission for the centers moved to the new service account', sync_reader())
        self.assertEqual(found(), {str(users[1].uuid)})

        # a new center below the country of the client, without a change of the client
        country = OrganisationCountry.objects.create(association=association, country=Country.objects.create(
            name='R', printable_name='R', iso2_code='XR', iso3_code='XR', continent='EU'))
        client.user.admin_organisation_countries.add(country)
        self.assertEqual(sync_reader(), [])
        Organisation.objects.filter(pk=center.pk).update(organisation_country=country)
        on_save.changes.clear()
        on_save.group_changed()
        with self.settings(SSO_KEYCLOAK_SYNC=True):
            on_save.sync_changes()
        self.assertEqual(found(), {str(user.uuid) for user in users[:3]})

        # all users
        client.user.user_permissions.add(Permission.objects.get(codename='access_all_users'))
        self.assertEqual(sync_reader(), ['may read users: query-users view-users', 'may not read the users of single centers any more'])
        self.assertEqual(scim(f'Users/{users[3].uuid}').status_code, 200)

        # not any more
        client.user.user_permissions.clear()
        self.assertEqual(sync_reader(), ['default scopes: acr basic membership service_account', 'may read users: no'])
        self.assertEqual(scim('Users').status_code, 401)

    def test_missing_scope_does_not_stop_the_rest(self):
        application, client = self.create_shop(scopes='openid profile users')
        sync_application(self.admin, application)
        with patch('sso.keycloak.sync.OPTIONAL_SCOPES', {'profile', 'users', 'unknown'}):
            client.scopes += ' unknown'
            with self.assertRaisesMessage(KeycloakError, 'missing in the realm: unknown'):
                sync_client(self.admin, client)
        client.scopes = 'openid profile users'
        self.assertEqual(sync_client(self.admin, client), [])

    def test_client_settings(self):
        application = Application.objects.create(title=uuid4().hex)
        sync_application(self.admin, application)
        client = Client.objects.create(name='c', application=application, redirect_uris='http://localhost/cb http://localhost/cb',
                                       scopes='openid profile picture offline_access')
        sync_client(self.admin, client)
        path = f"/clients/{self.admin.get(f'/clients/{client.uuid}')['id']}"

        def scopes(kind):
            return {scope['name'] for scope in self.admin.get(f'{path}/{kind}-client-scopes')}

        self.assertEqual(scopes('default'), {'basic', 'acr', 'membership'})
        self.assertEqual(scopes('optional'), {'profile', 'offline_access', 'picture'})

        # a new client id and other settings don't create a second client
        client.keycloak_client_id, client.scopes, client.type = f'new-{uuid4().hex}', 'openid email', 'native'
        self.assertEqual(sync_client(self.admin, client), ['client updated', 'optional scopes: email'])
        self.assertEqual(sync_client(self.admin, client), [])
        self.assertEqual(self.admin.get(path)['clientId'], client.keycloak_client_id)
        self.assertTrue(self.admin.get(path)['publicClient'])

        # the link in the account console follows the address of the application
        for url in ('https://shop.example.com/?a=b', ''):
            application.url = url
            self.assertEqual(sync_client(self.admin, client), ['client updated'])
            self.assertEqual(sync_client(self.admin, client), [])
            self.assertEqual(self.admin.get(path).get('baseUrl') or '', url)
        client.application = None
        self.assertEqual(sync_client(self.admin, client), ['claim roles updated'])

        client.post_logout_redirect_uris = 'http://localhost/ http://localhost/#/login'
        self.assertEqual(sync_client(self.admin, client), [
            'client updated', 'post logout redirect uris with # left out, Keycloak does not support them'])
        self.assertEqual(sync_client(self.admin, client), [])
        self.assertEqual(self.admin.get(path)['attributes']['post.logout.redirect.uris'], 'http://localhost/')

        client.post_logout_redirect_uris = ''
        client.redirect_uris = 'com.example.app:// com.example.app:/ com.example.app://callback'
        self.assertEqual(sync_client(self.admin, client), [
            'client updated', 'com.example.app:// left out, Keycloak does not support an address that is only a scheme'])
        self.assertEqual(sync_client(self.admin, client), [])
        self.assertEqual(set(self.admin.get(path)['redirectUris']), {'com.example.app:/', 'com.example.app://callback'})

        client.post_logout_redirect_uris = 'https://*'
        with self.assertRaises(ValueError):
            sync_client(self.admin, client)

        client.post_logout_redirect_uris, client.type = '', 'trusted'
        with self.assertRaises(ValueError):
            sync_client(self.admin, client)

    def test_browser_app_after_a_change_of_the_redirect_uri(self):
        """The browser may only call the token endpoint from the addresses of the current redirect uris."""
        def allowed_origin(origin):
            # The code is wrong, but the answer already shows if the browser may read it.
            response = requests.post(endpoint('token'), timeout=10, headers={'Origin': origin}, data={
                'grant_type': 'authorization_code', 'client_id': client.keycloak_client_id, 'code': 'x',
                'redirect_uri': f'{origin}/cb', 'code_verifier': 'x' * 43})
            return response.headers.get('Access-Control-Allow-Origin')

        client = Client.objects.create(name='c', type='javascript', redirect_uris='https://old.example.com/cb')
        sync_client(self.admin, client)
        self.assertEqual(allowed_origin('https://old.example.com'), 'https://old.example.com')
        self.assertIsNone(allowed_origin('https://new.example.com'))

        client.redirect_uris = 'https://new.example.com/cb'
        self.assertEqual(sync_client(self.admin, client), ['client updated'])
        self.assertEqual(sync_client(self.admin, client), [])
        self.assertEqual(allowed_origin('https://new.example.com'), 'https://new.example.com')
        self.assertIsNone(allowed_origin('https://old.example.com'))

    def test_service_client_gets_its_roles(self):
        application = Application.objects.create(title=uuid4().hex)
        application_role = ApplicationRole.objects.create(application=application, role=Role.objects.create(name=uuid4().hex))
        client = Client.objects.create(name='service', application=application, type='service')
        client.ensure_service_user_exists()
        client.user.application_roles.add(application_role)
        sync_application(self.admin, application)
        self.assertIn(f'roles added: {application_role.role.name}', sync_client(self.admin, client))
        self.assertEqual(sync_client(self.admin, client), [])
        token = _send('POST', endpoint('token'), data={'grant_type': 'client_credentials', 'client_id': client.keycloak_client_id,
                                                       'client_secret': client.client_secret}).json()['access_token']
        self.assertEqual(jwt.decode(token, options={'verify_signature': False})['roles'], [application_role.role.name])
