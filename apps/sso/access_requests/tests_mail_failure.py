from smtplib import SMTPRecipientsRefused
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from kombu.serialization import dumps

from sso.access_requests.forms import send_user_request_extended_access
from sso.access_requests.models import AccessRequest
from sso.test.client import SSOClient


class AccessRequestMailFailureTests(TestCase):
    """A mail server refusing an admin's address must neither fail the request of the user nor lose it."""
    fixtures = ['roles.json', 'test_l10n_data.json', 'test_organisation_data.json', 'app_roles.json',
                'test_app_roles.json', 'test_user_data.json']
    client_class = SSOClient

    def test_request_is_saved_when_the_admin_mail_is_refused(self):
        user = get_user_model().objects.get(username='GunnarScherf')
        # with a picture and an organisation the form asks only for the message
        user.picture = 'image/face.png'
        user.save()
        self.assertTrue(user.organisations.exists())
        self.client.login(username='GunnarScherf', password='gsf')
        refused = SMTPRecipientsRefused({'admin@example.org': (550, b'5.7.1 Relaying denied')})

        with mock.patch('sso.access_requests.views.send_user_request_extended_access', side_effect=refused):
            response = self.client.post(reverse('access_requests:extend_access'),
                                        {'message': 'Please extend my access.', 'created': 'True', 'user': user.pk})

        self.assertEqual(302, response.status_code)
        self.assertTrue(response['Location'].startswith(reverse('access_requests:extend_access_thanks')))
        self.assertTrue(AccessRequest.objects.filter(user=user, message='Please extend my access.').exists())

    def test_async_admin_mail_can_be_sent_to_celery(self):
        # With SSO_ASYNC_EMAILS the mail goes to celery as JSON. A model object in the task arguments (the reply_to
        # address was a UserEmail in 5.8.2) raised an EncodeError, which turned the access request into a 500.
        user = get_user_model().objects.get(username='GunnarScherf')
        access_request = AccessRequest.objects.create(user=user, message='Please extend my access.')

        with mock.patch('sso.utils.email.send_mail_task.apply_async') as apply_async:
            send_user_request_extended_access([user], access_request, access_request.message, apply_async=True)

        apply_async.assert_called_once()
        task_kwargs = apply_async.call_args.kwargs['kwargs']
        # the same serializer celery uses for the broker; raises EncodeError for objects JSON can't hold
        dumps(task_kwargs, serializer='json')
        self.assertEqual([str(user.primary_email())], task_kwargs['reply_to'])
