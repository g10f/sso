import datetime
import logging

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator as default_pwd_reset_token_generator
from django.contrib.sites.shortcuts import get_current_site
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.utils.timezone import now
from sso.accounts.tokens import email_confirm_token_generator
from sso.utils.email import send_mail
from sso.utils.url import get_base_url
from sso.utils.translation import i18n_email_msg_and_subj

logger = logging.getLogger(__name__)


def send_account_created_email(user, request, token_generator=default_pwd_reset_token_generator,
                               email_template_name='accounts/email/account_created_email.txt',
                               subject_template_name='accounts/email/account_created_email_subject.txt',
                               apply_async=None,
                               countdown=0
                               ):
    if settings.SSO_KEYCLOAK_LOGIN:
        # the mail has a link to set the password
        from sso.keycloak.account import send_password_email
        send_password_email(user, request)
        return
    use_https = request.is_secure()
    current_site = get_current_site(request)
    site_name = settings.SSO_SITE_NAME
    domain = current_site.domain
    user_primary_email = request.user.primary_email()
    reply_to = [user_primary_email.email] if user_primary_email else None
    expiration_date = now() + datetime.timedelta(seconds=settings.PASSWORD_RESET_TIMEOUT)
    email = user.primary_email()
    c = {
        'email': email,
        'first_name': user.first_name,
        'username': user.username,
        'domain': domain,
        'site_name': site_name,
        'uid': urlsafe_base64_encode(force_bytes(user.pk)),
        'token': token_generator.make_token(user),
        'protocol': use_https and 'https' or 'http',
        'expiration_date': expiration_date
    }
    # use the user language or the default language (en-us)
    language = user.language if user.language else settings.LANGUAGE_CODE
    message, subject = i18n_email_msg_and_subj(c, email_template_name, subject_template_name, language)

    user.email_user(subject, message, reply_to=reply_to, fail_silently=settings.DEBUG, apply_async=apply_async,
                    countdown=countdown, bcc=reply_to)


def send_2fa_reset_email(user, request, email_template_name='accounts/email/2fa_reset_email.txt',
                         subject_template_name='accounts/email/2fa_reset_email_subject.txt'):
    """
    If the user did not ask an administrator for it (somebody else pretended to have lost the phone), this mail is the only
    warning. Returns False if it could not be sent.
    """
    if user.primary_email() is None:
        return False
    if settings.SSO_KEYCLOAK_LOGIN:
        from sso.keycloak.account import security_page
        url = security_page()
    else:
        url = get_base_url(request) + reverse('auth:mfa-detail')
    admin_email = request.user.primary_email()
    c = {'first_name': user.first_name, 'username': user.username, 'site_name': settings.SSO_SITE_NAME, 'url': url}
    language = user.language if user.language else settings.LANGUAGE_CODE
    message, subject = i18n_email_msg_and_subj(c, email_template_name, subject_template_name, language)
    try:
        user.email_user(subject, message, reply_to=[admin_email.email] if admin_email else None)
    except Exception:  # whatever is wrong with the mail server: an error would roll back the log entry of the reset
        logger.exception('User %s was not informed about the reset of the second factor', user.pk)
        return False
    return True


def send_useremail_confirmation(user_email, request, token_generator=email_confirm_token_generator,
                                email_template_name='accounts/email/useremail_confirm_email.txt',
                                subject_template_name='accounts/email/useremail_confirm_email_subject.txt'
                                ):
    use_https = request.is_secure()
    current_site = get_current_site(request)
    site_name = settings.SSO_SITE_NAME
    domain = current_site.domain
    expiration_date = now() + datetime.timedelta(minutes=settings.SSO_EMAIL_CONFIRM_TIMEOUT_MINUTES)
    user = user_email.user
    c = {
        'user_email': user_email.email,
        'first_name': user.first_name,
        'username': user.username,
        'domain': domain,
        'site_name': site_name,
        'uid': urlsafe_base64_encode(force_bytes(user_email.pk)),
        'token': token_generator.make_token(user_email),
        'protocol': use_https and 'https' or 'http',
        'expiration_date': expiration_date
    }
    # use the user language or the current language from the browser
    message, subject = i18n_email_msg_and_subj(c, email_template_name, subject_template_name, user.language)
    send_mail(subject, message, recipient_list=[user_email.email], fail_silently=settings.DEBUG)


def send_mail_managers(subject, message, fail_silently=False, html_message=None, reply_to=None):
    """Sends a message to the managers, as defined by the MANAGERS setting."""
    if not settings.MANAGERS:
        return
    recipient_list = [a[1] for a in settings.MANAGERS]
    subject = '%s%s' % (settings.EMAIL_SUBJECT_PREFIX, subject)

    send_mail(subject, message, recipient_list=recipient_list, fail_silently=fail_silently, html_message=html_message,
              reply_to=reply_to)
