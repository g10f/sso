import base64

import jwt

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from sso.oauth2.models import Client
from sso.oauth2.tests import OAuth2BaseTestCase


def basic(value):
    return 'Basic ' + base64.b64encode(value).decode()


class MalformedInputTests(OAuth2BaseTestCase):
    """
    Malformed input from the request is a client error (or is ignored), not a server error.
    The test client raises unhandled exceptions of a view, so a request that returns at all did not end as HTTP 500.
    """
    malformed_authorization_headers = [
        'Bearer abc',
        'Basic %%%',  # no base64
        basic(b'abc'),  # no colon
        basic(b'\xff\xfe:x'),  # no UTF-8
        basic(b'ec1e39cbe3e746c787b770ace4165d13:wrong:secret'),
    ]

    def test_authorize_with_malformed_claims(self):
        self.client.login(username='GunnarScherf', password='gsf')
        for claims in ['x', '[]', '{"id_token": null}', '{"id_token": {"acr": []}}', '"text"', '1']:
            response = self.client.get(reverse('oauth2:authorize'), {
                'claims': claims, 'client_id': self._client_id, 'response_type': 'code', 'scope': 'openid',
                'redirect_uri': 'http://localhost', 'state': self._state})
            # oauthlib refuses claims that are no JSON object with an error for the client, other structures
            # are ignored: both are redirects to the client
            self.assertEqual(response.status_code, 302, claims)
            self.assertTrue(response['Location'].startswith('http://localhost?'), claims)

    def test_token_endpoint_with_malformed_authorization_header(self):
        for grant_type in ['refresh_token', 'authorization_code', 'client_credentials', 'password']:
            for authorization in self.malformed_authorization_headers:
                data = {'grant_type': grant_type, 'refresh_token': 'x', 'code': 'x', 'redirect_uri': 'http://localhost',
                        'username': 'x', 'password': 'x'}
                response = self.client.post(reverse('oauth2:token'), data, HTTP_AUTHORIZATION=authorization)
                self.assertIn(response.status_code, [400, 401], (grant_type, authorization))
                self.assertIn('error', response.json(), (grant_type, authorization))

    def test_revoke_and_introspect_with_malformed_authorization_header(self):
        for url_name in ['oauth2:revoke', 'oauth2:introspect']:
            for authorization in self.malformed_authorization_headers:
                response = self.client.post(reverse(url_name), {'token': 'x'}, HTTP_AUTHORIZATION=authorization)
                self.assertIn(response.status_code, [400, 401], (url_name, authorization))

    def test_credentials_in_body_with_bearer_header(self):
        # an Authorization header without client credentials does not replace the credentials of the body.
        # The header is read for the grants client_credentials, password and refresh_token.
        client = Client.objects.get(uuid=self._client_id)
        client.type = 'service'  # the client type for the client_credentials grant
        client.user = get_user_model().objects.get(username='GunnarScherf')
        client.save()

        data = {'grant_type': 'client_credentials', 'client_id': self._client_id, 'client_secret': 'geheim'}
        response = self.client.post(reverse('oauth2:token'), data, HTTP_AUTHORIZATION='Bearer abc')
        self.assertEqual(response.status_code, 200)
        self.assertIn('access_token', response.json())

        data['client_secret'] = 'wrong'
        response = self.client.post(reverse('oauth2:token'), data, HTTP_AUTHORIZATION='Bearer abc')
        self.assertEqual(response.status_code, 401)

    def test_client_secret_with_colon(self):
        # only the first colon of the Basic credentials separates client_id and client_secret (RFC 7617)
        client = Client.objects.get(uuid=self._client_id)
        client.client_secret = 'ge:heim:'
        client.type = 'service'  # the client type for the client_credentials grant
        client.user = get_user_model().objects.get(username='GunnarScherf')
        client.save()

        authorization = basic(b'%s:ge:heim:' % self._client_id.encode())
        response = self.client.post(reverse('oauth2:token'), {'grant_type': 'client_credentials'}, HTTP_AUTHORIZATION=authorization)
        self.assertEqual(response.status_code, 200)
        self.assertIn('access_token', response.json())

        authorization = basic(b'%s:ge:heim' % self._client_id.encode())
        response = self.client.post(reverse('oauth2:token'), {'grant_type': 'client_credentials'}, HTTP_AUTHORIZATION=authorization)
        self.assertEqual(response.status_code, 401)

    def test_token_with_kid_that_is_no_uuid(self):
        for kid in ['x', '', 'a' * 500, "' OR 1=1 --"]:
            token = jwt.encode({'sub': 'x'}, 'secret' * 8, algorithm='HS256', headers={'kid': kid})

            # as access token
            response = self.client.get(reverse('api:v2_users_me'), HTTP_AUTHORIZATION=f'Bearer {token}')
            self.assertEqual(response.status_code, 401, kid)
            response = self.client.get(reverse('oauth2:userinfo'), HTTP_AUTHORIZATION=f'Bearer {token}')
            self.assertEqual(response.status_code, 401, kid)

            # as session cookie: treated like no session
            self.client.cookies[settings.SESSION_COOKIE_NAME] = token
            response = self.client.get(reverse('auth:login'))
            self.assertEqual(response.status_code, 200, kid)
            del self.client.cookies[settings.SESSION_COOKIE_NAME]
