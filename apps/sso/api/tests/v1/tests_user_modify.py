import json

from django.contrib.auth import get_user_model
from django.urls import reverse
from sso.oauth2.tests import OAuth2BaseTestCase

# the only client that may use PUT and DELETE of the v1 API
CLIENT_ID = '68bfae12a58541548def243e223053fb'
ORGANISATION_ID = '31664dd38ca4454e916e55fe8b1f0746'


class UserModifyTests(OAuth2BaseTestCase):
    """
    PUT and DELETE with a logged-in user who has no admin permission: accounts without privileges can be
    changed and deactivated, admins can not
    """

    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.get(username='GunnarScherf')
        self.assertFalse(self.user.has_perm('accounts.change_user'))

    def data(self, user):
        return json.dumps({
            'given_name': user.first_name, 'family_name': user.last_name, 'email': 'new@g10f.de',
            'organisations': {ORGANISATION_ID: {}}})

    def organisation_ids(self, user):
        return {organisation.uuid.hex for organisation in user.organisations.all()}

    def test_admins_can_not_be_changed(self):
        authorization = self.get_authorization(client_id=CLIENT_ID)
        for username in ['GlobalAdmin', 'CountryAdmin', 'ApplicationAdmin']:
            admin = get_user_model().objects.get(username=username)
            organisation_ids = self.organisation_ids(admin)
            self.assertNotEqual(organisation_ids, {ORGANISATION_ID}, username)
            uri = reverse('api:v1_user', kwargs={'uuid': admin.uuid.hex})

            response = self.client.put(uri, data=self.data(admin), HTTP_AUTHORIZATION=authorization)
            self.assertEqual(response.status_code, 401, username)
            self.assertEqual(self.organisation_ids(admin), organisation_ids, username)

            response = self.client.delete(uri, HTTP_AUTHORIZATION=authorization)
            self.assertEqual(response.status_code, 401, username)
            self.assertTrue(get_user_model().objects.get(pk=admin.pk).is_active, username)

    def test_deactivated_admin_is_not_activated(self):
        admin = get_user_model().objects.get(username='CountryAdmin')
        get_user_model().objects.filter(pk=admin.pk).update(is_active=False)

        authorization = self.get_authorization(client_id=CLIENT_ID)
        uri = reverse('api:v1_user', kwargs={'uuid': admin.uuid.hex})
        response = self.client.put(uri, data=self.data(admin), HTTP_AUTHORIZATION=authorization)
        self.assertEqual(response.status_code, 401)
        self.assertFalse(get_user_model().objects.get(pk=admin.pk).is_active)

    def test_service_account_can_not_be_changed(self):
        get_user_model().objects.filter(pk=self.user.pk).update(is_service=True)
        authorization = self.get_authorization(client_id=CLIENT_ID, username='ApplicationAdmin', password='gsf')
        uri = reverse('api:v1_user', kwargs={'uuid': self.user.uuid.hex})

        response = self.client.delete(uri, HTTP_AUTHORIZATION=authorization)
        self.assertEqual(response.status_code, 401)
        self.assertTrue(get_user_model().objects.get(pk=self.user.pk).is_active)

    def test_admin_changes_admin(self):
        # a user who may change the admin in the user administration may do it here as well
        admin = get_user_model().objects.get(username='CountryAdmin')
        authorization = self.get_authorization(client_id=CLIENT_ID, username='GlobalAdmin', password='secret007')
        uri = reverse('api:v1_user', kwargs={'uuid': admin.uuid.hex})

        response = self.client.put(uri, data=self.data(admin), HTTP_AUTHORIZATION=authorization)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.organisation_ids(admin), {ORGANISATION_ID})

        response = self.client.delete(uri, HTTP_AUTHORIZATION=authorization)
        self.assertEqual(response.status_code, 204)
        self.assertFalse(get_user_model().objects.get(pk=admin.pk).is_active)

    def test_new_user_is_created(self):
        new_uuid = '0123456789abcdef0123456789abcdef'
        authorization = self.get_authorization(client_id=CLIENT_ID)
        uri = reverse('api:v1_user', kwargs={'uuid': new_uuid})
        data = json.dumps({'given_name': 'New', 'family_name': 'Person', 'email': 'new.person@g10f.de',
                           'organisations': {ORGANISATION_ID: {}}})
        response = self.client.put(uri, data=data, HTTP_AUTHORIZATION=authorization)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.organisation_ids(get_user_model().objects.get(uuid=new_uuid)), {ORGANISATION_ID})
