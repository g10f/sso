import json

from django.contrib.auth import get_user_model
from django.urls import reverse
from sso.accounts.models import UserEmail
from sso.oauth2.tests import OAuth2BaseTestCase
from sso.test.client import SSOClient


class EmailVerifiedTests(OAuth2BaseTestCase):
    """
    email_verified can be set by an admin for another user (see ApiTests.test_user_list),
    but not by users for themselves
    """

    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.get(username='GunnarScherf')
        self.user_email = self.user.primary_email()
        self.user_email.confirmed = False
        self.user_email.save()
        self.data = json.dumps({'given_name': self.user.first_name, 'family_name': self.user.last_name, 'email_verified': True})

    def assert_unconfirmed(self, response):
        # the value is ignored, the request itself succeeds
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['email_verified'], False)
        self.assertFalse(UserEmail.objects.get(pk=self.user_email.pk).confirmed)

    def test_own_email_with_session_cookie(self):
        client = SSOClient()
        self.assertTrue(client.login(username='GunnarScherf', password='gsf'))
        response = client.put(reverse('api:v2_users_me'), self.data, content_type='application/json')
        self.assert_unconfirmed(response)

    def test_own_email_with_access_token(self):
        authorization = self.get_authorization(scope="openid profile email")
        response = self.client.put(reverse('api:v2_users_me'), self.data, HTTP_AUTHORIZATION=authorization)
        self.assert_unconfirmed(response)

        # the same through the URL with the own uuid
        user_url = reverse('api:v2_user', kwargs={'uuid': self.user.uuid.hex})
        response = self.client.put(user_url, self.data, HTTP_AUTHORIZATION=authorization)
        self.assert_unconfirmed(response)

    def test_admin_sets_email_verified_of_other_user(self):
        authorization = self.get_authorization(client_id="1811f02ed81b43b5bee1afe031e6198e", username="GlobalAdmin", password="secret007", scope="users")
        user_url = reverse('api:v2_user', kwargs={'uuid': self.user.uuid.hex})

        # only JSON true or false is accepted: the string "false" would be saved as True
        for value in ['false', 'true', 1, 0, [], {}]:
            data = json.dumps({'given_name': self.user.first_name, 'family_name': self.user.last_name, 'email_verified': value})
            response = self.client.put(user_url, data, HTTP_AUTHORIZATION=authorization)
            self.assertEqual(response.status_code, 400, value)
            self.assertFalse(UserEmail.objects.get(pk=self.user_email.pk).confirmed, value)

        response = self.client.put(user_url, self.data, HTTP_AUTHORIZATION=authorization)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['email_verified'], True)
        self.assertTrue(UserEmail.objects.get(pk=self.user_email.pk).confirmed)
