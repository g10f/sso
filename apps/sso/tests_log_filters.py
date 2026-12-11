import logging
import sys
from unittest import mock

from django.core.cache import cache
from django.db import OperationalError
from django.test import SimpleTestCase, override_settings

from sso.utils.log_filters import ThrottleDatabaseErrorMails


def error_record(exception):
    try:
        raise exception
    except Exception:
        exc_info = sys.exc_info()
    return logging.LogRecord('django.request', logging.ERROR, __file__, 1, 'Internal Server Error', None, exc_info)


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
class ThrottleDatabaseErrorMailsTest(SimpleTestCase):

    def setUp(self):
        cache.clear()
        self.mail_filter = ThrottleDatabaseErrorMails()

    def test_first_database_error_is_mailed_and_the_next_ones_are_not(self):
        self.assertTrue(self.mail_filter.filter(error_record(OperationalError('connection failed'))))
        self.assertFalse(self.mail_filter.filter(error_record(OperationalError('connection failed'))))

    def test_other_errors_are_always_mailed(self):
        self.mail_filter.filter(error_record(OperationalError('connection failed')))
        self.assertTrue(self.mail_filter.filter(error_record(ValueError('something else'))))
        self.assertTrue(self.mail_filter.filter(error_record(ValueError('something else'))))
        record = logging.LogRecord('sso', logging.ERROR, __file__, 1, 'no exception', None, None)
        self.assertTrue(self.mail_filter.filter(record))

    def test_mailed_again_after_the_period(self):
        self.mail_filter.filter(error_record(OperationalError('connection failed')))
        cache.clear()  # the marker has expired
        self.assertTrue(self.mail_filter.filter(error_record(OperationalError('connection failed'))))

    def test_mailed_when_memcached_is_unreachable(self):
        # SSOCache ignores memcached errors: add() returns False and get() returns None
        with mock.patch('sso.utils.log_filters.cache') as unreachable_cache:
            unreachable_cache.add.return_value = False
            unreachable_cache.get.return_value = None
            self.assertTrue(self.mail_filter.filter(error_record(OperationalError('connection failed'))))

    def test_mailed_when_the_cache_raises(self):
        with mock.patch('sso.utils.log_filters.cache') as broken_cache:
            broken_cache.add.side_effect = ConnectionError('cache down')
            self.assertTrue(self.mail_filter.filter(error_record(OperationalError('connection failed'))))

    def test_filter_is_on_the_mail_handler(self):
        mail_handlers = [handler for handler in logging.getLogger('django').handlers
                         if handler.__class__.__name__ == 'AdminEmailHandler']
        self.assertEqual(len(mail_handlers), 1)
        self.assertTrue(any(isinstance(f, ThrottleDatabaseErrorMails) for f in mail_handlers[0].filters))
