import logging

from django.core.cache import cache
from django.db import InterfaceError, OperationalError

# While the database is down (a failover, a maintenance window), every request fails with the same error.
# One admin mail per period is enough to know about it; the console log still gets every error.
DATABASE_ERROR_MAIL_PERIOD_SECONDS = 15 * 60
DATABASE_ERROR_MAIL_CACHE_KEY = 'mail_admins_database_error'


def is_database_error(record):
    if not record.exc_info:
        return False
    exception = record.exc_info[1]
    return isinstance(exception, (OperationalError, InterfaceError))


class ThrottleDatabaseErrorMails(logging.Filter):
    """
    Lets through the first database error per period and drops the further ones.
    All other records pass unchanged. The marker is in the cache, so the limit holds across all pods.
    """

    def filter(self, record):
        if not is_database_error(record):
            return True
        try:
            if cache.add(DATABASE_ERROR_MAIL_CACHE_KEY, True, timeout=DATABASE_ERROR_MAIL_PERIOD_SECONDS):
                # the first database error in this period
                return True
            # SSOCache ignores memcached errors, so add() also returns False when memcached is unreachable.
            # Drop the mail only if the marker can be read back, otherwise no mail at all would be sent.
            return cache.get(DATABASE_ERROR_MAIL_CACHE_KEY) is None
        except Exception:
            # Without a working cache a mail too many is better than a missing one.
            return True
