from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.conf import settings
from django.template import Context, Template
from django.test import RequestFactory, SimpleTestCase, override_settings

TEMPLATE = Template('{% load navigation %}{% navigation_apps as apps %}'
                    '{% for app in apps %}[{{ app.title }}{% if app.is_current_app %}*{% endif %}]{% endfor %}')


def render_apps(*apps):
    request = RequestFactory().get('/', HTTP_HOST='sso.example.org')
    request.user = mock.Mock(get_global_navigation_urls=mock.Mock(return_value=list(apps)))
    return TEMPLATE.render(Context({'request': request}))


def app(title, url, uuid=None):
    return SimpleNamespace(title=title, url=url, uuid=uuid or uuid4())


@override_settings(ALLOWED_HOSTS=['sso.example.org'])
class NavigationAppsTests(SimpleTestCase):
    """The apps menu lists all apps and marks the SSO itself (*); without another app there is no menu."""

    def test_the_sso_itself_is_marked_as_the_current_app(self):
        html = render_apps(app('SSO', 'https://sso.example.org/'), app('Wiki', 'https://wiki.example.org/'))
        self.assertEqual('[SSO*][Wiki]', html)

    def test_no_menu_with_only_the_sso_or_no_apps(self):
        self.assertEqual('', render_apps(app('SSO', 'https://sso.example.org/accounts/')))
        self.assertEqual('', render_apps())

    def test_menu_without_the_sso_in_it(self):
        self.assertEqual('[Wiki]', render_apps(app('Wiki', 'https://wiki.example.org/')))

    def test_the_sso_is_also_recognised_by_its_uuid(self):
        # e.g. the SSO registered with another host name than the one of the request
        html = render_apps(app('SSO', 'https://login.example.org/', uuid=settings.SSO_APP_UUID),
                           app('Wiki', 'https://wiki.example.org/'))
        self.assertEqual('[SSO*][Wiki]', html)

    def test_host_is_compared_without_case(self):
        self.assertEqual('', render_apps(app('SSO', 'https://SSO.example.org/')))
