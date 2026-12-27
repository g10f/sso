import os
import sys
from pathlib import Path
from uuid import UUID
from warnings import filterwarnings

from django.contrib.messages import constants as message_constants
from django.urls import reverse_lazy
from django.utils.translation import pgettext_lazy

from django.core.management.utils import get_random_secret_key

try:
    RUNNING_DEVSERVER = (sys.argv[1] in ['runserver', 'runserver_plus'])
    RUNNING_DEVSERVER_PLUS = (sys.argv[1] in ['runserver_plus'])
except IndexError:
    RUNNING_DEVSERVER = False
    RUNNING_DEVSERVER_PLUS = False

RUNNING_TEST = 'test' in sys.argv

if RUNNING_DEVSERVER or RUNNING_TEST:
    INTERNAL_IPS = ['127.0.0.1', '[::1]']
    DEBUG = True
else:
    DEBUG = False
DEBUG = os.getenv("DEBUG", str(DEBUG)).lower() in ('true', '1', 't')

ALLOWED_HOSTS = ['.localhost', '127.0.0.1', '[::1]'] + os.getenv('ALLOWED_HOSTS', '').split(',')
SSO_STYLE = os.getenv('SSO_STYLE', 'css/main.min.css')

THUMBNAIL_QUALITY = 100
THUMBNAIL_FORMAT = 'PNG'

DEFAULT_AUTO_FIELD = 'django.db.models.AutoField'
BASE_DIR = Path(__file__).resolve().parent.parent.parent
SITE_ID = 1
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL', 'gunnar.scherf@gmail.com')
PASSWORD_RESET_TIMEOUT = 60 * 60 * 24 * 3  # new default in django 3
SSO_BRAND = 'g10f'
SSO_SITE_NAME = os.getenv('SSO_SITE_NAME', "g10f")
SSO_DOMAIN = os.getenv('SSO_DOMAIN', "localhost:8000")
SSO_USE_HTTPS = os.getenv("SSO_USE_HTTPS", 'True').lower() in ('true', '1', 't')
SSO_SERVICE_DOCUMENTATION = ""  # part of https://openid.net/specs/openid-connect-discovery-1_0.html#ProviderConfig
SSO_ABOUT = os.getenv('SSO_ABOUT', "https://g10f.de/")
SSO_2FA_HELP_URL = os.getenv('SSO_2FA_HELP_URL', "")
SSO_DATA_PROTECTION_URI = os.getenv('SSO_DATA_PROTECTION_URI', None)
SSO_APP_UUID = UUID('fa467234b81e4838a009e38d9e655d18')
SSO_BROWSER_CLIENT_ID = UUID('ca96cd88bc2740249d0def68221cba88')
SSO_EMAIL_CONFIRM_TIMEOUT_MINUTES = 60
SSO_DEFAULT_MEMBER_PROFILE_UUID = UUID('b4caab335bbc4c90a6f552f7f13aa410')
SSO_DEFAULT_GUEST_PROFILE_UUID = UUID('9859f78da9a44491bf3d807d10993ce7')
SSO_DEFAULT_ADMIN_PROFILE_UUID = UUID('1593284b238c4a1cabf291e573205508')
SSO_SHOW_ADDRESS_AND_PHONE_FORM = True  # Address and Phone number in profile form
SSO_VALIDATION_PERIOD_IS_ACTIVE = False  # accounts must not be prolonged
SSO_VALIDATION_PERIOD_IS_ACTIVE_FOR_ALL = False  # all accounts must be prolonged, not only account from marked centers
SSO_VALIDATION_PERIOD_DAYS = 365  # accounts must be prolonged after 1 year
SSO_ADMIN_MAX_AGE = int(os.getenv("SSO_ADMIN_MAX_AGE", '1800'))  # 30 min max age for admin pages
SSO_ORGANISATION_EMAIL_DOMAIN = os.getenv("SSO_ORGANISATION_EMAIL_DOMAIN", '')
SSO_ORGANISATION_EMAIL_MANAGEMENT = False
SSO_ORGANISATION_REQUIRED = False
SSO_REGION_MANAGEMENT = False
SSO_COUNTRY_MANAGEMENT = False
SSO_GOOGLE_GEO_API_KEY = os.getenv('SSO_GOOGLE_GEO_API_KEY')
SSO_EMAIL_LOGO = ""
SSO_ASYNC_EMAILS = os.getenv("SSO_ASYNC_EMAILS", 'False').lower() in ('true', '1', 't')  # send emails async via celery task
SSO_NOREPLY_EMAIL = os.getenv('SSO_NOREPLY_EMAIL', 'gunnar.scherf@gmail.com')
SSO_POST_RESET_LOGIN = True
# configured default forms and functions
SSO_ADMIN_UPDATE_USER_FORM = 'sso.accounts.forms.UserProfileForm'
SSO_ADMIN_ADD_USER_FORM = 'sso.accounts.forms.UserAddForm'
SSO_SELF_REGISTRATION_FORM = 'sso.accounts.forms.UserSelfRegistrationForm2'
SSO_ADMIN_REGISTRATION_PROFILE_FORM = 'sso.registration.forms.RegistrationProfileForm'
SSO_DEFAULT_IDTOKEN_FINALIZER = 'sso.oauth2.oidc_token.default_idtoken_finalizer'
SSO_DEFAULT_TOKEN_GENERATOR = 'sso.oauth2.oidc_token.default_token_generator'
SSO_TEST_USER_EXTRA_ATTRIBUTES = []
SSO_USER_RECOVERY_PERIOD_MINUTES = 60 * 24 * 30  # 30 days
SSO_ACCESS_TOKEN_AGE = 60 * 60  # 1 hour
SSO_AUTHORIZATION_CODE_AGE = 60 * 5  # 5 minutes
SSO_DEVICE_CODE_AGE = 60 * 10  # 10 minutes, RFC 8628 device_code/user_code lifetime
SSO_DEVICE_CODE_INTERVAL = 5  # seconds a device must wait between token polls
SSO_REFRESH_TOKEN_AGE = int(os.getenv('SSO_REFRESH_TOKEN_AGE', 60 * 60 * 24 * 90))  # default 90 days
SSO_ID_TOKEN_AGE = 60 * 5  # 5 minutes
SSO_LOGIN_MAX_AGE = int(os.getenv('SSO_LOGIN_MAX_AGE', '300'))
SSO_SIGNING_KEYS_VALIDITY_PERIOD = 60 * 60 * 24 * 30  # 30 days
SSO_USER_MAX_PICTURE_SIZE = int(os.getenv('SSO_USER_MAX_PICTURE_SIZE', '1048576'))
SSO_USER_PICTURE_WIDTH = 550
SSO_USER_PICTURE_HEIGHT = 550
SSO_USER_PICTURE_REQUIRED = os.getenv("SSO_USER_PICTURE_REQUIRED", 'False').lower() in ('true', '1', 't')
SSO_OIDC_SESSION_COOKIE_NAME = 'oidcsession'
SSO_TOTP_TOLERANCE = int(os.getenv('SSO_TOTP_TOLERANCE', '2'))
SSO_ADMIN_ONLY_MFA = os.getenv("SSO_ADMIN_ONLY_MFA", 'False').lower() in ('true', '1', 't')
SSO_ADMIN_MFA_REQUIRED = os.getenv("SSO_ADMIN_MFA_REQUIRED", 'False').lower() in ('true', '1', 't')
SSO_WEBAUTHN_VERSION = os.getenv('SSO_WEBAUTHN_VERSION', 'FIDO_2_0')  # "U2F_V2", "FIDO_2_0"
SSO_WEBAUTHN_USER_VERIFICATION = os.getenv('SSO_WEBAUTHN_USER_VERIFICATION', 'discouraged')
SSO_WEBAUTHN_AUTHENTICATOR_ATTACHMENT = os.getenv('SSO_WEBAUTHN_AUTHENTICATOR_ATTACHMENT', '')
SSO_WEBAUTHN_EXTENSIONS = os.getenv("SSO_WEBAUTHN_EXTENSIONS", 'False').lower() in ('true', '1', 't')
SSO_WEBAUTHN_CREDPROPS = os.getenv("SSO_WEBAUTHN_CREDPROPS", 'False').lower() in ('true', '1', 't')
SSO_RECAPTCHA_EXPIRATION_TIME = 120
SSO_RECAPTCHA_ENABLED = os.getenv("SSO_RECAPTCHA_ENABLED", 'True').lower() in ('true', '1', 't')
SSO_THROTTLING_DURATION = int(os.getenv('SSO_THROTTLING_DURATION', '30'))
SSO_THROTTLING_MAX_CALLS = int(os.getenv('SSO_THROTTLING_MAX_CALLS', '5'))
# Number of entries after the client IP in the X-Forwarded-For header that reaches the app: 0 for a single
# reverse proxy, 1 for two proxies in a row. Used for throttling and User.last_ip, so that the client IP cannot
# be spoofed. None = ipware default, which trusts the header.
SSO_THROTTLE_PROXY_COUNT = int(os.getenv('SSO_THROTTLE_PROXY_COUNT')) if os.getenv('SSO_THROTTLE_PROXY_COUNT') else None
# Temporary: log X-Forwarded-For and the ipware-resolved client IP per
# proxy_count in the throttle decorator, to help determine SSO_THROTTLE_PROXY_COUNT.
# Turn off in production once the value is known.
SSO_THROTTLE_PROXY_DEBUG = os.getenv('SSO_THROTTLE_PROXY_DEBUG', 'False').lower() in ('true', '1', 't')
# Temporary, until all clients are adapted: point userinfo_endpoint in the OpenID Connect discovery
# document to api:v2_users_me (includes organisations) instead of the standard oauth2:userinfo endpoint.
SSO_LEGACY_USERINFO_ENDPOINT = os.getenv('SSO_LEGACY_USERINFO_ENDPOINT', 'False').lower() in ('true', '1', 't')
# feature flag for the OAuth2 Device Authorization Grant (RFC 8628), disabled by default while it is being completed
SSO_DEVICE_AUTHORIZATION_GRANT = os.getenv('SSO_DEVICE_AUTHORIZATION_GRANT', 'False').lower() in ('true', '1', 't')
# Login at a Keycloak realm that has the same users with the same ids. The sync and the commands of sso.keycloak only
# need the connection, SSO_KEYCLOAK_LOGIN additionally replaces the login form.
SSO_KEYCLOAK_LOGIN = os.getenv('SSO_KEYCLOAK_LOGIN', 'False').lower() in ('true', '1', 't')
# Sync every change to Keycloak right after the request. Without it only the command keycloak_sync does.
SSO_KEYCLOAK_SYNC = os.getenv('SSO_KEYCLOAK_SYNC', 'False').lower() in ('true', '1', 't')
SSO_KEYCLOAK_URL = os.getenv('SSO_KEYCLOAK_URL', '')  # e.g. https://idp.example.com, without a slash at the end
SSO_KEYCLOAK_REALM = os.getenv('SSO_KEYCLOAK_REALM', 'sso')
SSO_KEYCLOAK_CLIENT_ID = os.getenv('SSO_KEYCLOAK_CLIENT_ID', 'sso')
SSO_KEYCLOAK_CLIENT_SECRET = os.getenv('SSO_KEYCLOAK_CLIENT_SECRET', '')
# Names of the additional user attributes (UserAttribute) that are copied to Keycloak, separated by commas
SSO_KEYCLOAK_USER_ATTRIBUTES = [name.strip() for name in os.getenv('SSO_KEYCLOAK_USER_ATTRIBUTES', '').split(',') if name.strip()]

SSO_DEFAULT_THEME = os.getenv("SSO_DEFAULT_THEME", 'auto')
SSO_ENABLE_PLAUSIBLE = os.getenv('SSO_ENABLE_PLAUSIBLE', 'False').lower() in ('true', '1', 't')
# Celery settings see https://www.cloudamqp.com/docs/celery.html
CELERY_BROKER_USE_SSL = os.getenv("CELERY_BROKER_USE_SSL", 'True').lower() in ('true', '1', 't')
CELERY_BROKER_URL = os.getenv('CELERY_BROKER_URL')  # 'amqp://guest:guest@localhost//'
CELERY_BROKER_POOL_LIMIT = 1  # Will decrease connection usage
CELERY_BROKER_HEARTBEAT = None
CELERY_BROKER_CONNECTION_TIMEOUT = 30  # May require a long timeout due to Linux DNS timeouts etc
CELERY_RESULT_BACKEND = None
CELERY_WORKER_SEND_TASK_EVENTS = False  # Will not create celeryev.* queues
# CELERY_EVENT_QUEUE_EXPIRES = 60  # Will delete all celeryev. queues without consumers after 1 minute.
# Only add pickle to this list if your broker is secured
# from unwanted access (see userguide/security.html)
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
# RabbitMQ type of the task queue. Classic queues are not replicated since RabbitMQ 4.0, so a broker cluster
# that has to survive a node failure needs "quorum". The broker refuses a declaration with another type than
# the existing queue and exchange, so switching means recreating the "celery" queue and exchange.
CELERY_TASK_DEFAULT_QUEUE_TYPE = os.getenv('CELERY_TASK_DEFAULT_QUEUE_TYPE', 'classic')
# publisher confirms, required by Celery for quorum queues
CELERY_BROKER_TRANSPORT_OPTIONS = {'confirm_publish': True} if CELERY_TASK_DEFAULT_QUEUE_TYPE == 'quorum' else {}
# Countdown/ETA tasks (e.g. delayed emails) on quorum queues go through native delayed delivery, which needs a
# topic exchange. With a direct exchange the worker holds them until they are due, and as quorum queues allow
# no global QoS, a few of them use up the prefetch and block every other task.
CELERY_TASK_DEFAULT_EXCHANGE_TYPE = 'topic' if CELERY_TASK_DEFAULT_QUEUE_TYPE == 'quorum' else 'direct'

ANALYTICS = {'ANALYTICS_CODE': os.getenv('ANALYTICS_CODE', '')}

EMAIL_SUBJECT_PREFIX = os.getenv('EMAIL_SUBJECT_PREFIX', '[SSO] ')
SERVER_EMAIL = os.getenv('SERVER_EMAIL', 'root@localhost')
EMAIL_HOST = os.getenv('EMAIL_HOST', 'localhost')
EMAIL_PORT = int(os.getenv('EMAIL_PORT', '25'))

# TemplatesSetting with a BoundField that marks fields with errors with Bootstrap's is-invalid
FORM_RENDERER = 'sso.forms.renderers.BootstrapFormRenderer'

# Bootstrap has no alert-error: messages of level ERROR get the tag "danger" (include/_messages.html)
MESSAGE_TAGS = {message_constants.ERROR: 'danger'}

ADMINS = (
    ('Gunnar Scherf', 'gunnar.scherf@gmail.com'),
)
MANAGERS = ADMINS

# keep passwords in URLs (CELERY_BROKER_URL), client secrets, codes and tokens out of the error mails
DEFAULT_EXCEPTION_REPORTER = 'sso.utils.exception_reporter.CredentialsSafeExceptionReporter'
DEFAULT_EXCEPTION_REPORTER_FILTER = 'sso.utils.exception_reporter.CredentialsSafeExceptionReporterFilter'

CENTER_TYPE_CHOICES = (
    ('g', pgettext_lazy('Organisation Type', 'Group')),
)

DATABASES = {
    'default': {
        'ENGINE': 'django.contrib.gis.db.backends.postgis',
        'NAME': os.getenv('DATABASE_NAME', 'sso'),
        'USER': os.getenv('DATABASE_USER', 'sso'),
        'PASSWORD': os.getenv('DATABASE_PASSWORD', 'sso'),
        'HOST': os.getenv('DATABASE_HOST', 'localhost'),
        'PORT': '5432'
    },
}

if os.getenv("DATABASE_CONN_POOL", 'False').lower() in ('true', '1', 't'):
    DATABASES['default']['OPTIONS'] = {"pool": True}
else:
    # CONN_MAX_AGE can only be used without connection pooling
    DATABASES['default']['CONN_MAX_AGE'] = int(os.getenv('DATABASE_CONN_MAX_AGE', '60'))
    # A kept connection dies when CloudNativePG switches the primary (nightly node updates). Without the check the
    # next request on it fails with a 500; with it Django opens a new connection instead.
    DATABASES['default']['CONN_HEALTH_CHECKS'] = True

if os.getenv('CACHES_LOCATION') is not None:
    CACHES = {
        'default': {
            'BACKEND': 'sso.cache.backends.SSOCache',
            'LOCATION': os.getenv('CACHES_LOCATION').split(','),
            'TIMEOUT': 300,
            'KEY_PREFIX': 'sso'}}

DATA_UPLOAD_MAX_MEMORY_SIZE = int(os.getenv('DATA_UPLOAD_MAX_MEMORY_SIZE', '2621440'))  # i.e. 2.5 MB

# see captcha.constants
RECAPTCHA_PUBLIC_KEY = os.getenv('RECAPTCHA_PUBLIC_KEY', "6LeIxAcTAAAAAJcZVRqyHh71UMIEGNQ_MXjiZKhI")
RECAPTCHA_PRIVATE_KEY = os.getenv('RECAPTCHA_PRIVATE_KEY', "6LeIxAcTAAAAAGG-vFI1TnRWxMZNFuojJ4WifJWe")

TIME_ZONE = 'Europe/Berlin'
LANGUAGE_CODE = 'en-us'

ABSOLUTE_URL_OVERRIDES = {
    'accounts.user': lambda u: "/api/v2/users/%s/" % u.uuid.hex,
}

# Default from django 5.0
USE_TZ = True

STATIC_ROOT = os.getenv('STATIC_ROOT', BASE_DIR.parent / 'htdocs/static')
MEDIA_ROOT = os.getenv('MEDIA_ROOT', BASE_DIR.parent / 'htdocs/media')

MEDIA_URL = os.getenv('MEDIA_URL', '/media/')
STATIC_URL = os.getenv('STATIC_URL', '/static/')

MEDIA_S3_BUCKET = os.getenv('MEDIA_S3_BUCKET')
if MEDIA_S3_BUCKET:
    from botocore.config import Config

    MEDIA_STORAGE = {
        "BACKEND": "sso.storage.MediaS3Storage",
        "OPTIONS": {
            "bucket_name": MEDIA_S3_BUCKET,
            "endpoint_url": os.getenv('MEDIA_S3_ENDPOINT_URL'),
            "region_name": os.getenv('MEDIA_S3_REGION'),
            "access_key": os.getenv('MEDIA_S3_ACCESS_KEY_ID'),
            "secret_key": os.getenv('MEDIA_S3_SECRET_ACCESS_KEY'),
            # The botocore defaults (60 s timeouts plus retries) would block a gunicorn worker for minutes when S3 is
            # unreachable; with 1-2 workers that stops the whole site. Fail fast instead: the upload ends in an error.
            # With client_config set, django-storages ignores its addressing_style option, so it is set here.
            "client_config": Config(
                connect_timeout=5,
                read_timeout=15,
                retries={"max_attempts": 2},
                s3={"addressing_style": os.getenv('MEDIA_S3_ADDRESSING_STYLE')},
            ),
            "file_overwrite": False,
        },
    }
else:
    MEDIA_STORAGE = {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    }

if RUNNING_TEST:
    STORAGES = {
        "default": {
            "BACKEND": "django.core.files.storage.InMemoryStorage",
        },
        "staticfiles": {
            "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
        },
    }
else:
    STORAGES = {
        "default": MEDIA_STORAGE,
        "staticfiles": {
            "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
        },
    }

WHITENOISE_ROOT = os.path.join(STATIC_ROOT, 'root')
if DEBUG:
    # don't use cached loader
    LOADERS = [
        'django.template.loaders.filesystem.Loader',
        'django.template.loaders.app_directories.Loader',
    ]
else:
    LOADERS = [
        ('django.template.loaders.cached.Loader', (
            'django.template.loaders.filesystem.Loader',
            'django.template.loaders.app_directories.Loader',
        )),
    ]

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        # 'APP_DIRS': True,  # must not be set if loaders is set
        'OPTIONS': {
            'context_processors': [
                'django.contrib.auth.context_processors.auth',
                'django.template.context_processors.debug',
                'django.template.context_processors.i18n',
                'django.template.context_processors.media',
                'django.template.context_processors.static',
                'django.template.context_processors.tz',
                'django.template.context_processors.request',
                'django.contrib.messages.context_processors.messages',
                'sso.context_processors.settings',
            ],
            'loaders': LOADERS,
            'debug': DEBUG
        },
    },
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'sso.oauth2.middleware.SsoSessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'sso.oauth2.middleware.OAuthAuthenticationMiddleware',
    'sso.auth.middleware.OTPMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'django.middleware.locale.LocaleMiddleware',
    'current_user.middleware.CurrentUserMiddleware',
    'sso.middleware.TimezoneMiddleware',
    'sso.middleware.RevisionMiddleware',
    # 'silk.middleware.SilkyMiddleware'
]
# SILKY_PYTHON_PROFILER = True
ROOT_URLCONF = os.getenv('ROOT_URLCONF', 'sso.urls')
APPEND_SLASH = True

INSTALLED_APPS = [
    'sso',
    'sso.forms',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    "whitenoise.runserver_nostatic",
    'django.contrib.staticfiles',
    'django.contrib.admin.apps.SimpleAdminConfig',
    'django.contrib.gis',
    'django.forms',
    # 'silk',
    'formtools',
    'sorl.thumbnail',
    'django_recaptcha',
    'l10n',
    'smart_selects',
    'reversion',
    'sso.emails',
    'sso.organisations',
    'sso.accounts',
    'sso.registration',
    'sso.auth',
    'sso.oauth2',
    'sso.api',
    'sso.access_requests',
    'sso.components',
    'sso.keycloak',
]
# The package of the theme that builds on this image (Dockerfile of the theme: ENV SSO_THEME=<package>).
# Its templates and static files come first; its __version__ is shown as the version of the site.
SSO_THEME = os.getenv('SSO_THEME')
if SSO_THEME:
    INSTALLED_APPS.insert(0, SSO_THEME)

if RUNNING_DEVSERVER_PLUS:
    INSTALLED_APPS = INSTALLED_APPS + ['django_extensions']

DEFAULT_AUTHENTICATION_BACKEND = 'sso.auth.backends.EmailBackend'

AUTHENTICATION_BACKENDS = (
    DEFAULT_AUTHENTICATION_BACKEND,
    'sso.oauth2.backends.OAuth2Backend',
)

PASSWORD_HASHERS = (
    'django.contrib.auth.hashers.PBKDF2PasswordHasher',
    'django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher',
    # Only verifies hashes imported from other systems. New passwords use the first hasher, and an Argon2 hash is
    # replaced with it at the next login.
    'django.contrib.auth.hashers.Argon2PasswordHasher',
)

LOGIN_REDIRECT_URL = '/'
LOGIN_URL = reverse_lazy('auth:login')
LOGOUT_URL = reverse_lazy('auth:logout')
AUTH_USER_MODEL = 'accounts.User'

REGISTRATION = {
    'OPEN': os.getenv("REGISTRATION_OPEN", 'False').lower() in ('true', '1', 't'),
    'TOKEN_EXPIRATION_DAYS': 7,
    'ACTIVATION_EXPIRATION_DAYS': 30,
    'CONTACT_EMAIL': DEFAULT_FROM_EMAIL,
}

# with AWS SES e.g can only send from verified emails
# https://docs.aws.amazon.com/ses/latest/DeveloperGuide/verify-addresses-and-domains.html
SSO_SEND_FROM_VERIFIED_EMAIL_ADDRESSES = '%s|%s|%s' % (DEFAULT_FROM_EMAIL, SSO_NOREPLY_EMAIL, REGISTRATION['CONTACT_EMAIL'])

SILENCED_SYSTEM_CHECKS = ['django_recaptcha.recaptcha_test_key_error']

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
SESSION_COOKIE_AGE = int(os.getenv("SESSION_COOKIE_AGE", f'{60 * 60 * 24 * 7 * 2}'))  # 2 weeks
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_SAVE_EVERY_REQUEST = False
SESSION_ENGINE = 'sso.sessions.backends.jwt_cookies'
CSRF_COOKIE_HTTPONLY = os.getenv('CSRF_COOKIE_HTTPONLY', 'True').lower() in ('true', '1', 't')
CSRF_FAILURE_VIEW = 'sso.auth.views.csrf.csrf_failure'

if not (RUNNING_DEVSERVER or RUNNING_TEST):
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

# SecurityMiddleware gives us X-Content-Type-Options and Referrer-Policy. HSTS and
# the http->https redirect stay off: they belong to the proxy that terminates tls,
# and SECURE_SSL_REDIRECT would loop because the request reaches us as http.
# strict-origin-when-cross-origin, the browser default: same-origin requests keep
# the full referer, cross-origin requests only get our origin, never the path.
# same-origin (django's default) sends no referer at all to other hosts, and the
# openstreetmap tile servers answer tile requests without a referer with 403
# "Access blocked" (map widget of the organisation addresses).
# no-referrer (which keycloak sends) is not an option either: it makes the
# browser send "Origin: null" on form posts, which CsrfViewMiddleware rejects,
# and it would silently disable the referer check that guards the cookie
# authenticated api in api/views/generic.py.
SECURE_REFERRER_POLICY = 'strict-origin-when-cross-origin'
# django defaults this to same-origin, which would cut window.opener for the
# clients that open the login in a popup (display=popup).
SECURE_CROSS_ORIGIN_OPENER_POLICY = None

# silence RemovedInDjango60Warning
filterwarnings("ignore", "The FORMS_URLFIELD_ASSUME_HTTPS transitional setting is deprecated.")
FORMS_URLFIELD_ASSUME_HTTPS = True

AUTH_PASSWORD_VALIDATORS = [{
    'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    'OPTIONS': {
        'min_length': int(os.getenv('SSO_PASSWORD_MINIMUM_LENGTH', '8')), }}, {
    'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'}
]

# overwrite this if integration with other associations is required
SSO_DEFAULT_ASSOCIATION_UUID = UUID('bad2e6edff274f2f900ff3dbb26e38ce')

# set this in local_settings.py or by env var
SECRET_KEY = os.getenv('SECRET_KEY', get_random_secret_key())

# Logging
LOGGING_LEVEL_DB = os.getenv('LOGGING_LEVEL_DB', 'INFO')
LOGGING_LEVEL_SSO = os.getenv('LOGGING_LEVEL_SSO', 'DEBUG' if DEBUG else 'INFO')
LOGGING_LEVEL_ROOT = os.getenv('LOGGING_LEVEL_ROOT', 'INFO')
LOGGING_LEVEL_DJANGO = os.getenv('LOGGING_LEVEL_DJANGO', 'INFO')

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '%(levelname)s %(asctime)s %(module)s %(process)d %(thread)d %(message)s'
        },
        'simple': {
            'format': '%(levelname)s %(message)s'
        },
    },
    'filters': {
        'require_debug_false': {
            '()': 'django.utils.log.RequireDebugFalse',
        },
        'require_debug_true': {
            '()': 'django.utils.log.RequireDebugTrue',
        },
        'throttle_database_error_mails': {
            '()': 'sso.utils.log_filters.ThrottleDatabaseErrorMails',
        },
    },
    'handlers': {
        'console': {
            'level': 'DEBUG',
            'class': 'logging.StreamHandler',
            'formatter': 'simple' if DEBUG else 'verbose'
        },
        'mail_admins': {
            'level': 'ERROR',
            'filters': ['require_debug_false', 'throttle_database_error_mails'],
            'class': 'django.utils.log.AdminEmailHandler',
            'formatter': 'verbose',
        },
    },
    'loggers': {
        'django': {
            'handlers': ['console', 'mail_admins'],
            'level': LOGGING_LEVEL_DJANGO,
            'propagate': False,
        },
        'django.db.backends': {
            'handlers': ['console', 'mail_admins'],
            'level': LOGGING_LEVEL_DB,
            'propagate': False,
        },
        'sso': {
            'handlers': ['console', 'mail_admins'],
            'level': LOGGING_LEVEL_SSO,
            'propagate': False,
        },
    },
    'root': {
        'level': LOGGING_LEVEL_ROOT,
        'handlers': ['console', 'mail_admins'],
    },
}
