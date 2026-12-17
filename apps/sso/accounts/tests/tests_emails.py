from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from sso.accounts.models import UserEmail
from sso.test.client import SSOClient


class SelfEmailTest(TestCase):
    fixtures = ['roles.json', 'test_l10n_data.json', 'app_roles.json', 'test_organisation_data.json', 'test_app_roles.json', 'test_user_data.json']

    def setUp(self):
        self.client = SSOClient()
        self.user = get_user_model().objects.get(username='GlobalAdmin')
        self.other_user = get_user_model().objects.get(username='CountryAdmin')
        self.assertTrue(self.client.login(username='GlobalAdmin', password='secret007'))

    def test_add_email(self):
        UserEmail.objects.filter(user=self.user, primary=False).delete()
        response = self.client.post(reverse('accounts:emails'), {'email': 'second@example.com'})
        self.assertEqual(response.status_code, 302)

        user_email = UserEmail.objects.get(email='second@example.com')
        self.assertEqual(user_email.user, self.user)
        self.assertFalse(user_email.confirmed)
        self.assertFalse(user_email.primary)

    def test_add_email_ignores_user_from_post_data(self):
        # the owner of the new address is the logged-in user, never an id from the request
        UserEmail.objects.filter(user=self.user, primary=False).delete()
        emails_of_other_user = UserEmail.objects.filter(user=self.other_user).count()

        response = self.client.post(reverse('accounts:emails'), {'email': 'second@example.com', 'user': self.other_user.pk})
        self.assertEqual(response.status_code, 302)

        self.assertEqual(UserEmail.objects.get(email='second@example.com').user, self.user)
        self.assertEqual(UserEmail.objects.filter(user=self.other_user).count(), emails_of_other_user)

    def test_add_email_is_limited(self):
        # the page hides the input when the limit is reached, the POST must refuse it as well
        UserEmail.objects.filter(user=self.user, primary=False).delete()
        for i in range(UserEmail.objects.filter(user=self.user).count(), UserEmail.MAX_EMAIL_ADRESSES):
            UserEmail.objects.create(user=self.user, email=f'existing{i}@example.com')

        response = self.client.post(reverse('accounts:emails'), {'email': 'toomany@example.com'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors['email'])
        self.assertFalse(UserEmail.objects.filter(email='toomany@example.com').exists())
        self.assertEqual(UserEmail.objects.filter(user=self.user).count(), UserEmail.MAX_EMAIL_ADRESSES)

    def test_set_primary(self):
        UserEmail.objects.filter(user=self.user, primary=False).delete()
        primary_email = UserEmail.objects.get(user=self.user, primary=True)
        second_email = UserEmail.objects.create(user=self.user, email='second@example.com', confirmed=False)

        # an unconfirmed address can not be made the primary one
        response = self.client.post(reverse('accounts:emails'), {'set_primary': second_email.pk})
        self.assertEqual(response.status_code, 404)
        self.assertFalse(UserEmail.objects.get(pk=second_email.pk).primary)
        self.assertTrue(UserEmail.objects.get(pk=primary_email.pk).primary)

        # a confirmed one can
        second_email.confirmed = True
        second_email.save()
        response = self.client.post(reverse('accounts:emails'), {'set_primary': second_email.pk})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(UserEmail.objects.get(pk=second_email.pk).primary)
        self.assertFalse(UserEmail.objects.get(pk=primary_email.pk).primary)

    def test_set_primary_with_email_of_other_user(self):
        other_email = UserEmail.objects.create(user=self.other_user, email='other@example.com', confirmed=True)
        response = self.client.post(reverse('accounts:emails'), {'set_primary': other_email.pk})
        self.assertEqual(response.status_code, 404)
        self.assertFalse(UserEmail.objects.get(pk=other_email.pk).primary)
