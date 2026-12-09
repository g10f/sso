from django.conf import settings
from django.test import TestCase


class HealthzTest(TestCase):

    def test_is_the_first_middleware(self):
        self.assertEqual(settings.MIDDLEWARE[0], 'sso.utils.healthz.HealthzMiddleware')

    def test_answers_without_database_and_for_any_host(self):
        # the probe of Kubernetes sends the pod IP or a host that may not be in ALLOWED_HOSTS
        with self.assertNumQueries(0):
            response = self.client.get('/healthz/', HTTP_HOST='10.0.0.1:8000')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b'ok')
        self.assertEqual(response['Cache-Control'], 'no-store')

    def test_without_slash_and_head(self):
        self.assertEqual(self.client.get('/healthz').status_code, 200)
        self.assertEqual(self.client.head('/healthz/').status_code, 200)

    def test_other_methods_and_paths_go_to_the_app(self):
        self.assertNotEqual(self.client.post('/healthz/').content, b'ok')
        self.assertNotEqual(self.client.get('/healthz/x').content, b'ok')
