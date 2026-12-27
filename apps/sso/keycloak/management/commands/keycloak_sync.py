import logging
import time
from collections import Counter

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from sso.accounts.models import Application
from sso.keycloak import sync
from sso.keycloak.client import KeycloakAdmin, KeycloakError, KeycloakNotReachable
from sso.oauth2.models import Client

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = 'Syncs applications with their roles, role profiles, clients, centers and users to Keycloak. Can be repeated, only ' \
           'differences are written. Passwords and TOTP devices are included until SSO_KEYCLOAK_LOGIN is enabled.'

    def add_arguments(self, parser):
        parser.add_argument('--username', action='append', help='only this user, can be repeated')
        parser.add_argument('--limit', type=int, help='only the first users')
        parser.add_argument('--max-removed', type=int, default=sync.MAX_REMOVED,
                            help='stop if more users, clients, role profiles or groups than this would be disabled or removed at once')

    def handle(self, *args, **options):
        admin = KeycloakAdmin()
        started_at = time.monotonic()
        self.counter = Counter()
        try:
            self.sync_all(admin, options)
        except KeycloakNotReachable as e:
            raise CommandError(f'The sync was stopped: {e}')
        self.stdout.write(f'{dict(self.counter)} in {time.monotonic() - started_at:.1f} s')
        if self.counter['failed'] or self.counter['warnings']:
            raise CommandError('The sync is not complete, see above.')

    def sync_all(self, admin, options):
        max_removed = options['max_removed']
        # first, a new client or application may have the same name
        self.run('deleted clients', sync.disable_missing_clients, admin, max_removed)
        clients = Client.objects.select_related('application', 'user')
        # all applications before the clients: the service account of a client can have roles of other applications
        for application in self.fresh(Application.objects.all()):
            self.run(application.title, sync.sync_application, admin, application)
        lookup = sync.Lookup(admin)
        self.run('role profiles', sync.sync_role_profiles, admin, lookup, max_removed)
        for client in self.fresh(clients):
            self.run(client.name, sync.sync_client, admin, client, lookup)
        self.run('centers', sync.sync_groups, admin, max_removed)
        for client in self.fresh(clients.filter(type='service')):
            self.run(client.name, sync.sync_user_reader, admin, client, lookup)

        users = get_user_model().objects.filter(is_service=False).select_related('sso_auth_profile')
        if options['username']:
            users = users.filter(username__in=options['username'])
        for user in self.fresh(users, options['limit']):
            self.run(user.pk, sync.sync_user, admin, user, lookup)
        self.run('deleted users', sync.disable_missing_users, admin, max_removed)
        if settings.SSO_KEYCLOAK_LOGIN:
            for user in sync.users_with_ended_sessions():
                self.run(user.pk, sync.check_password_date, admin, user)

    @staticmethod
    def fresh(queryset, limit=None):
        """
        Reads every object just before it is synced. A full sync takes minutes: with data from its start it would undo what
        was changed and synced in the meantime, e.g. enable a deactivated user again.
        """
        for pk in list(queryset.order_by('pk').values_list('pk', flat=True)[:limit]):
            instance = queryset.filter(pk=pk).first()
            if instance:
                yield instance

    def run(self, name, function, *args):
        """One broken object must not stop the sync of the others."""
        try:
            changes = function(*args)
        except KeycloakNotReachable:
            raise
        except (KeycloakError, ValueError) as e:
            self.stderr.write(f'{name}: {e}')
            self.counter['failed'] += 1
            return
        except Exception as e:
            logger.exception('Keycloak sync, %s failed', name)
            self.stderr.write(f'{name}: {e.__class__.__name__}')
            self.counter['failed'] += 1
            return
        for change in changes:
            self.stdout.write(f'{name}: {change}')
        self.counter['warnings'] += sum(change.startswith('WARNING') for change in changes)
        self.counter['changed' if changes else 'unchanged'] += 1
