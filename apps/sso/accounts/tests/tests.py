import json
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model, user_logged_in
from django.contrib.auth.models import Permission
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.urls import reverse
from django.test import RequestFactory, TestCase, override_settings
from django.utils.html import escape
from django.utils.timezone import now
from sso.accounts.forms import ClientForm, UserSelfProfileForm
from sso.accounts.models import Application, OrganisationChange
from sso.oauth2.models import Client
from sso.organisations.models import AdminRegion, Organisation, OrganisationCountry
from sso.test.client import SSOClient


class AccountsTest(TestCase):
    fixtures = ['roles.json', 'test_l10n_data.json', 'app_roles.json', 'test_organisation_data.json', 'test_app_roles.json', 'test_user_data.json']

    def setUp(self):
        self.client = SSOClient()

    def tearDown(self):
        pass

    def test_app_admin_user_list(self):
        result = self.client.login(username='ApplicationAdmin', password='gsf')
        self.assertEqual(result, True)

        response = self.client.get(reverse('accounts:app_admin_user_list'), data={'country': OrganisationCountry.objects.first().pk})
        self.assertEqual(response.status_code, 200)

        response = self.client.get(reverse('accounts:app_admin_user_list'), data={'country': 99999})
        self.assertEqual(response.status_code, 200)

    def test_user_list_filters_cache_key_is_stable_across_processes(self):
        # hash() of a str differs per process, so the {% cache %} key must not be built with it
        result = self.client.login(username='GlobalAdmin', password='secret007')
        self.assertEqual(result, True)

        response = self.client.get(reverse('accounts:user_list'), data={'q': 'admin'})
        self.assertEqual(response.status_code, 200)

        filters_cache_key = response.context['filters_cache_key']
        self.assertIsInstance(filters_cache_key, str)
        self.assertEqual(json.loads(filters_cache_key)['q'], 'admin')

    def client_form_data(self, **kwargs):
        data = {'client_secret': 'x' * 30, 'name': 'test client', 'type': 'web',
                'redirect_uris': 'https://client.example.com/cb', 'scopes': ['openid'], 'is_active': 'on'}
        data.update(kwargs)
        return data

    def test_new_client_gets_its_id_from_the_server_and_its_application_from_the_url(self):
        self.assertTrue(self.client.login(username='GlobalAdmin', password='secret007'))
        application, other_application = Application.objects.all()[:2]
        add_url = reverse('accounts:client_add', kwargs={'uuid': application.uuid.hex})

        response = self.client.get(add_url)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('uuid', response.context['form'].fields)

        chosen_uuid = '11111111111111111111111111111111'
        response = self.client.post(add_url, self.client_form_data(uuid=chosen_uuid, application=other_application.pk))
        self.assertEqual(response.status_code, 302)
        client = Client.objects.get(name='test client')
        self.assertNotEqual(client.uuid.hex, chosen_uuid)
        self.assertEqual(client.application, application)

    def test_client_id_and_application_of_a_client_can_not_be_changed(self):
        self.assertTrue(self.client.login(username='GlobalAdmin', password='secret007'))
        application, other_application = Application.objects.all()[:2]
        client = Client.objects.create(application=application, name='test client', type='web', client_secret='x' * 30,
                                       redirect_uris='https://client.example.com/cb', scopes='openid')
        update_url = reverse('accounts:client_update', kwargs={'uuid': client.uuid.hex})

        response = self.client.get(update_url)
        self.assertContains(response, client.uuid)

        data = self.client_form_data(uuid='11111111111111111111111111111111', application=other_application.pk,
                                     name='renamed client')
        response = self.client.post(update_url, data)
        self.assertEqual(response.status_code, 302)
        changed_client = Client.objects.get(pk=client.pk)
        self.assertEqual(changed_client.name, 'renamed client')
        self.assertEqual(changed_client.uuid, client.uuid)
        self.assertEqual(changed_client.application, application)

    def test_user_access_of_a_service_client(self):
        """
        The form shows which users the service account can read. Saving it without a change keeps all permissions.
        """
        self.assertTrue(self.client.login(username='GlobalAdmin', password='secret007'))
        client = Client.objects.create(application=Application.objects.first(), name='test client', type='service', scopes='openid users')
        client.ensure_service_user_exists()
        region = AdminRegion.objects.first()
        client.user.admin_regions.add(region)
        client.user.user_permissions.set(Permission.objects.filter(codename__in=['read_user', 'change_user']))
        update_url = reverse('accounts:client_update', kwargs={'uuid': client.uuid.hex})

        def save(user_access):
            response = self.client.post(update_url, self.client_form_data(type='service', user_access=user_access))
            self.assertEqual(response.status_code, 302)
            return set(client.user.user_permissions.values_list('codename', flat=True))

        response = self.client.get(update_url)
        self.assertEqual(response.context['form']['user_access'].value(), 'assigned')
        self.assertContains(response, escape(str(region)))
        self.assertEqual(save('assigned'), {'read_user', 'change_user'})
        self.assertEqual(save('all'), {'read_user', 'access_all_users', 'change_user'})
        self.assertEqual(self.client.get(update_url).context['form']['user_access'].value(), 'all')
        self.assertEqual(save('assigned'), {'read_user', 'change_user'})
        self.assertEqual(save(''), {'read_user', 'change_user'})
        self.assertEqual(save('none'), {'change_user'})

    def test_user_access_can_only_be_changed_with_access_to_all_users(self):
        client = Client.objects.create(application=Application.objects.first(), name='test client', type='service', scopes='openid')
        client.ensure_service_user_exists()
        user = get_user_model().objects.get(username='ApplicationAdmin')
        self.assertFalse(user.is_global_user_admin or user.is_global_app_user_admin)
        form = ClientForm(self.client_form_data(type='service', user_access='all'), instance=client, initial={}, user=user)
        self.assertTrue(form.fields['user_access'].disabled)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.assertFalse(client.user.user_permissions.exists())

    def test_application_detail_shows_app_id(self):
        # the app id is shown in the same notation as in the API (hex, without dashes)
        result = self.client.login(username='GlobalAdmin', password='secret007')
        self.assertEqual(result, True)

        application = Application.objects.first()
        response = self.client.get(reverse('accounts:application_detail', kwargs={'uuid': application.uuid.hex}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'<code class="user-select-all">{application.uuid.hex}</code>', html=True)

    def test_application_form_shows_global_navigation(self):
        result = self.client.login(username='GlobalAdmin', password='secret007')
        self.assertEqual(result, True)

        application = Application.objects.first()
        response = self.client.get(reverse('accounts:application_update', kwargs={'uuid': application.uuid.hex}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="global_navigation"')

    def test_application_form_switches_global_navigation_off(self):
        from sso.accounts.forms.application import ApplicationForm
        application = Application.objects.filter(global_navigation=True).first()
        user = get_user_model().objects.get(username='GlobalAdmin')
        # an unchecked checkbox is not sent at all
        form = ApplicationForm({'title': application.title, 'url': application.url, 'is_active': 'on'},
                               instance=application, user=user)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        application.refresh_from_db()
        self.assertFalse(application.global_navigation)

    def test_app_admin_update_user(self):
        result = self.client.login(username='ApplicationAdmin', password='gsf')
        self.assertEqual(result, True)

        # User.objects.get()
        response = self.client.get(reverse('accounts:app_admin_user_list'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('accounts:app_admin_update_user', kwargs={'uuid': 'a8992f0348634f76b0dac2de4e4c83ee'}))

        response = self.client.get(reverse('accounts:app_admin_update_user', kwargs={'uuid': 'a8992f0348634f76b0dac2de4e4c83ee'}))
        self.assertEqual(response.status_code, 200)


@override_settings(SSO_VALIDATION_PERIOD_IS_ACTIVE=True, SSO_VALIDATION_PERIOD_IS_ACTIVE_FOR_ALL=True)
class OrganisationChangeValidityTest(TestCase):
    fixtures = ['roles.json', 'test_l10n_data.json', 'app_roles.json', 'test_organisation_data.json', 'test_app_roles.json', 'test_user_data.json']

    def setUp(self):
        self.user = get_user_model().objects.get(username='CenterAdmin')
        self.admin = get_user_model().objects.get(username='GlobalAdmin')
        self.organisation = Organisation.objects.exclude(pk__in=self.user.organisations.all()).first()

    def _verify_change(self, valid_until):
        self.user.valid_until = valid_until
        self.user.save()
        organisation_change = OrganisationChange.objects.create(user=self.user, organisation=self.organisation)
        organisation_change.verify(self.admin)
        self.user.refresh_from_db()

    def test_accepted_organisation_change_restarts_validity(self):
        self._verify_change(now() + timedelta(days=14))
        expected = now() + timedelta(days=settings.SSO_VALIDATION_PERIOD_DAYS)
        self.assertAlmostEqual(self.user.valid_until, expected, delta=timedelta(minutes=1))

    def test_accepted_organisation_change_does_not_shorten_validity(self):
        valid_until = now() + timedelta(days=settings.SSO_VALIDATION_PERIOD_DAYS + 100)
        self._verify_change(valid_until)
        self.assertEqual(self.user.valid_until, valid_until)


@override_settings(SSO_THROTTLE_PROXY_COUNT=0)
class LastIPTest(TestCase):
    def last_ip_after_login(self, forwarded_for):
        user = get_user_model().objects.create_user(username='last-ip')
        request = RequestFactory().post('/', REMOTE_ADDR='10.0.0.1', HTTP_X_FORWARDED_FOR=forwarded_for)
        user_logged_in.send(sender=user.__class__, request=request, user=user)
        user.refresh_from_db()
        return user.last_ip

    def test_client_ip_is_stored(self):
        self.assertEqual('203.0.113.7', self.last_ip_after_login('203.0.113.7'))

    def test_spoofed_ip_is_not_stored(self):
        # the proxy appends the real address to the header sent by the client
        self.assertEqual('10.0.0.1', self.last_ip_after_login('1.1.1.1, 203.0.113.7'))


class AdminMailLogLevelTests(TestCase):
    """Regression: operational/data conditions must be logged at warning, not
    error, so they do not trigger an admin email per occurrence."""

    def test_email_user_without_primary_email_logs_warning(self):
        from django.contrib.auth import get_user_model
        import logging
        User = get_user_model()
        user = User.objects.create_user(username='noemail')
        logger_name = 'sso.accounts.models.user'
        with self.assertLogs(logger_name, level='WARNING') as cm:
            sent = user.email_user('subject', 'body')
        self.assertEqual(sent, 0)
        recs = [r for r in cm.records if 'has no primary_email' in r.getMessage()]
        self.assertTrue(recs)
        self.assertTrue(all(r.levelno < logging.ERROR for r in recs))

    def test_password_reset_unusable_password_logs_warning(self):
        from django.contrib.auth import get_user_model
        from django.test import RequestFactory
        from django.urls import NoReverseMatch
        import logging
        from sso.accounts.forms.password import PasswordResetForm
        User = get_user_model()
        user = User.objects.create_user(username='nopw')
        user.set_unusable_password()
        user.save()
        user.create_primary_email('nopw@example.invalid', confirmed=True)
        form = PasswordResetForm(data={'email': 'nopw@example.invalid'})
        # bypass clean_email (which already rejects unusable passwords) to reach save()
        form.cleaned_data = {'email': 'nopw@example.invalid'}
        request = RequestFactory().get('/')
        logger_name = 'sso.accounts.forms.password'
        with self.assertLogs(logger_name, level='WARNING') as cm:
            # the warning is logged before the email is rendered; rendering the
            # reset email reverses 'password_reset_confirm', which is only wired
            # up by the theme urlconf, not the base test urlconf -> swallow that.
            try:
                form.save(request=request)
            except NoReverseMatch:
                pass
        recs = [r for r in cm.records if 'unusable password' in r.getMessage()]
        self.assertTrue(recs)
        self.assertTrue(all(r.levelno < logging.ERROR for r in recs))


class ProfilePictureTest(TestCase):
    """the file of the old picture is deleted only after the profile with the new picture is saved"""
    # a GIF with one pixel
    PICTURE = 'data:image/gif;base64,R0lGODdhAQABAIAAAP///////ywAAAAAAQABAAACAkQBADs='

    def setUp(self):
        self.user = get_user_model().objects.create_user(username='with-picture', first_name='With', last_name='Picture')
        self.user.picture.save('old.png', ContentFile(b'x'))
        self.old_picture_name = self.user.picture.name

    def tearDown(self):
        for name in {self.old_picture_name, get_user_model().objects.get(pk=self.user.pk).picture.name}:
            if name:
                default_storage.delete(name)

    def save_profile(self, **data):
        form = UserSelfProfileForm({'first_name': 'With', 'last_name': 'Picture', **data}, instance=self.user)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()

    def test_new_picture_replaces_the_old_one(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.save_profile(picture=self.PICTURE)
            self.assertTrue(default_storage.exists(self.old_picture_name))

        self.assertFalse(default_storage.exists(self.old_picture_name))
        self.user.refresh_from_db()
        self.assertTrue(default_storage.exists(self.user.picture.name))

    def test_unchanged_picture_is_kept(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.save_profile(picture='')

        self.user.refresh_from_db()
        self.assertEqual(self.user.picture.name, self.old_picture_name)
        self.assertTrue(default_storage.exists(self.old_picture_name))

    def test_old_picture_is_kept_if_saving_fails(self):
        with mock.patch.object(get_user_model(), 'save', side_effect=OSError('storage not available')):
            with self.captureOnCommitCallbacks(execute=True), self.assertRaises(OSError):
                self.save_profile(picture=self.PICTURE)

        self.assertTrue(default_storage.exists(self.old_picture_name))
