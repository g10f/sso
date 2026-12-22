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
    The apps of the logged-in user for the apps menu. The SSO itself stays in the list and is marked with
    is_current_app, so that the menu looks the same in every app. Empty if there is no other app than the SSO:
    a menu that only leads to the page the user is on is left out.
    """
    request = context['request']
    apps = list(request.user.get_global_navigation_urls())
    for app in apps:
        app.is_current_app = is_this_app(app, request)
    if all(app.is_current_app for app in apps):
        return []
    return apps
