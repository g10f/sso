import datetime
import hmac
import struct
import time
from base64 import b32decode
from binascii import hexlify
from unittest import mock
from urllib.parse import urlencode, urlsplit, parse_qs

from django.contrib.auth import get_user_model
from django.core import signing
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from sso.auth.forms.profile import TOTPDeviceForm
from sso.auth.models import Profile, TOTPDevice, U2FDevice
from sso.auth.utils import get_qrcode_data_url, random_hex
from sso.auth.views import SALT


class TokenViewSignatureTests(TestCase):
    """Regression tests for sso.auth.views.TokenView.dispatch.

    An invalid signed ``user_data`` token must not raise an unhandled
    exception (HTTP 500 + admin email); the user is sent back to the login
    page instead.
    """

    def _token_url(self, user_data, device_id=1):
        return reverse('auth:token', kwargs={'device_id': device_id, 'user_data': user_data})

    def test_tampered_token_redirects_to_login(self):
        # a syntactically plausible but tampered token raises signing.BadSignature
        tampered = ('eyJ1c2VyX2lkIjozLCJiYWNrZW5kIjoic3NvLmF1dGguYmFja2VuZHMuRW1h'
                    'aWxCYWNrZW5kIiwiZXhwaXJ5IjowfQ:1xDQtH:tampered-signature-value')
        response = self.client.get(self._token_url(tampered))
        self.assertNotEqual(response.status_code, 500)
        self.assertEqual(response.status_code, 302)

    def test_valid_signature_unknown_user_redirects_to_login(self):
        # a correctly signed token for a user that does not exist raises
        # User.DoesNotExist (ObjectDoesNotExist)
        user_data = signing.dumps(
            {'user_id': 999999, 'backend': 'sso.auth.backends.EmailBackend', 'expiry': 0},
            salt=SALT)
        response = self.client.get(self._token_url(user_data))
        self.assertNotEqual(response.status_code, 500)
        self.assertEqual(response.status_code, 302)


class LogoutIdTokenHintTests(TestCase):
    """Regression: an invalid id_token_hint on the logout endpoint must not
    raise an unhandled exception (HTTP 500 + admin email)."""

    def test_invalid_id_token_hint_does_not_error(self):
        response = self.client.get(reverse('auth:logout'), data={
            'post_logout_redirect_uri': 'https://example.com/after-logout',
            'id_token_hint': 'not-a-valid-jwt',
        })
        self.assertNotEqual(response.status_code, 500)


class U2FRegisterCompleteTests(TestCase):
    """Regression: a tampered WebAuthn registration state must raise a clean
    ValidationError instead of signing.BadSignature bubbling up to an HTTP 500.
    AddU2FView.form_valid catches ValidationError and re-renders the form."""

    def test_tampered_state_raises_validation_error(self):
        from django.contrib.auth import get_user_model
        from django.core.exceptions import ValidationError
        user = get_user_model()(username='u2ftest')
        with self.assertRaises(ValidationError):
            U2FDevice.register_complete('dev', '{}', 'tampered-state', user)


class LoginCsrfFailureTests(TestCase):
    """A login form submitted twice: the first POST logs in and rotates the CSRF token, the second
    one carries the old token. sso.auth.views.csrf.csrf_failure sends the logged-in user on instead
    of showing a 403, and keeps the next parameter on the 403 page otherwise."""
    fixtures = ['roles.json', 'test_l10n_data.json', 'test_organisation_data.json', 'app_roles.json',
                'test_app_roles.json', 'test_user_data.json']
    next_url = '/accounts/me/?foo=bar'

    def setUp(self):
        from sso.test.client import SSOClient
        self.client = SSOClient(enforce_csrf_checks=True)
        self.login_url = '%s?%s' % (reverse('auth:login'), urlencode({'next': self.next_url}))

    def post_login(self, token, password='gsf'):
        return self.client.post(self.login_url, {
            'username': 'GunnarScherf', 'password': password, 'csrfmiddlewaretoken': token})

    def test_second_submit_after_login_continues(self):
        self.client.get(self.login_url)
        token = self.client.cookies['csrftoken'].value
        first = self.post_login(token)
        self.assertEqual(first.status_code, 302)
        self.assertNotEqual(self.client.cookies['csrftoken'].value, token)  # rotated by the login

        second = self.post_login(token)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(second['Location'], first['Location'])

    def test_failed_csrf_check_without_login_keeps_next(self):
        self.client.get(self.login_url)
        response = self.post_login('x' * 32)
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, 'CSRF verification failed', status_code=403)
        self.assertContains(response, 'href="%s"' % escape(self.login_url), status_code=403)

    def test_missing_cookie_is_explained(self):
        response = self.post_login('x' * 32)
        self.assertContains(response, 'requires a CSRF cookie', status_code=403)

    def test_logged_in_user_gets_403_outside_the_login(self):
        self.client.get(self.login_url)
        self.post_login(self.client.cookies['csrftoken'].value)
        response = self.client.post(reverse('accounts:profile'), {'csrfmiddlewaretoken': 'x' * 32})
        self.assertEqual(response.status_code, 403)

    def test_stale_login_form_of_an_older_session_gets_403(self):
        # e.g. a login form requested with prompt=login must not be skipped by an old session
        from sso.auth.views.csrf import DOUBLE_SUBMIT_MAX_SECONDS
        self.client.get(self.login_url)
        token = self.client.cookies['csrftoken'].value
        self.post_login(token)
        later = time.time() + DOUBLE_SUBMIT_MAX_SECONDS + 1
        with mock.patch('sso.auth.views.csrf.time.time', return_value=later):
            response = self.post_login(token)
        self.assertEqual(response.status_code, 403)

    def test_login_form_is_submitted_once(self):
        response = self.client.get(self.login_url)
        self.assertContains(response, 'data-single-submit')
        self.assertContains(response, 'single_submit')



# TOTP tests
#
# pyotp 2.12 made counter_offset of TOTP.at() keyword-only; the positional call in
# TOTPDevice.verify_token then raised a TypeError on every login with an authenticator app (HTTP 500),
# and no test noticed. The tests below compute the codes with an implementation of RFC 6238 written
# out with the standard library, so they do not depend on pyotp: a changed signature or a changed
# behaviour of pyotp makes them fail, instead of pyotp agreeing with itself.

# Test vectors of RFC 6238, appendix B (HMAC-SHA1, 8 digits, 30 second step).
RFC6238_SECRET = b'12345678901234567890'
RFC6238_VECTORS = [
    (59, '94287082'),
    (1111111109, '07081804'),
    (1111111111, '14050471'),
    (1234567890, '89005924'),
    (2000000000, '69279037'),
    (20000000000, '65353130'),
]

# a fixed point in time for the tests, in the middle of a 30 second step
FIXED_TIME = 1_800_000_015


def rfc6238_code(key, for_time, step=30, digits=6, counter_offset=0):
    """The code an authenticator app shows for the binary key at the unix time for_time (RFC 6238)."""
    counter = int(for_time // step) + counter_offset
    mac = hmac.new(key, struct.pack('>Q', counter), 'sha1').digest()
    offset = mac[-1] & 0x0F
    code = struct.unpack('>I', mac[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(code % 10 ** digits).zfill(digits)


def patch_now(unix_time):
    """Freezes the time that TOTPDevice.verify_token uses."""
    fixed = datetime.datetime.fromtimestamp(unix_time, tz=datetime.UTC)
    return mock.patch('sso.auth.models.now', return_value=fixed)


class RFC6238ReferenceTests(SimpleTestCase):
    """The reference implementation used by the TOTP tests matches the RFC itself."""

    def test_rfc6238_vectors(self):
        for unix_time, expected in RFC6238_VECTORS:
            with self.subTest(time=unix_time):
                self.assertEqual(rfc6238_code(RFC6238_SECRET, unix_time, digits=8), expected)


@override_settings(SSO_TOTP_TOLERANCE=2)
class TOTPDeviceVerifyTokenTests(TestCase):
    """TOTPDevice.verify_token accepts the codes of an authenticator app and nothing else."""
    fixtures = ['roles.json', 'test_l10n_data.json', 'test_organisation_data.json', 'app_roles.json',
                'test_app_roles.json', 'test_user_data.json']

    def setUp(self):
        self.user = get_user_model().objects.get(username='GunnarScherf')

    def create_device(self, key=None, digits=6):
        # the key is stored hex-encoded, like the 2FA setup form does it (sso.auth.forms.profile)
        key = hexlify(key).decode() if key else random_hex(20).decode()
        return TOTPDevice.objects.create(user=self.user, key=key, digits=digits, confirmed=True)

    def code(self, device, counter_offset=0):
        return rfc6238_code(device.bin_key, FIXED_TIME, device.step, device.digits, counter_offset)

    @override_settings(SSO_TOTP_TOLERANCE=0)
    def test_rfc6238_vectors_are_accepted(self):
        # without tolerance, so only the exact time step matches (and t=59 has no negative steps)
        for unix_time, code in RFC6238_VECTORS:
            with self.subTest(time=unix_time):
                device = self.create_device(RFC6238_SECRET, digits=8)
                with patch_now(unix_time):
                    self.assertTrue(device.verify_token(code))

    def test_current_code_is_accepted(self):
        device = self.create_device()
        with patch_now(FIXED_TIME):
            self.assertTrue(device.verify_token(self.code(device)))

    def test_codes_within_the_tolerance_are_accepted(self):
        # the clock of the phone may be a little off, or the user typed the code shortly before it changed
        for counter_offset in [-2, -1, 1, 2]:
            with self.subTest(counter_offset=counter_offset):
                device = self.create_device()
                with patch_now(FIXED_TIME):
                    self.assertTrue(device.verify_token(self.code(device, counter_offset)))

    def test_codes_outside_the_tolerance_are_rejected(self):
        for counter_offset in [-3, 3, 10]:
            with self.subTest(counter_offset=counter_offset):
                device = self.create_device()
                with patch_now(FIXED_TIME):
                    self.assertFalse(device.verify_token(self.code(device, counter_offset)))

    def test_wrong_code_is_rejected(self):
        device = self.create_device()
        code = self.code(device)
        wrong_code = str((int(code) + 1) % 10 ** 6).zfill(6)
        with patch_now(FIXED_TIME):
            self.assertFalse(device.verify_token(wrong_code))

    def test_code_of_another_key_is_rejected(self):
        device = self.create_device()
        other_code = rfc6238_code(b'another secret key!!', FIXED_TIME)
        with patch_now(FIXED_TIME):
            self.assertFalse(device.verify_token(other_code))

    def test_non_numeric_code_is_rejected(self):
        # the form field only checks the length, so letters reach verify_token
        device = self.create_device()
        with patch_now(FIXED_TIME):
            self.assertFalse(device.verify_token('abcdef'))

    def test_code_can_not_be_used_twice(self):
        device = self.create_device()
        code = self.code(device)
        with patch_now(FIXED_TIME):
            self.assertTrue(device.verify_token(code))
            with self.assertRaises(ValidationError):
                device.verify_token(code)

    def test_older_code_after_a_newer_one_is_rejected(self):
        device = self.create_device()
        with patch_now(FIXED_TIME):
            self.assertTrue(device.verify_token(self.code(device)))
            with self.assertRaises(ValidationError):
                device.verify_token(self.code(device, counter_offset=-1))

    def test_verified_time_step_is_stored(self):
        device = self.create_device()
        with patch_now(FIXED_TIME):
            device.verify_token(self.code(device, counter_offset=1))
        device.refresh_from_db()
        self.assertEqual(device.last_t, FIXED_TIME // 30 + 1)


class TOTPSetupTests(TestCase):
    """Setting up an authenticator app: QR code, then the first code confirms the device."""
    fixtures = ['roles.json', 'test_l10n_data.json', 'test_organisation_data.json', 'app_roles.json',
                'test_app_roles.json', 'test_user_data.json']

    def setUp(self):
        self.user = get_user_model().objects.get(username='GunnarScherf')
        self.key = random_hex(20).decode()

    def otpauth_url_of_qr_code(self, form):
        # the QR code is an image; catch the URL that goes into it
        with mock.patch('sso.auth.utils.qrcode.make') as make:
            form.qr_code
        return make.call_args.args[0]

    @override_settings(SSO_USE_HTTPS=True)
    def test_qr_code_with_https_contains_the_logo(self):
        form = TOTPDeviceForm(self.user, 'SSO Test', initial={'key': self.key})
        # the base URL is computed from the settings at import time, so it is patched here
        with mock.patch('sso.auth.utils.get_base_url', return_value='https://sso.example.org'):
            params = parse_qs(urlsplit(self.otpauth_url_of_qr_code(form)).query)
        self.assertTrue(params['image'][0].startswith('https://'), params['image'])
        self.assertTrue(params['image'][0].endswith('.png'), params['image'])

    @override_settings(SSO_USE_HTTPS=False)
    def test_qr_code_contains_the_secret_for_the_authenticator_app(self):
        form = TOTPDeviceForm(self.user, 'SSO Test', initial={'key': self.key})
        url = urlsplit(self.otpauth_url_of_qr_code(form))
        params = parse_qs(url.query)

        self.assertEqual(url.scheme, 'otpauth')
        self.assertEqual(url.netloc, 'totp')
        self.assertIn('GunnarScherf', url.path)
        self.assertEqual(params['issuer'], ['SSO Test'])
        # the app derives its codes from this secret; it must be the stored key
        self.assertEqual(b32decode(params['secret'][0]), bytes.fromhex(self.key))
        # authenticator apps default to 6 digits and 30 seconds when the URL leaves them out
        self.assertEqual(params.get('digits', ['6']), ['6'])
        self.assertEqual(params.get('period', ['30']), ['30'])

    def test_first_code_confirms_the_device(self):
        code = rfc6238_code(bytes.fromhex(self.key), FIXED_TIME)
        form = TOTPDeviceForm(self.user, 'SSO Test', data={'key': self.key, 'token': code, 'name': 'Phone'})
        with patch_now(FIXED_TIME):
            self.assertTrue(form.is_valid(), form.errors)
        device = form.save()
        self.assertTrue(device.confirmed)
        self.assertEqual(device.key, self.key)

    def test_wrong_first_code_is_a_form_error(self):
        code = rfc6238_code(bytes.fromhex(self.key), FIXED_TIME + 300)
        form = TOTPDeviceForm(self.user, 'SSO Test', data={'key': self.key, 'token': code, 'name': 'Phone'})
        with patch_now(FIXED_TIME):
            self.assertFalse(form.is_valid())
        self.assertFalse(TOTPDevice.objects.filter(key=self.key).exists())


class TOTPLoginTests(TestCase):
    """The whole login of a user with an authenticator app: password, then the one-time code."""
    fixtures = ['roles.json', 'test_l10n_data.json', 'test_organisation_data.json', 'app_roles.json',
                'test_app_roles.json', 'test_user_data.json']
    next_url = '/accounts/me/'

    def setUp(self):
        from sso.test.client import SSOClient
        # the login is throttled per username, and the throttle counts in the cache
        cache.clear()
        self.client = SSOClient()
        user = get_user_model().objects.get(username='GunnarScherf')
        self.device = TOTPDevice.objects.create(user=user, key=random_hex(20).decode(), confirmed=True)
        Profile.objects.create(user=user, is_otp_enabled=True, default_device_id=TOTPDevice.device_id)

    def login_with_password(self):
        login_url = '%s?%s' % (reverse('auth:login'), urlencode({'next': self.next_url}))
        response = self.client.post(login_url, {'username': 'GunnarScherf', 'password': 'gsf'})
        self.assertEqual(response.status_code, 302)
        token_url = response['Location']
        self.assertIn('/token/%d/' % TOTPDevice.device_id, token_url)
        return token_url

    def test_login_with_the_current_code(self):
        token_url = self.login_with_password()
        code = rfc6238_code(self.device.bin_key, FIXED_TIME)
        with patch_now(FIXED_TIME):
            response = self.client.post(token_url, {'otp_token': code})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], self.next_url)
        self.assertEqual(self.client.get(self.next_url).status_code, 200)

    def test_wrong_code_shows_the_form_again(self):
        token_url = self.login_with_password()
        code = rfc6238_code(self.device.bin_key, FIXED_TIME + 300)
        with patch_now(FIXED_TIME):
            response = self.client.post(token_url, {'otp_token': code})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'One-time code does not match.')

    def test_letters_instead_of_a_code_show_the_form_again(self):
        token_url = self.login_with_password()
        response = self.client.post(token_url, {'otp_token': 'abcdef'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'One-time code does not match.')

    def post_wrong_codes(self, count):
        # Every password login creates a new token url, so a counter per url would start again with each login.
        # Two logins are enough to show that, more of them would run into the throttle of the login itself.
        statuses = []
        first_half = count // 2
        for codes_per_login in [first_half, count - first_half]:
            token_url = self.login_with_password()
            for i in range(codes_per_login):
                statuses.append(self.client.post(token_url, {'otp_token': 'abcdef'}).status_code)
        return statuses

    def test_too_many_wrong_codes_lock_the_second_factor_of_the_account(self):
        from sso.auth.views import MAX_FAILED_TOKEN_ATTEMPTS
        self.assertEqual(self.post_wrong_codes(MAX_FAILED_TOKEN_ATTEMPTS), [200] * MAX_FAILED_TOKEN_ATTEMPTS)
        # even with a new login the next code is not checked, and neither is a correct one
        token_url = self.login_with_password()
        self.assertEqual(self.client.post(token_url, {'otp_token': 'abcdef'}).status_code, 403)
        with patch_now(FIXED_TIME):
            response = self.client.post(token_url, {'otp_token': rfc6238_code(self.device.bin_key, FIXED_TIME)})
        self.assertEqual(response.status_code, 403)
        # the form itself is still shown
        self.assertEqual(self.client.get(token_url).status_code, 200)

    def test_lock_ends_when_the_time_window_is_over(self):
        from sso.auth.views import MAX_FAILED_TOKEN_ATTEMPTS
        self.post_wrong_codes(MAX_FAILED_TOKEN_ATTEMPTS)
        # the counter lives in the cache and expires there
        cache.clear()
        token_url = self.login_with_password()
        with patch_now(FIXED_TIME):
            response = self.client.post(token_url, {'otp_token': rfc6238_code(self.device.bin_key, FIXED_TIME)})
        self.assertEqual(response.status_code, 302)

    def test_a_few_wrong_codes_do_not_lock(self):
        self.post_wrong_codes(3)
        token_url = self.login_with_password()
        with patch_now(FIXED_TIME):
            response = self.client.post(token_url, {'otp_token': rfc6238_code(self.device.bin_key, FIXED_TIME)})
        self.assertEqual(response.status_code, 302)
