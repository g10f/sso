import sys
import time

from django.test import RequestFactory, SimpleTestCase, override_settings
from django.views.debug import get_default_exception_reporter_filter, get_exception_reporter_class

from sso.utils.exception_reporter import (
    CredentialsSafeExceptionReporter, CredentialsSafeExceptionReporterFilter, remove_credentials)

BROKER_URL_WITH_PASSWORD = 'amqps://broker-user:broker-password@broker.example.org/vhost'


@override_settings(DEBUG=False, CELERY_BROKER_URL=BROKER_URL_WITH_PASSWORD)
class CredentialsSafeExceptionReporterTest(SimpleTestCase):

    def setUp(self):
        self.filter = CredentialsSafeExceptionReporterFilter()
        self.request = RequestFactory().post('/oauth2/token/?code=the-get-code&state=the-state', {
            'grant_type': 'authorization_code',
            'client_id': 'the-client',
            'client_secret': 'the-client-secret',
            'code': 'the-code',
            'code_verifier': 'the-code-verifier',
            'status_code': '404',
        }, HTTP_REFERER='https://client.example.org/callback?code=the-referer-code')

    def error_mail_text(self, exception):
        try:
            raise exception
        except type(exception):
            reporter_class = get_exception_reporter_class(self.request)
            return reporter_class(self.request, *sys.exc_info()).get_traceback_text()

    def test_are_the_defaults(self):
        self.assertIsInstance(get_default_exception_reporter_filter(), CredentialsSafeExceptionReporterFilter)
        self.assertIs(get_exception_reporter_class(self.request), CredentialsSafeExceptionReporter)

    def test_removes_the_password_from_urls_in_settings(self):
        safe_settings = self.filter.get_safe_settings()
        self.assertNotIn('broker-password', safe_settings['CELERY_BROKER_URL'])
        self.assertIn('broker.example.org/vhost', safe_settings['CELERY_BROKER_URL'])

    def test_removes_the_password_from_urls_nested_in_settings(self):
        cleansed = self.filter.cleanse_setting('CACHES', {'default': {'LOCATION': ['redis://:pw@cache:6379/0']}})
        self.assertEqual(cleansed['default']['LOCATION'], ['redis://********************@cache:6379/0'])

    def test_hides_secret_post_parameters_only(self):
        post = self.filter.get_post_parameters(self.request)
        self.assertEqual(post['client_id'], 'the-client')
        self.assertEqual(post['grant_type'], 'authorization_code')
        self.assertEqual(post['status_code'], '404')
        for name in ('client_secret', 'code', 'code_verifier'):
            self.assertEqual(post[name], self.filter.cleansed_substitute)

    def test_hides_secret_query_parameters(self):
        self.assertEqual(remove_credentials('/cb/?state=s&code=c&session_state=x'),
                         '/cb/?state=s&code=********************&session_state=x')
        self.assertEqual(remove_credentials('a=1&access_token=t'), 'a=1&access_token=********************')
        self.assertEqual(remove_credentials('status_code=500&postcode=12345'), 'status_code=500&postcode=12345')
        self.assertEqual(remove_credentials('failed with refresh_token=RT123 and code=C1'),
                         'failed with refresh_token=******************** and code=********************')

    def test_error_mail_text_contains_no_secrets(self):
        text = self.error_mail_text(ValueError(f'cannot connect to {BROKER_URL_WITH_PASSWORD}'))
        for secret in ('broker-password', 'the-client-secret', 'the-code', 'the-get-code', 'the-referer-code'):
            self.assertFalse(secret in text, f'{secret} is in the error mail')
        # what helps to find the error is still there
        for visible in ('the-client', 'the-state', 'broker.example.org/vhost', '404'):
            self.assertTrue(visible in text, f'{visible} is missing in the error mail')

    def test_long_strings_are_cleaned_fast(self):
        # strings a regular expression could need quadratic time for
        start = time.monotonic()
        for value in ('a.' * 50000, 'a-' * 50000, 'x://' + 'a' * 100000, '&' * 100000, '&' + 'a' * 100000):
            remove_credentials(value)
        self.assertLess(time.monotonic() - start, 1)
