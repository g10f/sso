import logging
from urllib.parse import urlencode
from uuid import UUID

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import REDIRECT_FIELD_NAME, logout as auth_logout
from django.contrib.auth import get_user_model, BACKEND_SESSION_KEY
from django.contrib.sites.shortcuts import get_current_site
from django.core import signing
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from django.http import HttpResponseRedirect
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import reverse_lazy, reverse
from django.utils.decorators import method_decorator
from django.utils.encoding import force_str
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.generic.edit import FormView
from sso.auth import KEYCLOAK_SID_KEY, is_otp_login, auth_login
from sso.auth.forms import EmailAuthenticationForm, AuthenticationTokenForm
from sso.auth.models import Device
from sso.auth.utils import get_safe_login_redirect_url, get_request_param, get_device_classes_for_user
from sso.middleware import revision_exempt
from jwt import InvalidTokenError
from sso.oauth2.crypt import loads_jwt
from sso.oauth2.models import allowed_hosts, post_logout_redirect_uris, Client
from sso.oauth2.models import get_oauth2_cancel_url
from sso.utils.http import HttpPostLogoutRedirect
from sso.utils.url import get_safe_redirect_uri, REDIRECT_URI_FIELD_NAME, update_url, remove_value_from_url_param
from throttle.decorators import throttle, HttpResponseTooManyRequests, is_throttling_disabled

SALT = 'sso.auth.views.LoginView'
TWO_FACTOR_PARAM = 'two_factor'
OIDC_LOGOUT_REDIRECT_FIELD_NAME = 'post_logout_redirect_uri'
OIDC_ID_TOKEN_HINT = 'id_token_hint'
OIDC_STATE = 'state'
# Failed second factor attempts are counted per account: after MAX_FAILED_TOKEN_ATTEMPTS wrong codes the
# account has to wait until FAILED_TOKEN_ATTEMPTS_DURATION seconds after the first of them have passed.
MAX_FAILED_TOKEN_ATTEMPTS = 10
FAILED_TOKEN_ATTEMPTS_DURATION = 300

logger = logging.getLogger(__name__)


def get_login_success_url(request, user, mfa_check=True):
    """
    Where a successful login continues: the safe next url without prompt=login (the login was
    done here), or first the page of a required action.
    """
    return get_success_url(user, get_safe_login_redirect_url(request), request.GET.get('display'), mfa_check)


def get_success_url(user, next_url, display=None, mfa_check=True):
    """next_url must be checked by the caller, e.g. with get_safe_login_redirect_url"""
    success_url = remove_value_from_url_param(next_url, 'prompt', 'login')
    query_string = {REDIRECT_FIELD_NAME: success_url}
    if mfa_check and user.is_mfa_required and display not in ['popup']:
        return "%s?%s" % (reverse('auth:mfa-detail'), urlencode(query_string))
    if user.is_picture_required and display not in ['popup']:
        return "%s?%s" % (reverse('accounts:profile'), urlencode(query_string))
    return success_url


def get_token_url(user_id, expiry, redirect_url, backend, display, device_id):
    user_data = signing.dumps({'user_id': user_id, 'backend': backend, 'expiry': expiry}, salt=SALT)
    query_string = {REDIRECT_FIELD_NAME: redirect_url}
    if display:
        query_string['display'] = display

    return "%s?%s" % (reverse('auth:token', kwargs={'user_data': user_data, 'device_id': device_id}), urlencode(query_string))


class LoginView(FormView):
    template_name = 'sso_auth/login.html'
    form_class = EmailAuthenticationForm
    success_url = reverse_lazy('home')
    is_two_factor_required = False

    @method_decorator(revision_exempt)
    @method_decorator(sensitive_post_parameters())
    @method_decorator(never_cache)
    @method_decorator(throttle(duration=settings.SSO_THROTTLING_DURATION, max_calls=settings.SSO_THROTTLING_MAX_CALLS,
                               key_fields=['username']))
    def dispatch(self, request, *args, **kwargs):
        if settings.SSO_KEYCLOAK_LOGIN:
            # GET and POST: the passwords in the SSO are outdated
            query = request.GET.urlencode()
            return redirect(reverse('keycloak:login') + (f'?{query}' if query else ''))
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        self.is_two_factor_required = get_request_param(request, 'two_factor', False) is not False
        user = request.user
        if self.is_two_factor_required and user.is_authenticated and user.device_set.filter(confirmed=True).exists():
            session = request.session
            redirect_url = get_safe_login_redirect_url(request)
            expiry = 0 if session.get_expire_at_browser_close() else settings.SESSION_COOKIE_AGE
            backend = session[BACKEND_SESSION_KEY]
            device_cls = is_otp_login(user, self.is_two_factor_required)
            display = request.GET.get('display')
            token_url = get_token_url(user.id, expiry, redirect_url, backend, display, device_cls.get_device_id())
            return redirect(token_url)

        return super().get(request, *args, **kwargs)

    def get_initial(self):
        initial = super().get_initial()
        initial['remember_me'] = not self.request.session.get_expire_at_browser_close()
        return initial

    def form_valid(self, form):
        user = form.get_user()
        redirect_url = get_safe_login_redirect_url(self.request)

        # if 2-nd factor available, send token
        self.is_two_factor_required = get_request_param(self.request, TWO_FACTOR_PARAM, 'False').lower() in ('true', '1', 't')
        expiry = settings.SESSION_COOKIE_AGE if form.cleaned_data.get('remember_me', False) else 0
        device_cls = is_otp_login(user, self.is_two_factor_required)
        display = self.request.GET.get('display')

        if device_cls:
            try:
                self.success_url = get_token_url(user.id, expiry, redirect_url, user.backend, display, device_cls.get_device_id())
            except Exception as e:
                messages.error(self.request, _('Device error, select another device. (%(error)s)') % {'error': force_str(e)})
                return self.render_to_response(self.get_context_data(form=form))

        else:
            self.success_url = get_login_success_url(self.request, user)
            user._auth_session_expiry = expiry  # used to update the session in auth_login
            auth_login(self.request, user)

        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        redirect_url = get_safe_login_redirect_url(self.request)
        context['cancel_url'] = get_oauth2_cancel_url(redirect_url)
        context['site_name'] = settings.SSO_SITE_NAME
        context['display'] = get_request_param(self.request, 'display', 'page')
        return context


class TokenView(FormView):
    template_name = 'sso_auth/token.html'
    form_class = AuthenticationTokenForm
    success_url = reverse_lazy('home')
    user = None
    device_cls = None
    expiry = 0
    challenges = None
    error_messages = {'signature_expired': _("The login process took too long. Please try again."), }

    @method_decorator(revision_exempt)
    @method_decorator(sensitive_post_parameters())
    @method_decorator(never_cache)
    @method_decorator(throttle(duration=30, max_calls=12))
    def dispatch(self, *args, **kwargs):
        try:
            user_data = signing.loads(self.kwargs['user_data'], salt=SALT, max_age=settings.SSO_LOGIN_MAX_AGE)
            self.expiry = user_data['expiry']
            self.user = get_user_model().objects.get(pk=user_data['user_id'])
            self.user.backend = user_data['backend']
        except signing.SignatureExpired as e:
            logger.info(e)
            message = self.error_messages['signature_expired']
            messages.add_message(self.request, level=messages.ERROR, message=message, fail_silently=True)
            # redirect to login page with correct next url
            return redirect(get_safe_login_redirect_url(self.request))
        except (signing.BadSignature, ObjectDoesNotExist) as e:
            # tampered/invalid token or unknown user: do not raise a server error,
            # just send the user back to the login page
            logger.info(e)
            return redirect(get_safe_login_redirect_url(self.request))

        # The throttle decorator counts per client IP and URL, and every password login creates a new URL.
        # Without a limit per account, somebody who knows the password could try out the one-time codes.
        if self.request.method == 'POST' and self.has_too_many_failed_attempts():
            logger.warning('too many failed second factor attempts for user %s', self.user.pk)
            return HttpResponseTooManyRequests(
                'Too many failed attempts. Please wait a few minutes before you try again.')

        return super().dispatch(*args, **kwargs)

    def failed_attempts_cache_key(self):
        return 'sso.auth.failed_token_attempts.%s' % self.user.pk

    def has_too_many_failed_attempts(self):
        if is_throttling_disabled():
            return False
        return cache.get(self.failed_attempts_cache_key(), 0) >= MAX_FAILED_TOKEN_ATTEMPTS

    def count_failed_attempt(self):
        key = self.failed_attempts_cache_key()
        # add() only sets the key when it does not exist, so the time window starts with the first failure
        # and is not extended by later ones; incr() is atomic
        cache.add(key, 0, FAILED_TOKEN_ATTEMPTS_DURATION)
        try:
            cache.incr(key)
        except ValueError:
            # the key expired between add() and incr()
            cache.add(key, 1, FAILED_TOKEN_ATTEMPTS_DURATION)

    def form_invalid(self, form):
        self.count_failed_attempt()
        return super().form_invalid(form)

    def get_form_class(self):
        self.device_cls = Device.get_subclass(self.kwargs['device_id'])
        return self.device_cls.login_form_class()

    def get_template_names(self):
        try:
            return self.device_cls.login_form_templates()
        except RuntimeError:
            return super().get_template_names()

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['user'] = self.user
        return kwargs

    def post(self, request, *args, **kwargs):
        if request.POST.get('resend_token'):
            return redirect("%s?%s" % (self.request.path, self.request.GET.urlencode()))

        return super().post(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        """
        Adds user's default and backup devices to the context.
        """
        context = super().get_context_data(**kwargs)

        device_classes = get_device_classes_for_user(self.user)
        other_devices = []
        for device_cls in filter(lambda d: d != self.device_cls, device_classes):
            device_info = {'name': device_cls.default_name(),
                'url': "%s?%s" % (reverse('auth:token', kwargs={'user_data': self.kwargs['user_data'], 'device_id': device_cls.get_device_id()}), self.request.GET.urlencode())}
            other_devices.append(device_info)

        context['other_devices'] = other_devices
        context['device_cls'] = self.device_cls
        redirect_url = get_safe_login_redirect_url(self.request)
        context['cancel_url'] = get_oauth2_cancel_url(redirect_url)
        context['display'] = get_request_param(self.request, 'display', 'page')
        return context

    def get_initial(self):
        initial = super().get_initial()
        if self.request.method == 'GET':
            initial.update({'challenges': self.device_cls.challenges(self.user)})
        else:
            initial.update({'challenges': self.request.POST.get('challenges')})

        return initial

    def form_valid(self, form):
        user = form.user
        user._auth_device_id = form.device.id
        user._auth_session_expiry = self.expiry
        auth_login(self.request, form.user)
        self.success_url = get_login_success_url(self.request, user, mfa_check=False)
        return super().form_valid(form)


@never_cache
def logout(request, next_page=None, template_name='sso_auth/logged_out.html', redirect_field_name=REDIRECT_FIELD_NAME, current_app=None, extra_context=None):
    """
    Logs out the user and displays 'You are logged out' message.
    see http://openid.net/specs/openid-connect-session-1_0.html#RPLogout
    """
    # save the user
    user = request.user
    keycloak_session_id = request.session.get(KEYCLOAK_SID_KEY)
    auth_logout(request)
    if keycloak_session_id and settings.SSO_KEYCLOAK_LOGIN:
        from sso.keycloak.views import end_keycloak_session
        end_keycloak_session(keycloak_session_id)
    # 1. check if we have a post_logout_redirect_uri which is registered
    redirect_to = settings.LOGIN_REDIRECT_URL
    redirect_uri = get_request_param(request, OIDC_LOGOUT_REDIRECT_FIELD_NAME)
    allowed_schemes = ['http', 'https']
    if redirect_uri:
        id_token = get_request_param(request, OIDC_ID_TOKEN_HINT)
        if id_token:
            try:
                # token maybe expired
                data = loads_jwt(id_token, options={"verify_exp": False, "verify_aud": False})
                if user.is_anonymous or user.uuid == UUID(data['sub']):
                    client = Client.objects.get(uuid=data['aud'])
                    if redirect_uri in client.post_logout_redirect_uris.split():
                        # allow unsafe schemes
                        redirect_to = redirect_uri
                        allowed_schemes = None
            except (InvalidTokenError, ValueError, KeyError, ObjectDoesNotExist) as e:
                # invalid/tampered id_token_hint: ignore it and keep safe schemes only
                logger.info(e)
        else:
            # if no OIDC_ID_TOKEN_HINT is there, allow only safe schemes
            if redirect_uri in post_logout_redirect_uris():
                redirect_to = redirect_uri
        redirect_to = update_url(redirect_to, {OIDC_STATE: get_request_param(request, OIDC_STATE)})
        return HttpPostLogoutRedirect(redirect_to=redirect_to, allowed_schemes=allowed_schemes)
    else:
        # deprecated logic
        redirect_uris = [redirect_field_name, REDIRECT_URI_FIELD_NAME, OIDC_LOGOUT_REDIRECT_FIELD_NAME]
        redirect_to = get_safe_redirect_uri(request, allowed_hosts(), redirect_uris)
        if redirect_to:
            return HttpPostLogoutRedirect(redirect_to=redirect_to, allowed_schemes=['http', 'https'])

    if next_page is None:
        current_site = get_current_site(request)
        site_name = settings.SSO_SITE_NAME
        context = {'site': current_site, 'site_name': site_name, 'title': _('Logged out')}
        if extra_context is not None:
            context.update(extra_context)
        if current_app is not None:
            request.current_app = current_app
        return TemplateResponse(request, template_name, context)
    else:
        # Redirect to this page until the session has been cleared.
        return HttpResponseRedirect(next_page or request.path)
