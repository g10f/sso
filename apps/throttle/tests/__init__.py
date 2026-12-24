from django import test
from django.core.cache import cache
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse
from throttle.utils import get_client_ip


@override_settings(ROOT_URLCONF='throttle.tests.urls')
class ThrottleTest(test.TestCase):
    """
    Throttle decorator test suite
    """
    urls = 'throttle.tests'

    def setUp(self):
        # the throttle counters live in the cache; isolate the tests
        cache.clear()

    def request(self, url, method='post', **kwargs):
        """
        The helper function that emulates HTTP request to
        Django views with given method
        """
        url = reverse(url)
        method = method.lower()
        return getattr(test.Client(), method)(url, **kwargs)

    def test_default(self):
        """
        Tests default usage
        """
        self.assertEqual(200, self.request('test_default').status_code)
        self.assertEqual(403, self.request('test_default').status_code)

    def test_method(self):
        """
        Tests that decorator applies to view for specified method and
        not applies for another
        """
        self.assertEqual(200, self.request('test_method', method='GET').status_code)
        self.assertEqual(403, self.request('test_method', method='GET').status_code)
        self.assertEqual(200, self.request('test_method', method='POST').status_code)

    def test_response(self):
        """
        Tests custom response decorator argument
        """
        self.assertEqual(200, self.request('test_response').status_code)
        self.assertEqual(401, self.request('test_response').status_code)
        self.assertEqual(True, b'Response' in self.request('test_response').content)

    def test_response_callable(self):
        """
        Tests custom response decorator argument
        """
        self.assertEqual(200, self.request('test_response_callable').status_code)
        self.assertEqual(401, self.request('test_response_callable').status_code)
        self.assertEqual(True, b'Request Response' in self.request('test_response_callable').content)

    def test_duration(self):
        """
        Tests custom duration
        """
        self.assertEqual(200, self.request('test_duration').status_code)
        self.assertEqual(200, self.request('test_duration').status_code)

    def test_query_string_does_not_bypass(self):
        """
        A different query string must not reset the throttle counter; the key
        is based on the path only.
        """
        url = reverse('test_default')
        self.assertEqual(200, test.Client().post(url + '?x=1').status_code)
        self.assertEqual(403, test.Client().post(url + '?x=2').status_code)

    def test_key_fields_separate_accounts(self):
        """
        With key_fields, different accounts (same IP) get their own counter, so
        users behind a shared IP do not throttle each other; case/whitespace
        variants of the same account still share the counter.
        """
        url = reverse('test_key_fields')
        c = test.Client()
        self.assertEqual(200, c.post(url, {'username': 'alice'}).status_code)
        self.assertEqual(403, c.post(url, {'username': 'alice'}).status_code)
        # different account from the same client is not affected
        self.assertEqual(200, c.post(url, {'username': 'bob'}).status_code)
        # case/whitespace variation must not reset alice's counter
        self.assertEqual(403, c.post(url, {'username': '  ALICE '}).status_code)

    @override_settings(SSO_THROTTLE_PROXY_COUNT=0)
    def test_spoofed_header_does_not_bypass(self):
        """
        A client that sends a different X-Forwarded-For with every request must
        not get a fresh counter. The proxy appends the real address.
        """
        first = self.request('test_default', HTTP_X_FORWARDED_FOR='1.1.1.1, 203.0.113.7')
        second = self.request('test_default', HTTP_X_FORWARDED_FOR='2.2.2.2, 203.0.113.7')
        self.assertEqual(200, first.status_code)
        self.assertEqual(403, second.status_code)

    @override_settings(SSO_THROTTLE_PROXY_DEBUG=True)
    def test_log_messages_do_not_contain_the_path(self):
        """
        The path can contain a login token, so only the view name is logged.
        """
        url = reverse('test_token', args=['secret-token'])
        with self.assertLogs('throttle.decorators', level='WARNING') as logs:
            self.assertEqual(200, test.Client().post(url).status_code)
            self.assertEqual(403, test.Client().post(url).status_code)
        output = '\n'.join(logs.output)
        self.assertIn('proxy-debug view=test_token', output)
        self.assertIn('throttling client: 127.0.0.1:test_token', output)
        self.assertNotIn('secret-token', output)


class ClientIPTest(SimpleTestCase):
    def client_ip(self, forwarded_for=None):
        headers = {'HTTP_X_FORWARDED_FOR': forwarded_for} if forwarded_for else {}
        return get_client_ip(RequestFactory().get('/', REMOTE_ADDR='10.0.0.1', **headers))

    @override_settings(SSO_THROTTLE_PROXY_COUNT=0)
    def test_single_proxy(self):
        self.assertEqual('203.0.113.7', self.client_ip('203.0.113.7'))

    @override_settings(SSO_THROTTLE_PROXY_COUNT=1)
    def test_two_proxies(self):
        self.assertEqual('203.0.113.7', self.client_ip('203.0.113.7, 10.0.0.2'))

    @override_settings(SSO_THROTTLE_PROXY_COUNT=0)
    def test_spoofed_header_falls_back_to_peer(self):
        self.assertEqual('10.0.0.1', self.client_ip('1.1.1.1, 203.0.113.7'))

    @override_settings(SSO_THROTTLE_PROXY_COUNT=0)
    def test_no_proxy(self):
        self.assertEqual('10.0.0.1', self.client_ip())


def index(request, **kwargs):
    """
    Test view function
    """
    return HttpResponse("Test view")
