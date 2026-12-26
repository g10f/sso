import json
from uuid import UUID

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_naive
from sso.auth.models import Device, Profile, TOTPDevice
from sso.keycloak.credentials import password_from_keycloak, totp_from_keycloak


class Command(BaseCommand):
    help = 'Way back: takes the passwords and TOTP devices that were changed in Keycloak from a realm export ' \
           '(kc.sh export --users same_file) into the SSO, and removes the TOTP devices that were removed there. Without --apply nothing is written.'

    def add_arguments(self, parser):
        parser.add_argument('export_file')
        parser.add_argument('--since', required=True, help='time when SSO_KEYCLOAK_LOGIN was enabled, ISO 8601 with time zone')
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        since = parse_datetime(options['since'])
        if since is None or is_naive(since):
            raise CommandError('--since must be a date and time with a time zone, e.g. 2030-01-31T20:00:00+01:00')
        since_ms = since.timestamp() * 1000
        with open(options['export_file']) as f:
            exported_users = json.load(f)['users']
        self.has_errors = False

        for exported in exported_users:
            # Keycloak hashes an imported password again at the first login, but keeps the createdDate
            changed = [c for c in exported.get('credentials', []) if c.get('createdDate', 0) >= since_ms]
            # without any credentials the user was never transferred completely
            if not exported.get('credentials') or 'serviceAccountClientId' in exported:
                continue
            user = get_user_model().objects.filter(uuid=UUID(exported['id'])).first()
            if user is None:
                self.error(f"{exported['id']}: not in the SSO")
                continue
            for credential in changed:
                self.take_over(user, credential, options['apply'])
            self.remove_devices(user, exported['credentials'], options['apply'])
        if not options['apply']:
            self.stdout.write('Nothing was written, use --apply.')
        if self.has_errors:
            raise CommandError('Not everything could be taken over, see above.')

    def error(self, message):
        self.stderr.write(message)
        self.has_errors = True

    def remove_devices(self, user, credentials, apply):
        """A lost device that was removed in Keycloak must not be valid in the SSO again."""
        if not Profile.objects.filter(user=user, is_otp_enabled=True).exists():
            return  # the devices were not transferred
        try:
            keys = {totp_from_keycloak(c)['key'] for c in credentials if c['type'] == 'otp'}
        except (KeyError, ValueError) as e:
            self.error(f'{user.pk}: {e}')
            return
        # Without the devices the password alone would be enough in the SSO, because the new second factor stays in Keycloak.
        is_replaced = any(c['type'].startswith('webauthn') for c in credentials)
        removed = [d for d in TOTPDevice.objects.filter(user=user, confirmed=True) if d.key.lower() not in keys]
        if removed and is_replaced:
            self.error(f'{user.pk}: the otp device was replaced by a passkey or security key, the old device was kept')
            return
        for device in removed:
            if apply:
                device.delete()
            self.stdout.write(f'{user.pk}: otp removed')
        if removed and apply and not Device.objects.filter(user=user, confirmed=True).exists():
            Profile.objects.filter(user=user).update(is_otp_enabled=False)

    def take_over(self, user, credential, apply):
        try:
            if credential['type'] == 'password':
                encoded = password_from_keycloak(credential)
                if apply:
                    # update() instead of save(): last_modified would start a sync back to Keycloak
                    get_user_model().objects.filter(pk=user.pk).update(password=encoded)
            elif credential['type'] == 'otp':
                values = totp_from_keycloak(credential)
                if apply:
                    with transaction.atomic():
                        if not TOTPDevice.objects.filter(user=user, key=values['key']).exists():
                            TOTPDevice.objects.create(user=user, confirmed=True, name='Keycloak', **values)
                        Profile.objects.update_or_create(user=user, defaults={'is_otp_enabled': True})
            else:
                raise ValueError(f"{credential['type']} can't be taken over")
        except (KeyError, ValueError) as e:
            self.error(f'{user.pk}: {e}')
            return
        self.stdout.write(f"{user.pk}: {credential['type']}")
