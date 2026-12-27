"""
Syncs what a request has changed to Keycloak, right after the response (SSO_KEYCLOAK_SYNC). The user doesn't wait for it,
and several changes of the same object lead to one sync.

It only makes changes arrive faster. What gets lost here (Keycloak is not reachable, changes by a command or with
queryset.update()) is repaired by the regular "manage.py keycloak_sync".
"""
import logging
import threading
from collections import defaultdict

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.signals import request_finished, request_started
from django.db.models.signals import m2m_changed, post_delete, post_save
from sso.accounts.models import Application, ApplicationRole, RoleProfile, UserEmail
from sso.accounts.models.user_data import Membership, UserAddress, UserAttribute, UserPhoneNumber
from sso.auth.models import Profile, TOTPDevice
from sso.keycloak import sync
from sso.keycloak.client import KeycloakAdmin, KeycloakNotReachable
from sso.oauth2.models import Client
from sso.organisations.models import AdminRegion, Organisation, OrganisationCountry

logger = logging.getLogger(__name__)

# More users in one request are left to the regular sync.
MAX_USERS = 20


class Changes(threading.local):
    def __init__(self):
        self.clear()

    def clear(self):
        self.pks = defaultdict(set)  # {model: primary keys}
        self.groups = False
        self.role_profiles = False
        self.deleted_clients = set()  # uuids of clients and applications
        self.deleted_users = set()  # uuids


changes = Changes()


def connect():
    user_model = get_user_model()
    for signal in (post_save, post_delete):
        for model, receiver in ((Client, client_changed), (Application, application_changed),
                                (ApplicationRole, application_role_changed), (user_model, user_changed),
                                (UserEmail, user_data_changed), (Membership, user_data_changed),
                                (UserAddress, user_data_changed), (UserPhoneNumber, user_data_changed),
                                (UserAttribute, user_data_changed), (RoleProfile, role_profile_changed),
                                (Profile, user_data_changed), (TOTPDevice, user_data_changed),
                                (Organisation, group_changed), (AdminRegion, group_changed),
                                (OrganisationCountry, group_changed)):
            signal.connect(receiver, sender=model, dispatch_uid=f'keycloak_{model.__name__}')
    for relation in ('application_roles', 'role_profiles', 'groups', 'user_permissions'):
        m2m_changed.connect(user_m2m_changed, sender=getattr(user_model, relation).through, dispatch_uid=f'keycloak_{relation}')
    m2m_changed.connect(role_profile_roles_changed, sender=RoleProfile.application_roles.through,
                        dispatch_uid='keycloak_role_profile')
    # A request that broke off must not leave anything to the next one in this thread.
    request_started.connect(forget_changes, dispatch_uid='keycloak_request_started')
    request_finished.connect(sync_changes, dispatch_uid='keycloak_request_finished')


def client_changed(instance, signal, **kwargs):
    if signal is post_delete:
        changes.deleted_clients.add(instance.uuid)
    else:
        changes.pks[Client].add(instance.pk)


def application_changed(instance, signal, **kwargs):
    if signal is post_delete:
        changes.deleted_clients.add(instance.uuid)
    else:
        changes.pks[Application].add(instance.pk)


def application_role_changed(instance, **kwargs):
    changes.pks[Application].add(instance.application_id)


def user_changed(instance, signal, update_fields=None, **kwargs):
    if signal is post_delete:
        changes.deleted_users.add(instance.uuid)
    elif not update_fields or not {'last_login', 'last_ip'}.issuperset(update_fields):  # every login saves these two
        changes.pks[get_user_model()].add(instance.pk)


def user_data_changed(instance, **kwargs):
    changes.pks[get_user_model()].add(instance.user_id)


def user_m2m_changed(instance, action, reverse, pk_set, **kwargs):
    if action in ('post_add', 'post_remove', 'post_clear'):
        changes.pks[get_user_model()].update((pk_set or ()) if reverse else [instance.pk])


def role_profile_changed(**kwargs):
    changes.role_profiles = True


def role_profile_roles_changed(instance, action, reverse, pk_set, **kwargs):
    if action in ('post_add', 'post_remove', 'post_clear'):
        changes.role_profiles = True
        # The users have the role of the profile. They are only synced because the change can make somebody an
        # administrator, who needs a second factor.
        profiles = (pk_set or ()) if reverse else [instance.pk]
        users = get_user_model().objects.filter(role_profiles__in=profiles)
        # one more than allowed, so that sync_changes notices that there are too many
        changes.pks[get_user_model()].update(users.values_list('pk', flat=True)[:MAX_USERS + 1])


def group_changed(**kwargs):
    changes.groups = True


def forget_changes(**kwargs):
    changes.clear()


def sync_changes(**kwargs):
    # taken out first, nothing of it must be left to the next request
    pks, groups, role_profiles = changes.pks, changes.groups, changes.role_profiles
    deleted_clients, deleted_users = changes.deleted_clients, changes.deleted_users
    changes.clear()
    if not settings.SSO_KEYCLOAK_SYNC:  # only in tests, otherwise the signals are not connected
        return
    try:
        _sync(pks, groups, role_profiles, deleted_clients, deleted_users)
    except KeycloakNotReachable as e:
        # one message, and no further attempts: this worker process has to answer the next request
        logger.error('Keycloak sync stopped, the regular sync has to repair it: %s', e)


def _sync(pks, groups, role_profiles, deleted_clients, deleted_users):
    applications, clients, users = pks[Application], pks[Client], pks[get_user_model()]
    if len(users) > MAX_USERS:
        logger.info('More than %s users were changed, they are left to the regular sync', MAX_USERS)
        users = set()

    admin = KeycloakAdmin()
    # first, a new client or application may have the same name
    # a rolled back deletion is no deletion
    for model in (Client, Application):
        deleted_clients = deleted_clients - set(model.objects.filter(uuid__in=deleted_clients).values_list('uuid', flat=True))
    for uuid in deleted_clients:
        _run('deleted client', sync.disable_client, admin, uuid)
    # The objects are read again: they may have changed since the signal, or the transaction was rolled back.
    for application in Application.objects.filter(pk__in=applications):
        _run(f'application {application.pk}', sync.sync_application, admin, application)
        # its clients are enabled and disabled with it, and a new role has to get into their scope
        clients.update(application.client_set.values_list('pk', flat=True))
    lookup = sync.Lookup(admin)
    if role_profiles:
        _run('role profiles', sync.sync_role_profiles, admin, lookup)
    # the service account of a client has the roles of this user
    clients.update(Client.objects.filter(user__in=users, type='service').values_list('pk', flat=True))
    for client in Client.objects.filter(pk__in=clients).select_related('application', 'user'):
        _run(f'client {client.pk}', sync.sync_client, admin, client, lookup)
    if groups:
        _run('groups', sync.sync_groups, admin)
    # Which users a service client may read depends on its centers, and with a new or moved center these can be others.
    readers = Client.objects.filter(type='service') if groups else Client.objects.filter(pk__in=clients, type='service')
    for client in readers.select_related('user'):
        _run(f'client {client.pk}', sync.sync_user_reader, admin, client, lookup)
    for user in get_user_model().objects.filter(pk__in=users, is_service=False):
        _run(f'user {user.pk}', sync.sync_user, admin, user, lookup)
    # a rolled back deletion is no deletion
    existing = set(get_user_model().objects.filter(uuid__in=deleted_users).values_list('uuid', flat=True))
    for uuid in deleted_users - existing:
        _run('deleted user', sync.disable_user, admin, uuid)


def _run(name, function, *args):
    """The change is saved in the SSO and the response is sent, so an error can only be reported (mail to the admins)."""
    try:
        for change in function(*args):
            logger.log(logging.ERROR if change.startswith('WARNING') else logging.INFO, 'Keycloak sync, %s: %s', name, change)
    except KeycloakNotReachable:
        raise
    except Exception:  # whatever is wrong with this object, the others still have to be synced
        logger.exception('Keycloak sync, %s failed', name)
