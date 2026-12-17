from django.contrib.auth import get_user_model
from sso.oauth2.models import Client
from sso.oauth2.tests import OAuth2BaseTestCase


class PasswordGrantTests(OAuth2BaseTestCase):
    def setUp(self):
        super().setUp()
        client = Client.objects.get(uuid=self._client_id)
        client.type = 'trusted'  # the client type for the password grant
        client.save()
        self.token_data = {
            'grant_type': 'password', 'client_id': self._client_id, 'client_secret': 'geheim',
            'username': 'GunnarScherf', 'password': 'gsf', 'scope': 'openid'}

    def test_active_user(self):
        response = self.token_request(self.token_data)
        self.assertEqual(response.status_code, 200)
        self.assertIn('access_token', response.json())

    def test_wrong_password(self):
        self.token_data['password'] = 'wrong'
        response = self.token_request(self.token_data)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'invalid_grant')

    def test_deactivated_user(self):
        # a deactivated user gets no token, the answer is the same as for a wrong password
        get_user_model().objects.filter(username='GunnarScherf').update(is_active=False)
        response = self.token_request(self.token_data)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'invalid_grant')
        self.assertNotIn('access_token', response.json())
