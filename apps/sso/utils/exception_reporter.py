"""
Exception reporter and filter that keep credentials out of error mails and error pages.

The same file is kept as an identical copy in the Django projects that send error mails (compare with diff).
Activate both in the settings:
    DEFAULT_EXCEPTION_REPORTER = '<package>.exception_reporter.CredentialsSafeExceptionReporter'
    DEFAULT_EXCEPTION_REPORTER_FILTER = '<package>.exception_reporter.CredentialsSafeExceptionReporterFilter'

Django's SafeExceptionReporterFilter hides settings and request headers only by their name (API, TOKEN, KEY,
SECRET, PASS, ...) and POST parameters only for views decorated with sensitive_post_parameters. GET parameters and
the request URL and the text of the exception are never cleaned. The error mails showed:
- URLs with a password in settings whose name does not look secret, e.g. CELERY_BROKER_URL / BROKER_URL
- client_secret, codes and tokens posted to the OAuth2 endpoints, which have no sensitive_post_parameters
- the authorization code in the query string of an OIDC callback (?code=...)

What is cleaned in addition:
- user:password@ in every URL of a setting, a request header (META) and the exception text
- POST and GET parameters with a secret name, in every view, also inside query strings in META (QUERY_STRING,
  REQUEST_URI, HTTP_REFERER, ...) and the exception text
Not cleaned: the subject of the mail (the log message), and local variables of the traceback, which only the HTML
variant of the mail shows (AdminEmailHandler include_html, off in our projects).
"""
import re

from django.http import QueryDict
from django.views.debug import ExceptionReporter, SafeExceptionReporterFilter

SUBSTITUTE = SafeExceptionReporterFilter.cleansed_substitute

# user:password@ or token@ after the scheme of a URL, e.g. amqps://user:password@host/vhost or redis://:pw@host/0.
# The scheme is limited to 30 characters and must not follow a scheme character, so that a long string like
# 'a.a.a.a...' can't make the search slow: every start position is checked only once with a short scheme.
URL_CREDENTIALS = re.compile(r'(?<![a-z0-9+.-])(?P<scheme>[a-z][a-z0-9+.-]{0,30}://)[^/\s@]+@', re.IGNORECASE)

# a name=value pair in a query string or form body, or in a sentence like "... with refresh_token=abc":
# starts at the beginning, after ? & ; or after white space
QUERY_PARAMETER = re.compile(r'(?P<start>^|[?&;\s])(?P<name>[^=&;?#\s]{1,100})=(?P<value>[^&;#\s]*)')

# Secret names of parameters next to Django's hidden_settings (API, AUTH, TOKEN, KEY, SECRET, PASS, SIGNATURE,
# HTTP_COOKIE as parts of a name): code, code_verifier, code_challenge, otp, assertion (also with a suffix) and the
# OAuth2 device_code and user_code. Not as parts of a name, so that status_code, encode, postcode or footprint
# stay visible.
SECRET_WORDS = re.compile(r'^(code|otp|assertion)([_-]|$)|^(device|user)_code$', re.IGNORECASE)


def is_secret_name(name):
    name = str(name)
    return bool(SafeExceptionReporterFilter.hidden_settings.search(name) or SECRET_WORDS.search(name))


def hide_query_parameters(text):
    def hide(match):
        if is_secret_name(match.group('name')):
            return f"{match.group('start')}{match.group('name')}={SUBSTITUTE}"
        return match.group(0)
    return QUERY_PARAMETER.sub(hide, text)


def remove_credentials(value):
    """Remove passwords in URLs and secret query parameters from a string; other values are returned as they are."""
    if not isinstance(value, str):
        return value
    # the checks for '://' and '=' skip the regular expressions for the many strings that can't contain a secret
    if '://' in value:
        value = URL_CREDENTIALS.sub(rf'\g<scheme>{SUBSTITUTE}@', value)
    if '=' in value:
        value = hide_query_parameters(value)
    return value


class CredentialsSafeExceptionReporterFilter(SafeExceptionReporterFilter):

    def cleanse_setting(self, key, value):
        # Called for every setting and request header, and recursively for the items of dicts, lists and tuples,
        # so a URL nested in e.g. CACHES or DATABASES is cleaned too.
        return remove_credentials(super().cleanse_setting(key, value))

    def hide_secret_parameters(self, request, multivaluedict):
        if not self.is_active(request):
            return multivaluedict
        secret_names = [name for name in multivaluedict if is_secret_name(name)]
        if not secret_names:
            return multivaluedict
        # request.POST and request.GET are immutable, the copy is not
        cleansed = multivaluedict.copy()
        for name in secret_names:
            cleansed[name] = self.cleansed_substitute
        return cleansed

    def get_post_parameters(self, request):
        post_parameters = super().get_post_parameters(request)
        if request is None:
            return post_parameters
        return self.hide_secret_parameters(request, post_parameters)

    def get_cleansed_multivaluedict(self, request, multivaluedict):
        multivaluedict = super().get_cleansed_multivaluedict(request, multivaluedict)
        if isinstance(multivaluedict, QueryDict):
            return self.hide_secret_parameters(request, multivaluedict)
        return multivaluedict


class CredentialsSafeExceptionReporter(ExceptionReporter):
    """Cleans what Django puts into the report without asking the filter: GET parameters, the request URL and the
    exception text."""

    def get_traceback_data(self):
        data = super().get_traceback_data()
        # the filter is this module's filter as long as both settings are set together
        uses_our_filter = isinstance(self.filter, CredentialsSafeExceptionReporterFilter)
        if uses_our_filter and self.request is not None and 'request_GET_items' in data:
            data['request_GET_items'] = self.filter.hide_secret_parameters(self.request, self.request.GET).items()
        if self.filter.is_active(self.request):
            # request_insecure_uri is the "Request URL" line with the query string. Since Django 6.0
            # exception_value is the exception itself, not its text, so it is converted first (the templates
            # show it as text anyway).
            for key in ('exception_value', 'exception_notes', 'unicode_hint', 'request_insecure_uri'):
                if data.get(key) is not None:
                    data[key] = remove_credentials(str(data[key]))
        return data
