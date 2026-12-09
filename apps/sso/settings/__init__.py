import logging

logger = logging.getLogger(__name__)

from .defaults import *
# Try loading local settings
try:
    from .local_settings import *
except ImportError as e:
    logger.info(e)

# /healthz/ for the readiness probe must be the first middleware, also when local settings (e.g. a theme) replace
# MIDDLEWARE: it answers before the host check, the session and the database.
HEALTHZ_MIDDLEWARE = 'sso.utils.healthz.HealthzMiddleware'
MIDDLEWARE = [HEALTHZ_MIDDLEWARE] + [middleware for middleware in MIDDLEWARE if middleware != HEALTHZ_MIDDLEWARE]
