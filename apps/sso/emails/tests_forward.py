from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from sso.emails.forms import EmailForwardForm
from sso.emails.models import Email, EmailForward, GroupEmail, GroupEmailManager, GROUP_EMAIL_TYPE
from sso.test.client import SSOClient


class GroupEmailForwardTest(TestCase):
    """
    a manager of a group email may add and delete forwardings of that group email only
    """
    fixtures = ['roles.json', 'test_l10n_data.json', 'app_roles.json', 'test_organisation_data.json', 'test_app_roles.json', 'test_user_data.json']

    def setUp(self):
        self.own_email = Email.objects.create(email='own-group@example.com', email_type=GROUP_EMAIL_TYPE)
        self.own_group = GroupEmail.objects.create(name='Own group', email=self.own_email)
        self.other_email = Email.objects.create(email='other-group@example.com', email_type=GROUP_EMAIL_TYPE)
        self.other_group = GroupEmail.objects.create(name='Other group', email=self.other_email)
        self.other_forward = EmailForward.objects.create(email=self.other_email, forward='member@example.com')

        # a user without the permission emails.change_groupemail, who manages only the own group
        manager = get_user_model().objects.get(username='ApplicationAdmin')
        self.assertFalse(manager.has_perm('emails.change_groupemail'))
        GroupEmailManager.objects.create(group_email=self.own_group, manager=manager)

        self.client = SSOClient()
        self.assertTrue(self.client.login(username='ApplicationAdmin', password='gsf'))

    def create_url(self, group_email):
        return reverse('emails:emailforward_create', kwargs={'uuid': group_email.uuid.hex})

    def delete_url(self, group_email, forward):
        return reverse('emails:emailforward_confirm_delete', kwargs={'uuid': group_email.uuid.hex, 'pk': forward.pk})

    def test_create_and_delete_forward_of_own_group(self):
        response = self.client.get(self.create_url(self.own_group))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Own group')

        response = self.client.post(self.create_url(self.own_group), {'forward': 'new@example.com'})
        self.assertEqual(response.status_code, 302)
        forward = EmailForward.objects.get(forward='new@example.com')
        self.assertEqual(forward.email, self.own_email)

        # the same forwarding a second time is a form error
        response = self.client.post(self.create_url(self.own_group), {'forward': 'new@example.com'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors['forward'])
        self.assertEqual(EmailForward.objects.filter(email=self.own_email).count(), 1)

        response = self.client.post(self.delete_url(self.own_group, forward))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(EmailForward.objects.filter(pk=forward.pk).exists())

    def test_create_with_concurrent_duplicate(self):
        # a second request saved the same forwarding after the duplicate check of the form:
        # the unique constraint must end as a form error, not as an error page
        def no_duplicate_check(form):
            EmailForward.objects.create(email=self.own_email, forward='new@example.com')
            return form.cleaned_data['forward']

        with mock.patch.object(EmailForwardForm, 'clean_forward', no_duplicate_check):
            response = self.client.post(self.create_url(self.own_group), {'forward': 'new@example.com'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors['forward'])
        self.assertEqual(EmailForward.objects.filter(email=self.own_email).count(), 1)

    def test_create_ignores_email_from_post_data(self):
        # the forwarding belongs to the group email of the URL, never to an id from the request
        response = self.client.post(self.create_url(self.own_group), {'forward': 'new@example.com', 'email': self.other_email.pk})
        self.assertEqual(response.status_code, 302)

        self.assertEqual(EmailForward.objects.get(forward='new@example.com').email, self.own_email)
        self.assertEqual(list(EmailForward.objects.filter(email=self.other_email)), [self.other_forward])

    def test_no_access_to_other_group(self):
        response = self.client.post(self.create_url(self.other_group), {'forward': 'new@example.com'})
        self.assertEqual(response.status_code, 403)
        response = self.client.post(self.delete_url(self.other_group, self.other_forward))
        self.assertEqual(response.status_code, 403)
        self.assertTrue(EmailForward.objects.filter(pk=self.other_forward.pk).exists())

    def test_delete_forward_of_other_group_through_own_group(self):
        # the URL of the own group with the pk of a forwarding of another group
        response = self.client.get(self.delete_url(self.own_group, self.other_forward))
        self.assertEqual(response.status_code, 404)
        response = self.client.post(self.delete_url(self.own_group, self.other_forward))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(EmailForward.objects.filter(pk=self.other_forward.pk).exists())
