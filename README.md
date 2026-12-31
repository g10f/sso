# SSO

SSO is an **OpenID Connect Identity Provider** with built-in user and organisation
management. It implements OAuth2 / OpenID Connect (authorization code with PKCE,
implicit, hybrid, client credentials and refresh token grants), multi-factor
authentication (TOTP and WebAuthn / FIDO2), and exposes its user and organisation
data through a JSON-LD / Hydra REST API.

It is a [Django](https://www.djangoproject.com/) application and is distributed as a
Docker image (`ghcr.io/g10f/sso`) and a Helm chart.

- **Version:** 5.6.0
- **Runtime:** Python 3.12+ (the official image is built on Python 3.14), Django 5.2,
  PostgreSQL with PostGIS
- **License:** BSD-style, see [LICENSE](LICENSE)

## Features

- **OpenID Connect Provider** with discovery (`/.well-known/openid-configuration`),
  JWKS, UserInfo, token introspection (RFC 7662) and revocation (RFC 7009) endpoints.
- **OAuth2 grants:** authorization code (with PKCE, RFC 7636), implicit, hybrid,
  client credentials and refresh token; device authorization grant (RFC 8628) behind
  the feature flag `SSO_DEVICE_AUTHORIZATION_GRANT`.
- **Signing key rotation** – RSA signing keys are created and rotated automatically
  (`manage.py rotate_signing_keys`).
- **Multi-factor authentication:** TOTP (authenticator apps) and WebAuthn / FIDO2
  (security keys, fingerprint, Windows Hello). MFA can be required for admins.
- **Stateless sessions** stored in signed JWT cookies.
- **User & organisation management:** users, organisations, admin regions, countries,
  country groups and associations, including geo-coordinates (PostGIS).
- **JSON-LD / Hydra API** (`/api/`) with v1 and v2 user endpoints, organisation,
  region, country and application-role resources.
- **Self-registration**, access requests, e-mail confirmation and account recovery.
- **Internationalisation** – ships with translations for ~15 languages.
- **Theming** via a pluggable `SSO_THEME` app.

## Application layout

The Django project lives under `apps/`. The main packages are:

| Package | Responsibility |
| --- | --- |
| `sso.accounts` | User model, profiles, application roles, membership |
| `sso.organisations` | Organisations, admin regions, countries, associations (PostGIS) |
| `sso.oauth2` | OAuth2 / OpenID Connect provider, tokens, signing keys |
| `sso.auth` | Login, TOTP and WebAuthn devices, one-time-password middleware |
| `sso.api` | JSON-LD / Hydra REST API (v1 and v2) |
| `sso.registration` | Self-registration and admin registration workflow |
| `sso.access_requests` | Requesting and extending access to organisations |
| `sso.emails` | Managed e-mail addresses and forwarding |
| `sso.impersonate` | Superuser "log in as" another user |
| `sso.keycloak` | Prototype: login at Keycloak, sync of clients, roles, centers and users to it |
| `l10n` | Countries, currencies and localisation data |

## Quick start with Docker

```bash
docker compose up
```

This starts the SSO app (http://localhost:8000), a PostGIS database and an nginx
container serving uploaded media (http://localhost:8080). The compose file creates a
superuser `admin` / `admin` and loads the initial fixtures.

> The values in `docker-compose.yml` (`SECRET_KEY=123`, `admin/admin`,
> `SSO_USE_HTTPS=False`) are for local development only. **Do not** use them in
> production.

## Run locally (development server)

All `manage.py` commands are run from the `apps/` directory:

```bash
cd apps
./manage.py runserver
```

With SSL (via `runserver_plus` from `django-extensions`; `requirements/dev.txt` contains
`django-extensions`, `Werkzeug` and `pyOpenSSL`):

```python
# apps/sso/settings/local_settings.py
INSTALLED_APPS = INSTALLED_APPS + ['django_extensions']
SSO_USE_HTTPS = True
SSO_DOMAIN = "localhost:8443"
```

```bash
cd apps
./manage.py runserver_plus localhost:8443 --cert-file ../temp/cert
```

## Kubernetes with Helm

[Helm](https://helm.sh) must be installed (see the
[Helm documentation](https://helm.sh/docs)).

```bash
helm repo add g10f https://g10f.github.io/helm-charts
helm repo update            # if the repo was already added earlier
helm install my-sso g10f/sso
helm delete my-sso          # to uninstall
```

## Prepare a development environment

1. Install Python 3.14.
2. Create a virtualenv: `python3 -m venv .venv`
3. Activate it: `source .venv/bin/activate`
4. Install the requirements incl. the dev and test tools: `pip install -r requirements/dev.txt`
5. Install PostgreSQL and PostGIS: `sudo apt install postgresql postgis`
6. Enable the required extensions on `template1`:
   ```bash
   sudo -u postgres psql -c "CREATE EXTENSION IF NOT EXISTS citext;" template1
   sudo -u postgres psql -c "CREATE EXTENSION IF NOT EXISTS postgis;" template1
   ```
7. Create the database user and database:
   ```bash
   sudo -u postgres psql -c "CREATE USER sso CREATEDB PASSWORD 'sso'"
   sudo -u postgres psql -c 'CREATE DATABASE sso OWNER sso'
   ```
8. Change into the app directory: `cd apps`
9. Create the tables: `./manage.py migrate`
10. Create a superuser: `./manage.py createsuperuser`
11. Start the development server: `./manage.py runserver`

## Python dependencies

The direct dependencies are listed in `requirements/base.in`. `requirements/base.txt` (installed in the
Docker image) and `requirements/dev.txt` (the same versions plus the dev and test tools) are generated from
it with [pip-tools](https://github.com/jazzband/pip-tools), with every package pinned. After changing
`base.in`, or to update the packages, run from the repo root:

```bash
pip-compile requirements/base.in      # add --upgrade or --upgrade-package <name>
pip-compile requirements/dev.in
pip-sync requirements/dev.txt
```

## Running the tests

The test tooling (Selenium, locust, etc.) is part of `requirements/dev.txt`.
For the Selenium tests you also need a matching `chromedriver` on your `PATH`
(see `chrome-driver.sh`). Run the suite with:

```bash
cd apps
./manage.py test
```

To run the Selenium tests without a visible browser window (e.g. in CI or over SSH),
set `SELENIUM_HEADLESS=True` (or `1`/`t`). Chrome then starts in headless mode with a 1920×1080 window:

```bash
SELENIUM_HEADLESS=1 ./manage.py test
```

## Management commands

| Command | Description |
| --- | --- |
| `rotate_signing_keys` | Create / rotate the OAuth2 signing keys |
| `cleartokens` | Delete expired authorization codes, device codes, refresh tokens and the list of ended Keycloak sessions |
| `cleanupregistration` | Remove expired self-registration profiles |
| `clean_access_requests` | Remove obsolete access requests |
| `cleanup_users` | Clean up inactive / unconfirmed users |
| `clear_unconfirmed_emails` | Remove unconfirmed e-mail addresses |
| `create_permissions` | Create the custom permissions |
| `add_role` | Add an application role |
| `update_user_language` | Bulk-update the users' language |
| `migrate_pictures` | Re-process stored user pictures |
| `user_count` | Print the number of users (used by the Docker entrypoint) |
| `update_location` / `update_timezone` | Recompute organisation geo data |

## Configuration

Configuration is done through environment variables (see
`apps/sso/settings/defaults.py`). A `local_settings.py` next to the settings module is
loaded if present and can override anything.

### Core

| Name | Default | Description |
| --- | --- | --- |
| `SECRET_KEY` | *(random per start)* | Django secret key – **set this in production** |
| `DEBUG` | `False` | Django debug mode |
| `ALLOWED_HOSTS` | `''` | Comma-separated additional allowed hosts |
| `FORWARDED_ALLOW_IPS` | `*` | Peers gunicorn accepts `X-Forwarded-Proto`/`-Ssl` from, which determine whether `request.is_secure()` is true. Pin it to the proxy address or network wherever that is known. |
| `SSO_DOMAIN` | `localhost:8000` | Public domain of the service |
| `SSO_USE_HTTPS` | `True` | Whether the service is served over HTTPS |
| `SSO_SITE_NAME` | `G10F` | Displayed site name |
| `ROOT_URLCONF` | `sso.urls` | Root URL configuration |
| `SSO_THEME` | `None` | Optional theme app prepended to `INSTALLED_APPS` |
| `SSO_STYLE` | `css/main.min.css` | Stylesheet |
| `SSO_DEFAULT_THEME` | `auto` | Default UI theme (`auto`/`light`/`dark`) |

### Database, cache & Celery

| Name | Default | Description |
| --- | --- | --- |
| `DATABASE_NAME` | `sso` | Database name |
| `DATABASE_USER` | `sso` | Database user |
| `DATABASE_PASSWORD` | `sso` | Database password |
| `DATABASE_HOST` | `localhost` | Database host |
| `DATABASE_CONN_MAX_AGE` | `60` | Persistent connection lifetime (without pooling) |
| `DATABASE_CONN_POOL` | `False` | Enable psycopg connection pooling |
| `CACHES_LOCATION` | `None` | Memcached location(s), comma-separated. The throttling and the lock after 10 failed second factor attempts count in the cache: without a shared cache every worker process counts on its own. |
| `CELERY_BROKER_URL` | `None` | Celery broker URL |
| `CELERY_BROKER_USE_SSL` | `True` | Use SSL for the Celery broker |
| `CELERY_TASK_DEFAULT_QUEUE_TYPE` | `classic` | RabbitMQ type of the task queue: `classic` or `quorum` (replicated; also turns on publisher confirms and a topic exchange) |
| `DATA_UPLOAD_MAX_MEMORY_SIZE` | `2621440` | Max upload size in bytes (2.5 MB) |

### E-mail

| Name | Default | Description |
| --- | --- | --- |
| `EMAIL_HOST` | `localhost` | SMTP host |
| `EMAIL_PORT` | `25` | SMTP port |
| `DEFAULT_FROM_EMAIL` | `gunnar.scherf@gmail.com` | Default sender |
| `SSO_NOREPLY_EMAIL` | `gunnar.scherf@gmail.com` | No-reply sender |
| `SERVER_EMAIL` | `root@localhost` | Error-report sender |
| `EMAIL_SUBJECT_PREFIX` | `[SSO] ` | Subject prefix |
| `SSO_ASYNC_EMAILS` | `False` | Send e-mails asynchronously via Celery |

### Authentication, MFA & security

| Name | Default | Description |
| --- | --- | --- |
| `REGISTRATION_OPEN` | `False` | Allow public self-registration |
| `SSO_PASSWORD_MINIMUM_LENGTH` | `8` | Minimum password length |
| `SESSION_COOKIE_AGE` | `1209600` | Session lifetime in seconds (2 weeks) |
| `SSO_LOGIN_MAX_AGE` | `300` | Max age of the signed login step (seconds) |
| `SSO_ADMIN_MAX_AGE` | `1800` | Re-auth interval for admin pages (30 min) |
| `SSO_ADMIN_ONLY_MFA` | `False` | Only admins may use MFA |
| `SSO_ADMIN_MFA_REQUIRED` | `False` | Require MFA for admins |
| `SSO_TOTP_TOLERANCE` | `2` | Accepted TOTP time-step window |
| `SSO_WEBAUTHN_VERSION` | `FIDO_2_0` | WebAuthn version (`U2F_V2` / `FIDO_2_0`) |
| `SSO_WEBAUTHN_USER_VERIFICATION` | `discouraged` | WebAuthn user verification requirement |
| `SSO_WEBAUTHN_AUTHENTICATOR_ATTACHMENT` | `''` | WebAuthn authenticator attachment |
| `SSO_WEBAUTHN_EXTENSIONS` | `False` | Enable WebAuthn extensions |
| `SSO_WEBAUTHN_CREDPROPS` | `False` | Enable WebAuthn credProps extension |
| `SSO_REFRESH_TOKEN_AGE` | `7776000` | Refresh token lifetime (90 days) |
| `SSO_THROTTLING_DURATION` | `30` | Login throttling window (seconds) |
| `SSO_THROTTLING_MAX_CALLS` | `5` | Max login attempts per window |
| `SSO_THROTTLE_PROXY_COUNT` | *(unset)* | Number of entries that follow the client IP in the `X-Forwarded-For` header reaching the app: `0` for a single reverse proxy (e.g. one nginx), `1` for two proxies in a row that each append the address they see. Used to derive the real client IP for throttling and for the last IP address shown in the user admin. If the header has a different length, e.g. because a client sent its own `X-Forwarded-For`, the address of the direct peer (the last proxy) is used. Must be exact: too low and all clients share the address of the proxy, too high and a client can spoof its IP. Unset falls back to ipware's default parsing, which a client can spoof. |
| `SSO_THROTTLE_PROXY_DEBUG` | `False` | Temporary diagnostic aid for choosing `SSO_THROTTLE_PROXY_COUNT`. When enabled, the throttle decorator logs the view name, the raw `X-Forwarded-For`, `REMOTE_ADDR` and the client IP ipware resolves for each candidate proxy count. Call a throttled endpoint from outside without sending your own `X-Forwarded-For`; the smallest proxy count whose resolved IP is your real public IP is the value to configure. Turn off in production. |
| `SSO_LEGACY_USERINFO_ENDPOINT` | `False` | Temporary, until all clients are adapted: when enabled, `userinfo_endpoint` in the OpenID Connect discovery document points to the v2 users API (`/api/v2/users/me/`, includes organisations) instead of the standard userinfo endpoint. |
| `SSO_KEYCLOAK_LOGIN` | `False` | Prototype: log in at a Keycloak realm instead of with the login form of the SSO. From then on passwords and second factors are managed only in Keycloak: the pages of the SSO for them redirect there, user administrators can only reset the second factor of a user, and new users get the mail to set their password from Keycloak. See [Login at Keycloak](#login-at-keycloak-prototype). |
| `SSO_KEYCLOAK_SYNC` | `False` | Prototype: sync changed users, clients, roles and centers to Keycloak right after the request. `manage.py keycloak_sync` still has to run regularly, it repairs what was missed. |
| `SSO_KEYCLOAK_URL` | – | Base URL of Keycloak without a slash at the end |
| `SSO_KEYCLOAK_REALM` | `sso` | Name of the realm |
| `SSO_KEYCLOAK_CLIENT_ID` | `sso` | Client of the SSO in the realm, for the login and as service account for the sync |
| `SSO_KEYCLOAK_CLIENT_SECRET` | – | Secret of this client |
| `SSO_KEYCLOAK_USER_ATTRIBUTES` | – | Names of additional user attributes (`UserAttribute`) that are copied to Keycloak, separated by commas. After a name is removed here, the values that were already copied stay in Keycloak and are not updated any more. |
| `SSO_DEVICE_AUTHORIZATION_GRANT` | `False` | Feature flag for the OAuth2 Device Authorization Grant (RFC 8628) for clients without a browser or keyboard (TVs, CLIs). In addition, each client must be allowed to use it ("device authorization grant" in the client admin, public `native` clients only). Work in progress: when disabled, the `device_authorization` and `device` endpoints return 404 and the token endpoint rejects the grant type. |
| `SSO_RECAPTCHA_ENABLED` | `True` | Enable reCAPTCHA on registration |
| `RECAPTCHA_PUBLIC_KEY` / `RECAPTCHA_PRIVATE_KEY` | *(Google test keys)* | reCAPTCHA keys – set your own |
| `SSO_2FA_HELP_URL` | `''` | External 2FA help page |

#### Login at Keycloak (prototype)

The SSO stays the source of users, roles, clients and centers and stays the OpenID Connect provider of its clients. Only
the login happens at Keycloak. The realm needs a login flow that asks for the second factor and reports it in the claim
`amr`, the realm role `second-factor-required`, a mail server and the reset of passwords enabled.
The reset needs an own flow that demands a login afterwards, because Keycloak's flow logs in without the second factor.

Sessions at the SSO and at Keycloak:

| Event | Effect at the SSO |
| --- | --- |
| Logout at the SSO | The session ends, also at Keycloak. Clients with a refresh token (scope `offline_access`) stay logged in. |
| Logout at Keycloak, or sessions ended there by the user ("sign out all devices") or an administrator | These sessions end at once, and the refresh tokens that clients of the SSO got in them are revoked. Access tokens are valid until they expire (`SSO_ACCESS_TOKEN_AGE`). |
| Password changed at Keycloak | All sessions and tokens of the user end: at the next login at the SSO, or with the next `keycloak_sync` if other sessions were ended with the change. |
| "Reset 2-step verification" or "End all sessions" in the user administration of the SSO | All sessions and tokens of the user end at once, also those at Keycloak. |

For that the client of the SSO in Keycloak needs the back-channel logout URL `/keycloak/backchannel-logout/` with "session required", and
Keycloak has to reach it. At a logout from the SSO Keycloak calls this page while the SSO is still waiting for Keycloak, so the SSO needs at
least two workers (`WEB_CONCURRENCY`). A session of the SSO never lasts longer than the one at Keycloak, whose defaults are only 30
minutes without use and 10 hours at most. Set "SSO session idle" and "SSO session max" of the realm to `SESSION_COOKIE_AGE`, and the
maximum age of the authentication methods in the login flow as well. `cleartokens` deletes the list of the ended sessions.

Keycloak only reports sessions that it still knows. "Sign out all devices" therefore doesn't reach refresh tokens whose session had
already expired or was ended by a logout at the SSO, and neither those of the device flow, which belong to no session. A
new password or "End all sessions" revokes all of them. Keycloak reports the end of a session only once: if the SSO is not reachable at that
moment, its sessions and refresh tokens stay valid, and "End all sessions" helps here as well.

| Command | Description |
| --- | --- |
| `keycloak_setup` | Creates a realm for tests. Its source shows which settings the SSO needs. |
| `keycloak_sync` | Syncs everything, only differences are written. Exits with an error and sends one mail to the admins if anything could not be synced. Stops before it would disable or remove more than 20 objects of a kind (`--max-removed`). |
| `keycloak_import_credentials` | Way back: takes passwords and TOTP devices that were changed in Keycloak from a realm export. |

When a change arrives in Keycloak:

| When | What |
| --- | --- |
| During the request, the user waits for it | End sessions (also at the logout), reset the second factor, create a new user and send the mail to set a password. At the login: the role that demands a second factor, and the check whether the password has changed. |
| Right after the response, with `SSO_KEYCLOAK_SYNC` | What the request has changed: users with their emails, addresses, phone numbers, attributes, roles and centers; clients, applications and role profiles; centers, regions and countries; deletions. Passwords and TOTP devices only until `SSO_KEYCLOAK_LOGIN` is enabled. |
| With the next `keycloak_sync` | Everything else: changes by management commands and Celery tasks, more than 20 changed users in one request, a renamed role, changed permissions of a Django group, the members of a center that was activated again, and whatever failed before. |

If Keycloak is not reachable, the change is saved in the SSO only and the admins get a mail. So a deactivated user can log in to the
clients of Keycloak until the next successful `keycloak_sync`. Run it hourly, never twice at the same time, and without retries.

In Keycloak an application is one client that only carries its roles, named after the title of the application (`shop`). Its
clients for the login are separate and get readable client IDs as well, for example `shop-web`. The first sync proposes this ID
("Keycloak client ID" of the client). An administrator of all applications can enter or change it until the application moves to
Keycloak. At the SSO the application keeps its UUID.

How the clients of an application are connected in Keycloak:

| Client in Keycloak | Internal ID | Attribute | Connection |
| --- | --- | --- | --- |
| `shop` (roles) | UUID of the application in the SSO | `sso.application`: the same UUID as hex | has the roles of the application |
| `shop-web` (login) | UUID of the client in the SSO | `sso.client`: the same UUID as hex | the mapper `roles` (client scope `shop-web-dedicated`) refers to `shop`, and the roles of `shop` are in the scope of the client |

So the application of a login client is found through its mapper `roles`: `usermodel.clientRoleMapping.clientId` is the client ID of
the client with the roles, and its attribute `sso.application` is the application in the SSO. Clients without an application have no
such mapper. The assignment is made in the SSO ("application" of the client); the sync updates the mapper when it changes or when
the application gets a new title. It recognizes its clients by the two attributes and leaves all others alone. The attributes are
available through the admin API of Keycloak (`GET /admin/realms/<realm>/clients/<internal ID>`).

What else the sync writes for the tokens of Keycloak:

| Object in the SSO | In Keycloak |
| --- | --- |
| User | Attributes for the standard scopes `profile`, `address` and `phone`, with the same values as at the userinfo endpoint of the SSO: one address and one phone number, the primary one if there is one. Also `is_center`, `is_subscriber` and the attributes in `SSO_KEYCLOAK_USER_ATTRIBUTES`. |
| Role profile | Realm role with the same name. It contains the roles of the applications (composite role). Users get this role, and directly only the roles that were given to them individually. A role that is still missing in the role profile in Keycloak is given directly until it is there. |
| Center, region, country | Groups country > region (if there is one) > center, the countries at the top level, with the attributes `center_uuid`, `region_uuid` and `country_code` (ISO code). The ID of a group is the UUID in the SSO. A user in the group of a center also gets the values of the groups above it. Other groups are not touched. |
| Service client that may read users (scope `users`, permission `read_user`) | Default scope `scim` and the role `query-users`. With `access_all_users` also the role `view-users`, otherwise a fine-grained permission for the groups of the centers its account manages. So it can read the same users with the SCIM API of Keycloak as with the API of the SSO. The only difference: superusers are included if they are in one of these centers. |
| Application | Address, order and "global navigation" at the client with the roles: base URL, `sso.order`, `sso.navigation`. A mapper can build a menu of the applications from it. |

The realm needs the SCIM API and the fine-grained admin permissions switched on, and the service account of the SSO the role
`realm-admin`: only a realm administrator can give other accounts a role for the APIs of Keycloak.

Every client gets the client scope `membership` and service clients that read users get `scim`, the realm must have both before the sync runs. Its mappers turn these attributes into
claims like `center`, `region` and `country`, see `keycloak_setup`.

As soon as `SSO_KEYCLOAK_URL` is set, the API of the SSO (`/api/`) also accepts access tokens of Keycloak. The client has to ask for at least one of the scopes `role`, `picture`
or `users`, only then the SSO is in the audience of the token. It needs the scope in the SSO as well, and the permissions of the
user in the SSO apply. The token of a service client stands for the service account of the client in the SSO. The realm needs a
client scope with an audience mapper for each of the three, see `keycloak_setup`.

Differences to the tokens of the SSO: after a change of the password or the end of the session a token of Keycloak is valid until it expires. And the API does
not check the second factor, it relies on the login at Keycloak. Somebody who has just become an administrator can use the API without
a second factor until the role `second-factor-required` is synced and the user has to log in again.

1. Enable `SSO_KEYCLOAK_SYNC` and run `keycloak_sync` regularly. Passwords and TOTP devices are kept up to date in Keycloak
   as long as the login is at the SSO. Passkeys and security keys can't be transferred, these users have to set up a new
   second factor at their first login.
2. Run `keycloak_sync` once more without errors, then enable `SSO_KEYCLOAK_LOGIN`. Passwords and devices in Keycloak are
   never overwritten from then on. Note the time for the way back.

### Media, storage & misc

| Name | Default | Description |
| --- | --- | --- |
| `STATIC_ROOT` | `../htdocs/static` | Static files root |
| `MEDIA_ROOT` | `../htdocs/media` | Uploaded media root |
| `STATIC_URL` | `/static/` | Static URL prefix |
| `MEDIA_URL` | `/media/` | Media URL prefix |
| `MEDIA_S3_BUCKET` | `None` | Store the media files in this S3 bucket instead of `MEDIA_ROOT` (see [Media files in S3](#media-files-in-s3)) |
| `MEDIA_S3_ENDPOINT_URL` | `None` | Endpoint of an S3-compatible provider other than AWS, e.g. `https://fsn1.your-objectstorage.com` |
| `MEDIA_S3_REGION` | `None` | Region of the bucket |
| `MEDIA_S3_ACCESS_KEY_ID` / `MEDIA_S3_SECRET_ACCESS_KEY` | `None` | Access key of the bucket; without it boto3 looks up credentials itself |
| `MEDIA_S3_ADDRESSING_STYLE` | `None` | `path` or `virtual`; `path` for S3 servers without bucket subdomains, such as S3Mock |
| `SSO_USER_MAX_PICTURE_SIZE` | `1048576` | Max user picture size in bytes (1 MB) |
| `SSO_USER_PICTURE_REQUIRED` | `False` | Require a profile picture |
| `SSO_GOOGLE_GEO_API_KEY` | `None` | Google Geocoding API key |
| `SSO_ORGANISATION_EMAIL_DOMAIN` | `''` | Domain for managed organisation e-mails |
| `SSO_ABOUT` | `https://g10f.de/` | "About" redirect target |
| `SSO_DATA_PROTECTION_URI` | `None` | Privacy policy URL |
| `SSO_ENABLE_PLAUSIBLE` | `False` | Enable Plausible analytics |
| `ANALYTICS_CODE` | `''` | Analytics snippet |
| `LOGGING_LEVEL_ROOT` / `LOGGING_LEVEL_SSO` / `LOGGING_LEVEL_DJANGO` / `LOGGING_LEVEL_DB` | `INFO` | Log levels |

### Media files in S3

With `MEDIA_S3_BUCKET` the pictures and their thumbnails go into an S3 bucket instead of `MEDIA_ROOT`, so
the backend, the Celery worker and the cron jobs no longer need a shared volume. The URLs stay
`MEDIA_URL` + file name, without a signature: clients store the picture URLs from the API and the OIDC
`picture` claim, and a presigned URL would expire. The bucket itself can stay private; a read-only
proxy in front of it serves `MEDIA_URL`, for example
[nginx-s3-gateway](https://github.com/nginx/nginx-s3-gateway). The proxy must not list directories
(`ALLOW_DIRECTORY_LIST=false`, the default there): a listing of `image/` would show the UUIDs of all
users with a picture.

To move an existing installation, copy the content of `MEDIA_ROOT` into the bucket (e.g. with
`rclone copy`), switch, and copy once more for the uploads in between. The object keys are the paths
relative to `MEDIA_ROOT`, so the database and the thumbnail cache stay valid. Compare both sides
afterwards (e.g. with `rclone check`): a picture missing in the bucket shows up only as a broken image,
not as an error.

## API

The API entry point is `/api/` and follows the JSON-LD / Hydra conventions. Highlights:

- `GET /api/v2/users/`, `GET /api/v2/users/me/`, `GET/PUT/DELETE /api/v2/users/{uuid}/`
- `GET /api/v2/organisations/`, `/api/v2/regions/`, `/api/v2/countries/`,
  `/api/v2/country_groups/`, `/api/v2/associations/`
- `GET /api/v2/apps/` and per-user application roles under
  `/api/v2/users/{uuid}/apps/{app_uuid}/roles/`
- OpenID Connect endpoints under `/oauth2/` (`authorize`, `token`, `userinfo`,
  `jwks`, `introspect`, `revoke`) plus discovery at
  `/.well-known/openid-configuration`.

## Release

A release is a git tag `X.Y.Z`. It is created with `git release` (a small release script):

    git release patch        # or minor, major, X.Y.Z

It writes the new version to `apps/sso/__init__.py`, commits it as `release X.Y.Z`, creates the tag
and pushes both. The CI checks that the tag matches `__version__`, builds the image
`ghcr.io/g10f/sso:X.Y.Z` (and `latest`) natively for amd64 and arm64 and starts the deploy: if the secret
`DEPLOY_WORKFLOW` (`owner/repo/workflow-file`) is set, it starts that workflow with the inputs `image`
and `version`, using the secret `DEPLOY_TOKEN`. Without it, e.g. in a fork, nothing is deployed. A push
without a tag does not start the CI.

Afterwards `git release` runs `./post-release.sh X.Y.Z`, which sets the new version in the checked
out `../sso-*-theme` repositories (not committed). Commit them once the CI has built the image.

## Changelog

The entries below list the notable changes per minor release. See the git
history for the full list of patch releases.

### 5.6 (current, 5.6.0)
- OAuth2 Device Authorization Grant (RFC 8628) for clients without a browser or
  keyboard (TVs, CLIs), contributed in PR #32. Disabled by default: enable it with
  `SSO_DEVICE_AUTHORIZATION_GRANT` and per client with "device authorization grant"
  (admin and self-service, public `native` clients only). Expired device codes are
  deleted by `cleartokens`.
- the format of the `client_id` a client sends (with or without dashes) is recorded
  per client and shown in the client admin, to find the clients that use the dashed
  notation
- database migrations `oauth2.0008_client_client_id_format` and
  `oauth2.0009_devicecode` (new client fields and the device code table): before a
  rollback to 5.5 run `manage.py migrate oauth2 0007`

### 5.5 (5.5.1)
- oauthlib 4.0.0
- an unknown or inactive `client_id` now returns the error code `invalid_client`
  (previously `"error": null`); the token endpoint answers with HTTP 401 instead of
  400, the same as for a wrong client secret
- a `client_id` sent in another notation of the same UUID (e.g. with dashes) is
  still accepted, oauthlib 4 alone would reject it with `server_error`
- 5.5.1: the `aud` claim of the id_token is again the `client_id` as sent by the
  client; 5.5.0 removed the dashes, so clients configured with a dashed `client_id`
  (e.g. kubelogin) rejected the id_token
- a PKCE `code_verifier` or `code_challenge` with non-ASCII characters is rejected
  with `invalid_grant` instead of failing with HTTP 500

### 5.4
- Django 5.2.18
- accepting an organisation change extends the account validity: for organisations
  with an active validation period, `valid_until` is set to today plus
  `SSO_VALIDATION_PERIOD_DAYS` (365 days by default), because the admin of the new
  organisation has just verified the user
- faster user list: the users list API counts distinct primary keys for pagination,
  and the filters of the user list are cached across workers and no longer load all
  organisations on every request
- unknown `client_id`, invalid auth tokens, an invalid `id_token_hint` on logout
  and tampered WebAuthn state now return a proper error / redirect instead of HTTP 500
- client and data conditions (e.g. `client_credentials` without a user) are logged
  at warning instead of error level, so they no longer trigger admin error e-mails
- `SSO_LEGACY_USERINFO_ENDPOINT` to point the discovery `userinfo_endpoint` at the
  v2 users API while clients are migrated
- `SSO_THROTTLE_PROXY_COUNT` documented, optional `SSO_THROTTLE_PROXY_DEBUG` logging
- `X-Content-Type-Options: nosniff` and a `Referrer-Policy` header via Django's
  `SecurityMiddleware`
- `FORWARDED_ALLOW_IPS` configurable; unused gunicorn config removed
- security fix: the `chained_filter` endpoint is restricted to the chained fields,
  closing an unauthenticated data-exposure hole
- security fix: refresh tokens are bound to the client they were issued to, and
  authorization codes expire after `SSO_AUTHORIZATION_CODE_AGE`
- security fix: stored XSS in the admin through `mark_safe` on user-supplied data
- security fix: the login throttle can no longer be bypassed with a spoofed
  `X-Forwarded-For` or a random query string, and accounts behind a shared IP no
  longer throttle each other
- security fix: an OAuth2 error raised before the request was validated is no
  longer reported to an unregistered `redirect_uri` (open redirect)
- standard-conform OpenID Connect UserInfo endpoint
- `is_primary` flag for organisation membership when a user belongs to more than one
- Instagram page for organisations (Google+ removed)

### 5.3
- Django 5.2 LTS maintenance (up to 5.2.17), Python 3.14 base image
- security hardening: constant-time secret comparison, `client_secret_post` support
  advertised in the discovery metadata, removed padding from the JWS header
- resolved Django 6.0 deprecation warnings

### 5.1 – 5.2
- oauthlib 3.3.1, Bootstrap 5.3.7, fido2 2.0
- "Implicit flow" selectable in the client self-service, client `state` field
  raised to 4096 characters
- info logging for TOTP

### 5.0
- Django 5.2 compatibility

### 4.6 – 4.8
- Django 5.0 and 5.1 compatibility
- list of available apps added to the API

### 4.0 – 4.5
- Django 4.0 – 4.2 compatibility, psycopg 3, Python 3.12
- access-request workflow extended (app id / message, expiry cleanup command,
  e-mail on denial)
- django-reversion integration and superuser impersonation
- new (invisible) reCAPTCHA, `get_random_secret_key` fallback for `SECRET_KEY`
- configurable TOTP tolerance, external 2FA help page, WebAuthn user-verification
  setting and default theme configurable via environment

### 3.3.23
- fido2 version 1.1
- switched to Fido2 only
- fixed iOS compatibility

### 3.2.0
- support for WebAuthn, allows usb-keys, fingerprint and windows hello

### 3.1.4
- Docker support

### 3.0.1
- django 3.1 compatibility
- automatically create and change the signature keys with
  `./manage.py rotate_signing_keys`
- new settings with the following defaults:
  - `SSO_ACCESS_TOKEN_AGE = 60 * 60`  (1 hour)
  - `SSO_ID_TOKEN_AGE = 60 * 5`  (5 minutes)
  - `SSO_SIGNING_KEYS_VALIDITY_PERIOD = 60 * 60 * 24 * 30`  (30 days)

### 2.1.0
- django 2.2 compatibility
- oauthlib >= 3
- new UserNote model
- application specific scopes to restrict the clients which have access to user
  application roles
- key/value table to store arbitrary user attributes (UI/forms overridable via settings)
- new select box for administration of user application roles
- support `post_logout_redirect_uri` of the OIDC spec

### 1.3.1
- user organisations are stored through an explicit membership class/table

### 1.3.0
- PKCE support

### 1.2.1
- Django 2.0 compatibility

### 1.2.0
- organisation data management

### 1.1.0
- JSON-LD / Hydra API

### 1.0.0
- OAuth2 and OpenID Connect support
