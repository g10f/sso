from base64 import b32encode
from binascii import unhexlify

from django import forms
from django.forms import ModelForm
from django.utils.encoding import force_str
from django.utils.translation import gettext_lazy as _

from sso.auth import get_default_device_cls
from sso.auth.models import TOTPDevice, Profile, Device
from sso.auth.utils import get_qrcode_data_url, totp_digits, get_device_classes_for_user
from sso.forms import bootstrap


class DeviceUpdateForm(ModelForm):
    class Meta:
        model = Device
        fields = ['name']
        widgets = {'name': bootstrap.TextInput()}


class CredentialSetupForm(forms.Form):
    name = forms.CharField(max_length=255, required=False, widget=bootstrap.TextInput(), help_text=_("The human-readable name of this device."))


class AddU2FForm(CredentialSetupForm):
    u2f_response = forms.CharField(label=_('Response'), widget=forms.HiddenInput())
    u2f_request = forms.CharField(label=_('Request'), widget=forms.HiddenInput())
    state = forms.CharField(label=_('State'), widget=forms.HiddenInput())


class ProfileForm(forms.Form):
    default_device = forms.ChoiceField(required=False, label=_('Default 2nd factor authentication'), widget=bootstrap.RadioSelect())
    delete = forms.IntegerField(required=False)
    is_otp_enabled = forms.NullBooleanField()

    def __init__(self, user, **kwargs):
        initial = kwargs.get('initial', {})
        default_device_id = user.sso_auth_profile.default_device_id if hasattr(user, 'sso_auth_profile') else None
        initial['default_device'] = default_device_id
        kwargs['initial'] = initial
        super().__init__(**kwargs)
        self.fields['default_device'].choices = [(d.device_id, d.default_name()) for d in get_device_classes_for_user(user)]
        self.user = user

    def update_profile(self, **values):
        # save() instead of update(), which sends no signal for the sync to Keycloak
        for profile in Profile.objects.filter(user=self.user):
            for name, value in values.items():
                setattr(profile, name, value)
            profile.save(update_fields=list(values))

    def save(self):
        default_device = self.cleaned_data.get('default_device')
        delete = self.cleaned_data.get('delete')
        is_otp_enabled = self.cleaned_data.get('is_otp_enabled')

        if is_otp_enabled is not None:
            if is_otp_enabled:
                if Profile.objects.filter(user=self.user).exists():
                    self.update_profile(is_otp_enabled=True)
                else:
                    device = Device.objects.filter(user=self.user).first()
                    if device:
                        Profile.objects.create(user=self.user, default_device=device, is_otp_enabled=True)
            else:
                self.update_profile(is_otp_enabled=False)

        if default_device:
            if not hasattr(self.user, 'sso_auth_profile'):
                Profile.objects.create(user=self.user, default_device_id=default_device)
            else:
                self.update_profile(default_device_id=default_device)

        if delete is not None:
            Device.objects.filter(user=self.user, id=delete).delete()
            default_device = get_default_device_cls(self.user)
            default_device_id = None if default_device is None else default_device.device_id
            if hasattr(self.user, 'sso_auth_profile'):
                profile = Profile.objects.get(user=self.user)
                if default_device is None:
                    profile.delete()
                else:
                    if profile.default_device_id != default_device_id:
                        profile.default_device_id = default_device_id
                        profile.save()


class TOTPDeviceForm(CredentialSetupForm):
    token = forms.CharField(label=_("One-time code"),
                            min_length=totp_digits(),
                            max_length=totp_digits(),
                            widget=bootstrap.TextInput(attrs={
                                'autofocus': True,
                                'autocomplete': 'one-time-code',
                                'class': 'form-control-lg',
                                'pattern': "\\d{6,6}"
                            }))
    key = forms.CharField(label=_('Key'), widget=forms.HiddenInput())

    error_messages = {
        'invalid_token': _('Invalid token value: %(token)s.'),
    }

    def __init__(self, user, issuer, **kwargs):
        super().__init__(**kwargs)
        self.digits = totp_digits()
        self.user = user
        self.issuer = issuer
        self.device = None

    @property
    def b32key(self):
        key = self.data.get('key', self.initial['key'])
        rawkey = unhexlify(key.encode('ascii'))
        b32key = b32encode(rawkey).decode('utf-8')
        return b32key

    @property
    def b32key_formatted(self):
        n = 4
        return ' '.join([self.b32key[i:i + n] for i in range(0, len(self.b32key), n)])

    @property
    def qr_code(self):
        return get_qrcode_data_url(self.b32key, force_str(self.user), self.issuer)

    def clean(self):
        cd = super().clean()
        if 'token' in cd:
            token = cd.get("token")
            self.device = TOTPDevice(user=self.user, key=cd['key'], digits=self.digits)

            if not self.device.verify_token(token):
                raise forms.ValidationError(self.error_messages['invalid_token'], params={'token': token})

    def save(self):
        self.device.confirmed = True
        self.device.name = self.cleaned_data['name']
        self.device.save()
        if not hasattr(self.user, 'sso_auth_profile'):
            Profile.objects.create(user=self.user, default_device_id=self.device.device_id, is_otp_enabled=True)

        return self.device
