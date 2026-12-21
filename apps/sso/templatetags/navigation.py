"""The apps menu of the navigation bar (include/global_navigation.html)."""
from urllib.parse import urlsplit

from django.conf import settings
from django.template import Library

register = Library()


def is_this_app(application, request):
    """
    Whether the application is the SSO itself: the application with SSO_APP_UUID, or one whose link has the host of
    the request (an installation may have registered the SSO under another uuid).
    """
    if application.uuid == settings.SSO_APP_UUID:
        return True
    return urlsplit(application.url).netloc.lower() == request.get_host().lower()


@register.simple_tag(takes_context=True)
def navigation_apps(context):
    """
    The other apps of the logged-in user for the apps menu: the SSO itself is left out, its name is already at the
    left of the bar. Empty if there is no other app; the bar then has no apps menu.
    """
    request = context['request']
    return [app for app in request.user.get_global_navigation_urls() if not is_this_app(app, request)]
