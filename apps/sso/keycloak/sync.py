"""
One-way sync SSO -> Keycloak: the clients of the applications with their roles, the centers as groups, and the users with
their effective roles and centers.

Every function compares first and writes only differences, so it can be repeated at any time. Objects in Keycloak that
don't carry the marker of the SSO are never changed. The functions return the list of changes; a change that starts with
WARNING needs a look by somebody.
"""
import re
from collections import Counter, defaultdict
from functools import cached_property
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils.crypto import salted_hmac
from sso.accounts.models import Application, ApplicationRole
from sso.accounts.models.application import get_applicationrole_ids
from sso.keycloak.client import KeycloakError, KeycloakNotReachable
from sso.keycloak.credentials import password_to_keycloak, totp_to_keycloak
from sso.oauth2.models import CLIENT_ID_FORMAT_DASHED, Client
from sso.organisations.models import AdminRegion, Organisation, OrganisationCountry

# Markers of the objects that belong to the SSO
USER_MARKER = 'sso_managed'
CLIENT_MARKER = 'sso.client'
APPLICATION_MARKER = 'sso.application'
GROUP_MARKER = 'sso_uuid'
# Attribute of a user: fingerprint of the credentials that were transferred last
CREDENTIALS_ATTRIBUTE = 'sso_credentials'

# Realm role: the login flow of Keycloak demands a second factor from the users who have it.
SECOND_FACTOR_ROLE = 'second-factor-required'
# All centers are below this group, so that other groups of the realm are never touched.
CENTERS_GROUP = 'centers'
# More users, clients or groups at once are not disabled or removed: that would rather be a mistake (e.g. the wrong
# database) than a change. keycloak_sync --max-removed allows more.
MAX_REMOVED = 20

# Every client gets these scopes, the others only if it is allowed to use them in the SSO and asks for them.
DEFAULT_SCOPES = {'basic', 'acr'}
OPTIONAL_SCOPES = {'profile', 'email', 'address', 'phone', 'offline_access'}

ROLE_CONTAINER_PREFIX = 'app-'
ROLE_CONTAINER_ID = re.compile(rf'{ROLE_CONTAINER_PREFIX}([0-9a-f]{{32}})')
PAGE_SIZE = 500

# Not the inactive centers, and not those that are managed externally
SYNCED_CENTERS = {'is_active': True, 'association__is_external': False}


def _differs(current, wanted):
    """True if a wanted value is missing or different. Values that only Keycloak knows are ignored."""
    if isinstance(wanted, dict):
        return any(_differs((current or {}).get(key), value) for key, value in wanted.items())
    if isinstance(wanted, list):
        return sorted(current or []) != sorted(wanted)
    return (current or '') != (wanted or '')


def _pages(admin, path, **params):
    first = 0
    while True:
        page = admin.get(path, first=first, max=PAGE_SIZE, **params)
        yield from page
        if len(page) < PAGE_SIZE:
            return
        first += PAGE_SIZE


def _created_id(response):
    return response.headers['Location'].rsplit('/', 1)[1]


class Lookup:
    """
    What the sync of a user needs from Keycloak besides the user. Loaded when it is needed for the first time, and only once:
    a full sync uses the same Lookup for all users.
    """

    def __init__(self, admin):
        self._admin = admin
        self._applications = {}

    def get_application(self, uuid):
        """{'id': id of the role container, 'roles': {name: role}}, or None"""
        if uuid not in self._applications:
            container = _find_role_container(self._admin, uuid)
            self._applications[uuid] = {
                'id': container['id'],
                'roles': {role['name']: role for role in self._admin.get(f"/clients/{container['id']}/roles")},
            } if container else None
        return self._applications[uuid]

    @cached_property
    def second_factor_role(self):
        return self._admin.get(f'/roles/{SECOND_FACTOR_ROLE}')

    @cached_property
    def groups(self):
        """{uuid hex of the center, region or country: group}"""
        return load_groups(self._admin)[1]


# Applications: a client without any login that only carries the roles. So the roles don't depend on one of the clients
# of the application, which can be deleted.

def _find_role_container(admin, uuid):
    client_id = ROLE_CONTAINER_PREFIX + uuid
    for client in admin.get('/clients', clientId=client_id):
        if client.get('attributes', {}).get(APPLICATION_MARKER) != uuid:
            raise KeycloakError(f'client {client_id} exists, but is not managed by the SSO')
        return client
    return None


def role_container_id(application):
    return ROLE_CONTAINER_PREFIX + application.uuid.hex


def sync_application(admin, application):
    changes = []
    client_id = role_container_id(application)
    wanted = {
        'clientId': client_id,
        'name': f'{application.title} (roles)',
        'enabled': application.is_active,
        'publicClient': False,
        'standardFlowEnabled': False,
        'implicitFlowEnabled': False,
        'directAccessGrantsEnabled': False,
        'serviceAccountsEnabled': False,
        'fullScopeAllowed': False,
        'attributes': {APPLICATION_MARKER: application.uuid.hex},
    }
    current = _find_role_container(admin, application.uuid.hex)
    if current is None:
        pk = _created_id(admin.realm('POST', '/clients', json=wanted))
        changes.append('application created')
    else:
        pk = current['id']
        if _differs(current, wanted):
            admin.realm('PUT', f'/clients/{pk}', json=_merge(current, wanted))
            changes.append('application updated')

    path = f'/clients/{pk}/roles'
    existing = {role['name'] for role in admin.get(path)}
    names = set(application.applicationrole_set.values_list('role__name', flat=True))
    for name in sorted(names - existing):
        admin.realm('POST', path, json={'name': name})
        changes.append(f'role {name} created')
    # That also takes the role from the users.
    for name in sorted(existing - names):
        admin.realm('DELETE', f"{path}/{quote(name, safe='')}")
        changes.append(f'role {name} removed')
    return changes


def _merge(current, wanted):
    """For PUT: keep the values that only Keycloak knows."""
    return {**current, **wanted, 'attributes': {**current.get('attributes', {}), **wanted['attributes']}}


# Clients

def get_keycloak_client_id(client):
    """The notation that the client uses in the SSO, so that it can keep its configuration."""
    return str(client.uuid) if client.client_id_format == CLIENT_ID_FORMAT_DASHED else client.uuid.hex


def _is_only_scheme(uri):
    """e.g. "com.example.app://", Keycloak rejects the whole client because of it. "com.example.app:/" is supported."""
    return uri.endswith('://')


def client_representation(client):
    is_confidential = client.type in ('web', 'service')
    redirect_uris = sorted(set(client.redirect_uris.split()))  # Keycloak drops duplicates
    if any('*' in uri for uri in redirect_uris):
        # The SSO compares the whole address, for Keycloak it is a wildcard.
        raise ValueError('a redirect uri with * is not supported')
    redirect_uris = [uri for uri in redirect_uris if not _is_only_scheme(uri)]
    post_logout_redirect_uris = client.post_logout_redirect_uris.split()
    if any('*' in uri for uri in post_logout_redirect_uris):
        raise ValueError('a post logout redirect uri with * is not supported')
    is_active = client.is_active and (client.application is None or client.application.is_active)
    representation = {
        'clientId': get_keycloak_client_id(client),
        'name': client.name,
        'enabled': is_active,
        'publicClient': not is_confidential,
        # The implicit flow is not taken over, such a client has to change to the code flow.
        'standardFlowEnabled': client.type != 'service',
        'implicitFlowEnabled': False,
        'directAccessGrantsEnabled': False,
        'serviceAccountsEnabled': client.type == 'service',
        # without it a token has only the roles of the own application
        'fullScopeAllowed': False,
        'redirectUris': redirect_uris,
        'attributes': {
            CLIENT_MARKER: client.uuid.hex,
            'post.logout.redirect.uris': '##'.join(uri for uri in post_logout_redirect_uris
                                                   if '#' not in uri and not _is_only_scheme(uri)),
            'pkce.code.challenge.method': 'S256' if client.force_using_pkce else '',
            'oauth2.device.authorization.grant.enabled': str(client.device_authorization_grant).lower(),
        },
    }
    if is_confidential:
        representation['secret'] = client.client_secret
    return representation


def roles_mapper(application):
    """The roles of the application as a list in the claim "roles"."""
    return {
        'name': 'roles',
        'protocol': 'openid-connect',
        'protocolMapper': 'oidc-usermodel-client-role-mapper',
        'config': {'usermodel.clientRoleMapping.clientId': role_container_id(application), 'claim.name': 'roles',
                   'multivalued': 'true', 'jsonType.label': 'String', 'id.token.claim': 'true',
                   'access.token.claim': 'true'},
    }


def sync_client(admin, client):
    """The application of the client has to be synced before."""
    if client.type not in ('web', 'native', 'javascript', 'service'):
        raise ValueError(f'client type {client.type} is not supported')
    changes = []
    wanted = client_representation(client)
    current = _find_client(admin, client)
    if current is None:
        # The mapper is part of the creation: a client without it would silently log in everybody without roles.
        mappers = [roles_mapper(client.application)] if client.application else []
        pk = _created_id(admin.realm('POST', '/clients', json={**wanted, 'protocolMappers': mappers}))
        changes.append('client created')
        current = admin.get(f'/clients/{pk}')
    elif _differs(current, wanted):
        admin.realm('PUT', f"/clients/{current['id']}", json=_merge(current, wanted))
        changes.append('client updated')
    # Keycloak rejects the whole client because of such an address. It is only needed when the client itself moves to
    # Keycloak, so a note is enough, and only when something was written.
    if changes and '#' in client.post_logout_redirect_uris:
        changes.append('post logout redirect uris with # left out, Keycloak does not support them')
    only_scheme = {uri for uri in (client.redirect_uris + ' ' + client.post_logout_redirect_uris).split() if _is_only_scheme(uri)}
    if changes and only_scheme:
        changes.append(f"{', '.join(sorted(only_scheme))} left out, Keycloak does not support an address that is only a scheme")

    path = f"/clients/{current['id']}"
    changes += _sync_mapper(admin, path, current, client.application)
    changes += _sync_scopes(admin, path, set(client.scopes.split()))
    if client.application:
        changes += _sync_role_scope(admin, path, client.application)
    if client.type == 'service' and client.user:
        changes += _sync_service_account(admin, path, client.user)
    return changes


def _find_client(admin, client):
    # By the marker, not by the client id: its notation can change. Both notations are possible.
    for client_id in (client.uuid.hex, str(client.uuid)):
        for current in admin.get('/clients', clientId=client_id):
            if current.get('attributes', {}).get(CLIENT_MARKER) != client.uuid.hex:
                raise KeycloakError(f'client {client_id} exists, but is not managed by the SSO')
            return current
    return None


def _sync_mapper(admin, path, current, application):
    existing = next((m for m in current.get('protocolMappers', []) if m['name'] == 'roles'), None)
    wanted = roles_mapper(application) if application else None
    if wanted and existing is None:
        admin.realm('POST', f'{path}/protocol-mappers/models', json=wanted)
    elif wanted and _differs(existing, wanted):
        admin.realm('PUT', f"{path}/protocol-mappers/models/{existing['id']}", json={**wanted, 'id': existing['id']})
    elif existing and wanted is None:
        admin.realm('DELETE', f"{path}/protocol-mappers/models/{existing['id']}")
    else:
        return []
    return ['claim roles updated']


def _sync_scopes(admin, path, allowed):
    changes = []
    available = None
    for kind, wanted in (('default', DEFAULT_SCOPES), ('optional', OPTIONAL_SCOPES & allowed)):
        current = {scope['name']: scope['id'] for scope in admin.get(f'{path}/{kind}-client-scopes')}
        for name in sorted(current.keys() - wanted):
            admin.realm('DELETE', f'{path}/{kind}-client-scopes/{current[name]}')
        for name in sorted(wanted - current.keys()):
            if available is None:
                available = {scope['name']: scope['id'] for scope in admin.get('/client-scopes')}
            admin.realm('PUT', f'{path}/{kind}-client-scopes/{available[name]}')
        if current.keys() != wanted:
            changes.append(f"{kind} scopes: {' '.join(sorted(wanted))}")
    return changes


def _sync_role_scope(admin, path, application):
    """The roles of the application only get into the tokens of the client if they are in its scope."""
    container = _find_role_container(admin, application.uuid.hex)
    if container is None:
        raise KeycloakError(f'application {application.uuid.hex} is missing in Keycloak')
    path = f"{path}/scope-mappings/clients/{container['id']}"
    missing = admin.get(f'{path}/available')
    if not missing:
        return []
    admin.realm('POST', path, json=missing)
    return [f"roles in scope: {' '.join(sorted(role['name'] for role in missing))}"]


def _sync_service_account(admin, path, user):
    account = admin.get(f'{path}/service-account-user')
    return _sync_roles(admin, account['id'], user, Lookup(admin))


def disable_client(admin, client_id):
    """
    A client or an application that was deleted in the SSO. It is only disabled: that works at once, and a mistake can be
    undone.
    """
    changes = []
    for current in admin.get('/clients', clientId=client_id):
        attributes = current.get('attributes', {})
        if current['enabled'] and (CLIENT_MARKER in attributes or APPLICATION_MARKER in attributes):
            admin.realm('PUT', f"/clients/{current['id']}", json={**current, 'enabled': False})
            changes.append(f'client {client_id} disabled, it does not exist in the SSO')
    return changes


def disable_missing_clients(admin, max_removed=MAX_REMOVED):
    # Keycloak first: what is created in the meantime must not look like deleted
    managed = [(c['clientId'], c['attributes'].get(CLIENT_MARKER), c['attributes'].get(APPLICATION_MARKER))
               for c in _pages(admin, '/clients') if c['enabled'] and 'attributes' in c]
    clients = {uuid.hex for uuid in Client.objects.values_list('uuid', flat=True)}
    applications = {uuid.hex for uuid in Application.objects.values_list('uuid', flat=True)}
    missing = [client_id for client_id, client, application in managed
               if (client and client not in clients) or (application and application not in applications)]
    _check_removed(missing, max_removed, 'clients')
    return [change for client_id in missing for change in disable_client(admin, client_id)]


def _check_removed(missing, max_removed, name):
    if len(missing) > max_removed:
        raise KeycloakError(f'{len(missing)} {name} are not in the SSO any more. Nothing was removed, please check. '
                            f'If it is correct: keycloak_sync --max-removed {len(missing)}')


# Centers: country > region (if there is one) > center

def load_groups(admin):
    """(id of CENTERS_GROUP, {uuid hex of the center, region or country in the SSO: group})"""
    root = next((g for g in admin.get('/groups', search=CENTERS_GROUP, exact='true') if g['name'] == CENTERS_GROUP), None)
    root_id = root['id'] if root else _created_id(admin.realm('POST', '/groups', json={'name': CENTERS_GROUP}))
    groups = {}

    def load_children(parent):
        for group in list(_pages(admin, f'/groups/{parent}/children', briefRepresentation='false')):
            uuid = _get_group_uuid(group)
            if uuid:
                groups[uuid] = {'id': group['id'], 'name': group['name'], 'parent': parent}
            if group.get('subGroupCount', 0):
                load_children(group['id'])

    load_children(root_id)
    return root_id, groups


def _get_group_uuid(group):
    return group.get('attributes', {}).get(GROUP_MARKER, [None])[0]


def _get_wanted_groups():
    """
    [(uuid hex, name, uuid hex of the parent or None)], parents first. A center without a region is directly below its
    country, one without a country directly below CENTERS_GROUP. Only what is active, and not what is managed externally.
    """
    organisations = list(Organisation.objects.filter(**SYNCED_CENTERS)
                         .select_related('admin_region', 'organisation_country').order_by('pk'))
    regions = {r.pk: r for r in AdminRegion.objects.filter(is_active=True).select_related('organisation_country')}
    countries = {c.pk: c for c in OrganisationCountry.objects.filter(is_active=True, association__is_external=False)}

    def country_uuid(pk):
        return countries[pk].uuid.hex if pk in countries else None

    wanted = [(country.uuid.hex, str(country), None) for country in countries.values()]
    wanted += [(region.uuid.hex, region.name, country_uuid(region.organisation_country_id)) for region in regions.values()
               if region.organisation_country_id in countries]
    for organisation in organisations:
        region = regions.get(organisation.admin_region_id)
        if region and region.organisation_country_id in countries:
            parent = region.uuid.hex
        else:
            parent = country_uuid(organisation.organisation_country_id)
        wanted.append((organisation.uuid.hex, organisation.name, parent))

    # Keycloak does not allow two groups with the same name below the same parent, the SSO does. All of them get the suffix,
    # not only the later ones, so that nobody takes the one without a suffix for the only one.
    siblings = Counter((parent, name) for _, name, parent in wanted)
    return [(uuid, _unique_name(name, uuid) if siblings[parent, name] > 1 else name, parent) for uuid, name, parent in wanted]


def _unique_name(name, uuid):
    return f'{name} ({uuid[:8]})'


def sync_groups(admin, max_removed=MAX_REMOVED):
    changes = []
    root_id, groups = load_groups(admin)
    wanted = _get_wanted_groups()
    removed = groups.keys() - {uuid for uuid, _, _ in wanted}
    _release_names(admin, groups, removed, {name for _, name, _ in wanted})
    for uuid, name, parent_uuid in wanted:
        if parent_uuid and parent_uuid not in groups:
            changes.append(f'WARNING group {name} was not created, its parent is missing')
            continue
        parent = groups[parent_uuid]['id'] if parent_uuid else root_id
        try:
            changes += _sync_group(admin, groups, uuid, name, parent)
        except KeycloakNotReachable:
            raise
        except KeycloakError as e:  # e.g. a name that another group still has
            changes.append(f'WARNING group {name}: {e}')

    if removed and any(change.startswith('WARNING') for change in changes):
        # A center that could not be moved would be removed together with its old parent.
        return changes + ['WARNING no groups were removed because of the problems above']
    _check_removed(removed, max_removed, 'groups')
    for uuid in removed:
        group = groups[uuid]
        # Keycloak removes the groups below as well. Those that still exist in the SSO were moved before.
        try:
            admin.realm('DELETE', f"/groups/{group['id']}")
        except KeycloakError as e:
            if e.status_code != 404:  # 404: removed with its parent
                raise
        changes.append(f"group {group['name']} removed")
    return changes


def _release_names(admin, groups, removed, wanted_names):
    """
    Old groups are removed last, because groups below them may have to be moved first. Until then they must not block their
    name, e.g. for a center that was deleted and created again.
    """
    for uuid in removed:
        group = groups[uuid]
        if group['name'] in wanted_names:
            name = _unique_name(group['name'], uuid)
            admin.realm('PUT', f"/groups/{group['id']}", json={'name': name, 'attributes': {GROUP_MARKER: [uuid]}})
            group['name'] = name


def _sync_group(admin, groups, uuid, name, parent):
    changes = []
    group = groups.get(uuid)
    representation = {'name': name, 'attributes': {GROUP_MARKER: [uuid]}}
    if group is None:
        pk = _created_id(admin.realm('POST', f'/groups/{parent}/children', json=representation))
        groups[uuid] = {'id': pk, 'name': name, 'parent': parent}
        return [f'group {name} created']
    if group['name'] != name and group['parent'] != parent:
        # The new name may be taken below the old parent and the old name below the new parent.
        temporary_name = _unique_name(name, uuid)
        admin.realm('PUT', f"/groups/{group['id']}", json={**representation, 'name': temporary_name})
        _move_group(admin, group, temporary_name, parent)
        changes.append(f'group {name} moved')
    if group['name'] != name:
        admin.realm('PUT', f"/groups/{group['id']}", json=representation)
        changes.append(f"group {group['name']} renamed to {name}")
        group['name'] = name
    if group['parent'] != parent:
        _move_group(admin, group, name, parent)
        changes.append(f'group {name} moved')
    return changes


def _move_group(admin, group, name, parent):
    # an existing id moves the group with its members
    admin.realm('POST', f'/groups/{parent}/children', json={'id': group['id'], 'name': name})
    group['parent'] = parent


# Users

def user_representation(user):
    email = user.primary_email()
    return {
        'username': user.username.lower(),  # Keycloak only knows lower case usernames
        'email': email.email.lower() if email else '',
        'emailVerified': bool(email and email.confirmed),
        'firstName': user.first_name,
        'lastName': user.last_name,
        'enabled': user.is_active,
        'attributes': {USER_MARKER: ['true']},
    }


def _is_otp_enabled(user):
    return hasattr(user, 'sso_auth_profile') and user.sso_auth_profile.is_otp_enabled


def _totp_devices(user):
    # Keycloak always asks for an OTP device that exists. Somebody who has switched off the second factor may not have
    # the device any more, so it must not come back with the import.
    from sso.auth.models import TOTPDevice
    return list(TOTPDevice.objects.filter(user=user, confirmed=True)) if _is_otp_enabled(user) else []


def user_credentials(user):
    credentials = [password_to_keycloak(user.password)]
    labels = set()
    for device in _totp_devices(user):
        credential = totp_to_keycloak(device)
        # Keycloak rejects a user with two devices of the same name
        if credential['userLabel'] in labels:
            credential['userLabel'] += f' ({device.pk})'
        labels.add(credential['userLabel'])
        credentials.append(credential)
    return [credential for credential in credentials if credential]


def is_second_factor_required(user):
    """
    Administrators, and users whose second factor can't be imported (passkey or security key): without the role they would
    log in with only the password from now on.
    """
    return bool(user.is_mfa_required or (_is_otp_enabled(user) and not _totp_devices(user)))


def get_wanted_roles(user):
    wanted = defaultdict(set)
    # not get_applicationroles(): it is memoized on the user and would hide a change
    roles = ApplicationRole.objects.filter(id__in=get_applicationrole_ids(user.id)).select_related('application', 'role')
    for application_role in roles:
        wanted[application_role.application.uuid.hex].add(application_role.role.name)
    return wanted


def sync_user(admin, user, lookup):
    changes = []
    user_id = str(user.uuid)
    wanted = user_representation(user)
    credentials = user_credentials(user)
    fingerprint = salted_hmac('sso.keycloak.credentials', repr(credentials), algorithm='sha256').hexdigest()
    current = admin.get_or_none(f'/users/{user_id}')
    if current is None:
        # Always with the credentials: they would be missing for good if the login changed to Keycloak now.
        wanted['attributes'][CREDENTIALS_ATTRIBUTE] = [fingerprint]
        # POST /users ignores the id, only the partial import keeps it. But it doesn't give the default roles, without them
        # the user can't use the account console.
        default_role = f'default-roles-{settings.SSO_KEYCLOAK_REALM.lower()}'
        result = admin.realm('POST', '/partialImport', json={'ifResourceExists': 'FAIL', 'users': [
            {**wanted, 'id': user_id, 'credentials': credentials, 'realmRoles': [default_role]}]}).json()
        if result.get('added') != 1:
            raise KeycloakError(f'user {user_id} was not created: {result}')
        changes.append(f'user created with {len(credentials)} credentials')
    elif current.get('attributes', {}).get(USER_MARKER) != ['true']:
        raise KeycloakError(f'user {user_id} exists, but is not managed by the SSO')
    else:
        if _differs(current, wanted):
            admin.realm('PUT', f'/users/{user_id}', json=_merge(current, wanted))
            changes.append('user updated')
            if current['enabled'] and not wanted['enabled']:
                _end_sessions(admin, user_id)
        # Until the login is at Keycloak, the password and the devices are changed in the SSO. From then on they belong to
        # Keycloak.
        if not settings.SSO_KEYCLOAK_LOGIN and current['attributes'].get(CREDENTIALS_ATTRIBUTE) != [fingerprint]:
            _replace_credentials(admin, user_id, _merge(current, wanted), credentials, fingerprint)
            changes.append(f'{len(credentials)} credentials transferred')

    changes += _sync_roles(admin, user_id, user, lookup)
    changes += _sync_second_factor(admin, user_id, user, lookup)
    changes += _sync_centers(admin, user_id, user, lookup)
    return changes


def _replace_credentials(admin, user_id, representation, credentials, fingerprint):
    for current in admin.get(f'/users/{user_id}/credentials'):
        if current['type'] in ('password', 'otp'):  # not the passkeys that were set up in Keycloak
            admin.realm('DELETE', f"/users/{user_id}/credentials/{current['id']}")
    # The fingerprint is written together with the credentials: if this fails, the next sync does it again.
    attributes = {**representation['attributes'], CREDENTIALS_ATTRIBUTE: [fingerprint]}
    admin.realm('PUT', f'/users/{user_id}', json={**representation, 'attributes': attributes, 'credentials': credentials})
    _end_sessions(admin, user_id)


def _end_sessions(admin, user_id):
    admin.realm('POST', f'/users/{user_id}/logout')


def _sync_roles(admin, user_id, user, lookup):
    """user_id is the user in Keycloak: for a service account it is not the id of the user in the SSO."""
    changes = []
    mappings = admin.get(f'/users/{user_id}/role-mappings').get('clientMappings', {})
    current_roles = {match[1]: {role['name'] for role in mapping['mappings']} for client_id, mapping in mappings.items()
                     if (match := ROLE_CONTAINER_ID.fullmatch(client_id))}
    wanted_roles = get_wanted_roles(user)
    for uuid in sorted(wanted_roles.keys() | current_roles.keys()):
        wanted, current = wanted_roles.get(uuid, set()), current_roles.get(uuid, set())
        if wanted == current:
            continue
        application = lookup.get_application(uuid)
        if application is None:
            changes.append(f'WARNING application {uuid} is missing in Keycloak')
            continue
        roles = application['roles']
        for name in sorted(wanted - roles.keys()):
            changes.append(f'WARNING role {uuid}/{name} is missing in Keycloak')
        path = f"/users/{user_id}/role-mappings/clients/{application['id']}"
        added, removed = sorted((wanted & roles.keys()) - current), sorted(current - wanted)
        if added:
            admin.realm('POST', path, json=[roles[name] for name in added])
            changes.append(f"roles added: {', '.join(added)}")
        if removed:
            admin.realm('DELETE', path, json=[roles[name] for name in removed])
            changes.append(f"roles removed: {', '.join(removed)}")
    return changes


def _sync_second_factor(admin, user_id, user, lookup):
    path = f'/users/{user_id}/role-mappings/realm'
    has_role = any(current['name'] == SECOND_FACTOR_ROLE for current in admin.get(path))
    is_required = is_second_factor_required(user)
    if is_required and not has_role:
        # The role only takes effect at the next login, so the sessions have to end. Before and after: if the second call
        # fails, nobody is left with the role and a session from a time long before.
        _end_sessions(admin, user_id)
        admin.realm('POST', path, json=[lookup.second_factor_role])
        _end_sessions(admin, user_id)
        return ['second factor is mandatory']
    if has_role and not is_required:
        admin.realm('DELETE', path, json=[lookup.second_factor_role])
        return ['second factor is optional']
    return []


def _sync_centers(admin, user_id, user, lookup):
    changes = []
    centers = Organisation.objects.filter(membership__user=user, **SYNCED_CENTERS)
    wanted = {center.uuid.hex: center.name for center in centers}
    # Groups without the marker don't belong to the SSO.
    current = {_get_group_uuid(group): group for group in
               _pages(admin, f'/users/{user_id}/groups', briefRepresentation='false') if _get_group_uuid(group)}
    for uuid in sorted(wanted.keys() - current.keys()):
        if uuid not in lookup.groups:
            changes.append(f'WARNING center {wanted[uuid]} is missing in Keycloak')
            continue
        admin.realm('PUT', f"/users/{user_id}/groups/{lookup.groups[uuid]['id']}")
        changes.append(f'center added: {wanted[uuid]}')
    for uuid in sorted(current.keys() - wanted.keys()):
        admin.realm('DELETE', f"/users/{user_id}/groups/{current[uuid]['id']}")
        changes.append(f"center removed: {current[uuid]['name']}")
    return changes


def require_second_factor(admin, user):
    """The next login at Keycloak demands a second factor. Without need for it the next sync takes the role back."""
    role = admin.get(f'/roles/{SECOND_FACTOR_ROLE}')
    admin.realm('POST', f'/users/{user.uuid}/role-mappings/realm', json=[role])


def reset_second_factor(admin, user):
    """
    Ends the sessions and removes all one-time password devices, security keys and passkeys, e.g. after a lost phone.
    Returns the number of removed devices. If it breaks off it can be repeated.
    """
    current = admin.get_or_none(f'/users/{user.uuid}')
    if current is None or current.get('attributes', {}).get(USER_MARKER) != ['true']:
        raise ValueError(f'user {user.uuid} does not exist in Keycloak, or is not managed by the SSO')
    _end_sessions(admin, user.uuid)
    devices = [c for c in admin.get(f'/users/{user.uuid}/credentials') if c['type'] in ('otp', 'webauthn', 'webauthn-passwordless')]
    for device in devices:
        try:
            admin.realm('DELETE', f"/users/{user.uuid}/credentials/{device['id']}")
        except KeycloakError as e:
            if e.status_code != 404:  # 404: removed by a second click at the same time
                raise
    return len(devices)


def send_password_email(admin, user):
    """Keycloak sends the user a mail with a link to set a new password."""
    admin.realm('PUT', f'/users/{user.uuid}/execute-actions-email', json=['UPDATE_PASSWORD'],
                params={'client_id': settings.SSO_KEYCLOAK_CLIENT_ID, 'lifespan': settings.PASSWORD_RESET_TIMEOUT})


def disable_user(admin, uuid):
    """A user that was deleted in the SSO"""
    current = admin.get_or_none(f'/users/{uuid}')
    if current is None or not current['enabled'] or current.get('attributes', {}).get(USER_MARKER) != ['true']:
        return []
    admin.realm('PUT', f'/users/{uuid}', json={**current, 'enabled': False})
    _end_sessions(admin, uuid)
    return [f'user {uuid} disabled, it does not exist in the SSO']


def disable_missing_users(admin, max_removed=MAX_REMOVED):
    # Keycloak first: what is created in the meantime must not look like deleted
    managed = [user['id'] for user in _pages(admin, '/users', q=f'{USER_MARKER}:true', enabled='true')]
    uuids = {str(uuid) for uuid in get_user_model().objects.values_list('uuid', flat=True)}
    missing = [uuid for uuid in managed if uuid not in uuids]
    _check_removed(missing, max_removed, 'users')
    return [change for uuid in missing for change in disable_user(admin, uuid)]
