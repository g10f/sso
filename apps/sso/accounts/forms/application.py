import logging

from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _
from sso.forms import bootstrap, BaseForm, BaseTabularInlineForm
from sso.keycloak.naming import ClientIdFormMixin
from ..models import ApplicationRole, Application, ApplicationAdmin, Role
from ...oauth2.models import Client, ALLOWED_CLIENT_TYPES, ALLOWED_SCOPES

logger = logging.getLogger(__name__)


def add_app_admin_group(user):
    try:
        app_admin_group = Group.objects.get(name='AppAdmin')
        if app_admin_group not in user.groups.all():
            user.groups.add(app_admin_group)
    except ObjectDoesNotExist:
        logger.warning("AppAdmin does not exist.")


class ApplicationForm(BaseForm):
    class Meta:
        model = Application
        fields = ('title', 'url', 'notes', 'is_active', 'is_internal', 'global_navigation')
        widgets = {
            'title': bootstrap.TextInput(attrs={'size': 50}),
            'notes': bootstrap.Textarea(attrs={'rows': '5'}),
            'url': bootstrap.TextInput(attrs={'size': 50}),
            'is_active': bootstrap.CheckboxInput(),
            'is_internal': bootstrap.CheckboxInput(),
            'global_navigation': bootstrap.CheckboxInput(),
        }

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user')  # remove custom user keyword
        super().__init__(*args, **kwargs)

    def save(self, commit=True):
        create_admin = False
        if self.instance.pk is None:
            create_admin = True
        self.instance = super().save(commit=commit)
        if create_admin:
            ApplicationAdmin.objects.create(application=self.instance, admin=self.user)
            add_app_admin_group(user=self.user)
        return self.instance


class ApplicationRoleForm(BaseTabularInlineForm):
    role = forms.ModelChoiceField(queryset=Role.objects.filter(is_active=True), widget=bootstrap.Select())

    class Meta:
        model = ApplicationRole
        fields = (
            'role',
            'is_inheritable_by_org_admin',
            'is_inheritable_by_global_admin',
            'is_organisation_related',
        )
        widgets = {
            'is_inheritable_by_org_admin': bootstrap.CheckboxInput(),
            'is_inheritable_by_global_admin': bootstrap.CheckboxInput(),
            'is_organisation_related': bootstrap.CheckboxInput(),
        }


class ApplicationAdminForm(BaseTabularInlineForm):
    admin_email = forms.CharField(max_length=254, label=_('Email'), widget=bootstrap.TextInput(attrs={'size': 50}))
    name = bootstrap.ReadOnlyField(label=_('Name'), initial='')

    form_text = _("Application Admin ")

    class Meta:
        model = ApplicationAdmin
        fields = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        try:
            admin = self.instance.admin
            self.fields['admin_email'].initial = admin.primary_email()
            self.fields['name'].initial = "%s %s" % (admin.first_name, admin.last_name)
        except ObjectDoesNotExist:
            pass

    def clean_admin_email(self):
        admin_email = self.cleaned_data['admin_email']
        if not get_user_model().objects.filter(useremail__email=admin_email).exists():
            raise ValidationError(_('The user does not exists'))

        return admin_email

    def save(self, commit=True):
        if 'admin_email' in self.changed_data:
            admin_email = self.cleaned_data['admin_email']
            admin = get_user_model().objects.get(useremail__email=admin_email)
            self.instance.admin = admin
            add_app_admin_group(user=admin)
        instance = super().save(commit)
        return instance


class ClientForm(ClientIdFormMixin, BaseForm):
    # only for service clients, the other types are posted without it
    user_access = forms.ChoiceField(label=_('Access to users'), choices=Client.UserAccess.choices, initial=Client.UserAccess.NONE, required=False,
                                    widget=bootstrap.Select())
    type = forms.ChoiceField(label=_('Type'), help_text=mark_safe(_(
        "Confidential client (can store a secret), Public client for <a href='https://openid.net/specs/openid-connect-core-1_0.html#CodeFlowSteps'>authorisation code flow</a> "
        "or service account client with <a href='https://datatracker.ietf.org/doc/html/rfc6749#section-4.4'>client credentials grant</a>. "
        "<a href='https://datatracker.ietf.org/doc/html/draft-ietf-oauth-browser-based-apps#name-oauth-implicit-grant'>The Implicit flow is deprecated</a>, "
        "you should use 'Public client' with authorisation code flow.")),
                             required=True, choices=ALLOWED_CLIENT_TYPES, widget=bootstrap.Select())
    # The client ID is generated by the server and only shown for an existing client. The field is disabled and
    # not part of Meta.fields, so a posted value is never saved: otherwise an application admin could choose or
    # change a client ID.
    uuid = forms.UUIDField(label=_('Client ID'), required=False, disabled=True, widget=bootstrap.TextInput(attrs={'readonly': True}))
    scopes = forms.MultipleChoiceField(label=_('Scopes'), required=False, initial=['openid'], choices=ALLOWED_SCOPES, widget=bootstrap.Select2Multiple())

    class Meta:
        model = Client
        fields = ('client_secret', 'name', 'type', 'redirect_uris', 'post_logout_redirect_uris', 'notes', 'is_active', 'scopes', 'roles_type',
                  'device_authorization_grant', 'keycloak_client_id')
        widgets = {
            'name': bootstrap.TextInput(attrs={'size': 50}),
            'client_secret': bootstrap.TextInput(attrs={'readonly': True}),
            'notes': bootstrap.Textarea(attrs={'rows': '3'}),
            'redirect_uris': bootstrap.Textarea(attrs={'rows': '3'}),
            'post_logout_redirect_uris': bootstrap.Textarea(attrs={'rows': '3'}),
            'is_active': bootstrap.CheckboxInput(),
            'roles_type': bootstrap.Select(),
            'device_authorization_grant': bootstrap.CheckboxInput(),
            'keycloak_client_id': bootstrap.TextInput(),
        }

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user')  # remove custom user keyword
        # The application of a new client comes from the view (the URL the admin has access to), never from
        # the posted data. The application of an existing client can not be changed.
        application = kwargs.pop('application', None)
        # initialize scopes
        if kwargs.get('instance'):
            instance = kwargs['instance']
            if instance.scopes:
                kwargs['initial']['scopes'] = instance.scopes.split()
            kwargs['initial']['user_access'] = instance.user_access

        super().__init__(*args, **kwargs)
        if self.instance.pk is None:
            self.instance.application = application
            # the client ID of a new client is created when it is saved, there is nothing to show yet
            del self.fields['uuid']
        else:
            self.initial['uuid'] = self.instance.uuid
        if not settings.SSO_DEVICE_AUTHORIZATION_GRANT:
            # feature flag for the device authorization grant
            del self.fields['device_authorization_grant']
        self._init_user_access()
        self._init_keycloak_client_id()

    def _init_user_access(self):
        """
        Everybody sees the access, but only administrators of all users can change it: a posted value of a disabled field is ignored.
        """
        field = self.fields['user_access']
        field.disabled = not Client.can_set_user_access(self.user)
        account = self.instance.user
        if account:
            assigned = [str(item) for items in (account.organisations, account.admin_regions, account.admin_organisation_countries,
                                                account.admin_associations) for item in items.all()]
            field.help_text = _('Assigned: %(assigned)s. This is changed in the admin at the service account %(username)s.') % {
                'assigned': ', '.join(assigned) or '-', 'username': account.username}

    def _init_keycloak_client_id(self):
        """
        Only administrators of all applications can enter it. The admin of a single application could choose an id that looks
        like another application, so they only see it: a posted value of a disabled field is ignored.
        """
        if not settings.SSO_KEYCLOAK_URL:
            del self.fields['keycloak_client_id']
        elif not self.user.is_global_app_admin:
            if self.instance.keycloak_client_id:
                field = self.fields['keycloak_client_id']
                field.disabled = True
                field.widget.attrs['readonly'] = True
                field.help_text = _('Client ID of the application when it logs in at Keycloak.')
            else:
                del self.fields['keycloak_client_id']

    def clean_scopes(self):
        scopes = self.cleaned_data['scopes']
        return ' '.join(scopes)

    def clean(self):
        cleaned_data = super().clean()
        client_type = cleaned_data.get("type")
        client_secret = cleaned_data.get("client_secret")
        redirect_uris = cleaned_data.get("redirect_uris")
        if client_type in ['web', 'service']:
            if not client_secret:
                self.add_error('client_secret', ValidationError("A client secret is required for this client type."))
        device_authorization_grant = cleaned_data.get("device_authorization_grant", False)
        if client_type == "native":
            cleaned_data['client_secret'] = ''
        elif device_authorization_grant:
            # only public clients may use the device authorization grant
            cleaned_data['device_authorization_grant'] = False
            device_authorization_grant = False
        if client_type in ['web', 'native']:
            # a device client signs in on a second screen and needs no redirect uri
            if not redirect_uris and not device_authorization_grant:
                self.add_error('redirect_uris', ValidationError("A redirect uri is required for this client type."))
        return self.cleaned_data

    def save(self, commit=True):
        instance = super().save(commit)
        # service clients need a user associated with
        if self.instance.type == 'service':
            instance.ensure_service_user_exists()

            # Only a changed value: saving the form for another reason must not touch the permissions of the service account.
            user_access = self.cleaned_data['user_access']
            if user_access and 'user_access' in self.changed_data:
                instance.set_user_access(user_access, self.user)
        else:
            self.instance.remove_service_user()

        return instance
