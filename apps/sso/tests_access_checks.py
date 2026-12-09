"""
Access checks that were missing: each test fails without its fix.
"""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from sso.accounts.models import OrganisationChange, UserEmail
from sso.api.views.generic import JsonDetailView
from sso.auth.models import Profile, TOTPDevice
from sso.auth.utils import random_hex
from sso.oauth2.models import Client
from sso.organisations.models import Organisation
from sso.test.client import SSOClient

FIXTURES = ['roles.json', 'test_l10n_data.json', 'test_organisation_data.json', 'app_roles.json',
            'test_app_roles.json', 'test_user_data.json', 'test_oauth2_data.json']
PASSWORD = 'Xk9#mQ2!vLp7zR'


class CheckPermissionTests(TestCase):
    """An API operation without a permission test is refused, not silently allowed."""

    def test_operation_without_permission_test_raises(self):
        view = JsonDetailView()
        view.request = RequestFactory().delete('/')
        view.permissions_tests = {'read': lambda request, obj: (True, None)}

        with self.assertRaises(PermissionDenied):
            view.check_permission('delete')
        self.assertFalse(view.check_permission('delete', raise_exception=False))


class GlobalNavigationReadOnlyTests(TestCase):
    """The navigation of a user is read only: without login nobody may change or deactivate the user."""
    fixtures = FIXTURES

    def test_put_and_delete_without_login_are_refused(self):
        user = get_user_model().objects.get(username='GunnarScherf')
        url = reverse('api:v2_navigation', kwargs={'uuid': user.uuid})

        put = self.client.put(url, '{"given_name": "Changed"}', content_type='application/json')
        delete = self.client.delete(url)

        self.assertEqual(405, put.status_code)
        self.assertEqual(405, delete.status_code)
        user.refresh_from_db()
        self.assertTrue(user.is_active)
        self.assertNotEqual('Changed', user.first_name)


class ClientDetailsTests(TestCase):
    """The client details with the secret only for an admin of the client's application."""
    fixtures = FIXTURES
    client_class = SSOClient

    def test_app_admin_gets_no_secret_of_a_foreign_client(self):
        app_admin = get_user_model().objects.create_user(username='app-admin', password=PASSWORD)
        app_admin.groups.add(Group.objects.get(name='AppAdmin'))
        app_admin = get_user_model().objects.get(pk=app_admin.pk)
        foreign_client = next(c for c in Client.objects.exclude(client_secret='') if not c.has_access(app_admin))

        self.client.login(username='app-admin', password=PASSWORD)
        response = self.client.get(reverse('oauth2:client.details.json', args=[foreign_client.id]))

        self.assertEqual(403, response.status_code)
        self.assertNotIn(foreign_client.client_secret.encode(), response.content)


class EmailsOfOtherUsersTests(TestCase):
    """The email page only changes the addresses of the logged-in user."""
    fixtures = FIXTURES
    client_class = SSOClient

    def setUp(self):
        User = get_user_model()
        self.attacker = User.objects.create_user(username='attacker', password=PASSWORD)
        self.victim = User.objects.get(username='GunnarScherf')
        self.victim_email = UserEmail.objects.filter(user=self.victim).first()
        self.client.login(username='attacker', password=PASSWORD)

    def test_delete_of_a_foreign_address_is_ignored(self):
        self.client.post(reverse('accounts:emails'), {'delete': self.victim_email.id})

        self.assertTrue(UserEmail.objects.filter(pk=self.victim_email.pk).exists())

    def test_set_primary_and_send_confirmation_of_a_foreign_address_are_not_found(self):
        for action in ['set_primary', 'send_confirmation']:
            with self.subTest(action=action):
                response = self.client.post(reverse('accounts:emails'), {action: self.victim_email.id})
                self.assertEqual(404, response.status_code)


class CreateLinkWithTwoFactorTests(TestCase):
    """
    The link for new users accepts the token of a password reset mail. For a user with two factor authentication it
    must ask for the second factor, like the password reset does.
    """
    fixtures = FIXTURES

    def setUp(self):
        self.user = get_user_model().objects.get(username='GunnarScherf')
        device = TOTPDevice.objects.create(user=self.user, key=random_hex(20).decode(), confirmed=True)
        Profile.objects.update_or_create(user=self.user,
                                         defaults={'is_otp_enabled': True, 'default_device_id': device.id})

    def test_create_link_asks_for_the_second_factor(self):
        uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        token = default_token_generator.make_token(self.user)
        response = self.client.get(reverse('accounts:password_create_confirm', args=[uid, token]), follow=True)
        set_password_url = response.redirect_chain[-1][0]

        response = self.client.post(set_password_url, {'new_password1': PASSWORD, 'new_password2': PASSWORD})

        self.assertEqual(302, response.status_code)
        self.assertTrue(response['Location'].startswith('/accounts/token/'))
        profile = self.client.get(reverse('accounts:profile'))
        self.assertEqual(302, profile.status_code)
        self.assertTrue(profile['Location'].startswith(reverse('auth:login')))


class OrganisationChangeAcceptTests(TestCase):
    """An organisation admin only accepts changes into an organisation the admin administers."""
    fixtures = FIXTURES
    client_class = SSOClient

    def test_change_into_a_foreign_organisation_is_not_found(self):
        User = get_user_model()
        admin = User.objects.get(username='CenterAdmin')
        foreign_organisations = [o for o in Organisation.objects.all() if not admin.has_organisation_user_access(o.uuid)]
        user = User.objects.create_user(username='member', password=PASSWORD)
        user.set_organisations([foreign_organisations[0]])
        change = OrganisationChange.objects.create(user=user, original_organisation=foreign_organisations[0],
                                                   organisation=foreign_organisations[1], message='move')

        self.client.login(username='CenterAdmin', password='gsf')
        response = self.client.post(reverse('accounts:organisationchange_accept', args=[change.pk]), {})

        self.assertEqual(404, response.status_code)
        change.refresh_from_db()
        self.assertEqual('o', change.status)
        self.assertEqual([foreign_organisations[0].pk], list(user.organisations.values_list('pk', flat=True)))
