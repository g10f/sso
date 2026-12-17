from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from sso.test.client import SSOClient


class UserDetailPermissionTest(TestCase):
    """
    the v1 user details of another user are only for admins of that user
    """
    fixtures = ['roles.json', 'test_l10n_data.json', 'app_roles.json', 'test_organisation_data.json', 'test_app_roles.json', 'test_user_data.json']

    def setUp(self):
        self.client = SSOClient()
        self.admin = get_user_model().objects.get(username='GlobalAdmin')
        self.user = get_user_model().objects.get(username='GunnarScherf')
        # a user without any admin permission
        self.assertFalse(self.user.has_perm('accounts.read_user'))

    def test_user_reads_own_data(self):
        self.assertTrue(self.client.login(username='GunnarScherf', password='gsf'))
        for url in [reverse('api:v1_users_me'), reverse('api:v1_user', kwargs={'uuid': self.user.uuid.hex})]:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)
            self.assertEqual(response.json()['id'], self.user.uuid.hex)

        for url in [reverse('api:v1_users_my_apps'), reverse('api:v1_users_apps', kwargs={'uuid': self.user.uuid.hex})]:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)
            self.assertEqual(response.json()['uuid'], self.user.uuid.hex)

    def test_user_can_not_read_other_user(self):
        self.assertTrue(self.client.login(username='GunnarScherf', password='gsf'))
        for url_name in ['api:v1_user', 'api:v1_users_apps']:
            response = self.client.get(reverse(url_name, kwargs={'uuid': self.admin.uuid.hex}))
            self.assertEqual(response.status_code, 401, url_name)
            self.assertNotContains(response, self.admin.last_name, status_code=401)

    def test_admin_reads_other_user(self):
        self.assertTrue(self.client.login(username='GlobalAdmin', password='secret007'))
        response = self.client.get(reverse('api:v1_user', kwargs={'uuid': self.user.uuid.hex}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['id'], self.user.uuid.hex)

        response = self.client.get(reverse('api:v1_users_apps', kwargs={'uuid': self.user.uuid.hex}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['uuid'], self.user.uuid.hex)

    def test_anonymous(self):
        response = self.client.get(reverse('api:v1_user', kwargs={'uuid': self.user.uuid.hex}))
        self.assertEqual(response.status_code, 401)
