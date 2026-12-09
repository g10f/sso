"""
/healthz/ for the readiness probe of Kubernetes.

The same file is kept as an identical copy in the Django projects that run in Kubernetes (compare with diff).

The probe used to request /, which queries the database: when CloudNativePG switched the primary, the probe
requests failed with errors that were sent as error mails. /healthz/ answers "ok" as soon as a worker has loaded the
app, without the database, the session or the cache.

The middleware must be the first in MIDDLEWARE: it answers before the other middleware run, e.g. CommonMiddleware,
which checks the Host header against ALLOWED_HOSTS, or SecurityMiddleware, which redirects to https.
"""
from django.http import HttpResponse

HEALTHZ_PATHS = ('/healthz/', '/healthz')


class HealthzMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info in HEALTHZ_PATHS and request.method in ('GET', 'HEAD'):
            response = HttpResponse('ok', content_type='text/plain')
            response['Cache-Control'] = 'no-store'
            return response
        return self.get_response(request)
