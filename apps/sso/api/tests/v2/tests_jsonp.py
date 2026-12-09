import json

from django.urls import reverse
from sso.oauth2.tests import OAuth2BaseTestCase


class JsonpTests(OAuth2BaseTestCase):
    """
    The global navigation of the themes loads the navigation of the user with a jsonp script tag. Because
    of X-Content-Type-Options: nosniff the browser runs it only if the content type is a javascript one.
    """
    def get_navigation(self, **params):
        return self.client.get(reverse('api:v2_navigation_me'), params)

    def assertJsonpResponse(self, response, callback):
        self.assertEqual(200, response.status_code)
        self.assertEqual('application/javascript; charset=utf-8', response.headers['Content-Type'])
        self.assertEqual('nosniff', response.headers['X-Content-Type-Options'])
        content = response.content.decode()
        self.assertTrue(content.startswith(callback + '(') and content.endswith(')'))
        return json.loads(content[len(callback) + 1:-1])

    def test_navigation_of_a_logged_in_user(self):
        self.client.login(username='GlobalAdmin', password='secret007')

        data = self.assertJsonpResponse(self.get_navigation(callback='user_apps'), 'user_apps')

        self.assertIn('apps', data)

    def test_not_authorized_error_as_jsonp(self):
        data = self.assertJsonpResponse(self.get_navigation(callback='user_apps'), 'user_apps')

        self.assertEqual('not_authorized', data['error'])
        self.assertEqual(401, data['code'])

    def test_dotted_callback_as_jquery_generates(self):
        self.assertJsonpResponse(self.get_navigation(callback='jQuery36001_1701.cb$'), 'jQuery36001_1701.cb$')

    def test_without_callback_json(self):
        response = self.get_navigation()

        self.assertEqual(401, response.status_code)
        self.assertTrue(response.headers['Content-Type'].startswith('application/json'))

    def test_callback_that_is_no_identifier_is_ignored(self):
        for callback in ['alert(1);user_apps', 'user_apps//', '1abc', 'a..b', 'userÄpps', '']:
            with self.subTest(callback=callback):
                response = self.get_navigation(callback=callback)

                self.assertEqual(401, response.status_code)
                self.assertTrue(response.headers['Content-Type'].startswith('application/json'))
                self.assertEqual('not_authorized', response.json()['error'])
