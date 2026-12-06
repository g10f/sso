import importlib
import os
from unittest import mock

from celery import Celery
from django.test import SimpleTestCase, override_settings

from sso.settings import defaults


class CeleryQueueTypeTests(SimpleTestCase):
    """
    CELERY_TASK_DEFAULT_QUEUE_TYPE selects the RabbitMQ type of the task queue.
    """
    def load_defaults(self, **env):
        with mock.patch.dict(os.environ, env):
            if 'CELERY_TASK_DEFAULT_QUEUE_TYPE' not in env:
                os.environ.pop('CELERY_TASK_DEFAULT_QUEUE_TYPE', None)
            return importlib.reload(defaults)

    def tearDown(self):
        importlib.reload(defaults)

    def test_classic_by_default(self):
        settings = self.load_defaults()
        self.assertEqual('classic', settings.CELERY_TASK_DEFAULT_QUEUE_TYPE)
        self.assertEqual({}, settings.CELERY_BROKER_TRANSPORT_OPTIONS)
        self.assertEqual('direct', settings.CELERY_TASK_DEFAULT_EXCHANGE_TYPE)

    def test_quorum_enables_publisher_confirms_and_a_topic_exchange(self):
        settings = self.load_defaults(CELERY_TASK_DEFAULT_QUEUE_TYPE='quorum')
        self.assertEqual('quorum', settings.CELERY_TASK_DEFAULT_QUEUE_TYPE)
        self.assertEqual({'confirm_publish': True}, settings.CELERY_BROKER_TRANSPORT_OPTIONS)
        self.assertEqual('topic', settings.CELERY_TASK_DEFAULT_EXCHANGE_TYPE)

    @override_settings(CELERY_TASK_DEFAULT_QUEUE_TYPE='quorum', CELERY_BROKER_TRANSPORT_OPTIONS={'confirm_publish': True},
                       CELERY_TASK_DEFAULT_EXCHANGE_TYPE='topic')
    def test_celery_declares_a_quorum_queue_on_a_topic_exchange(self):
        app = Celery('sso')
        app.config_from_object('django.conf:settings', namespace='CELERY')
        queue = app.amqp.queues[app.conf.task_default_queue]
        self.assertEqual({'x-queue-type': 'quorum'}, queue.queue_arguments)
        self.assertEqual('topic', queue.exchange.type)
        self.assertEqual({'confirm_publish': True}, app.conf.broker_transport_options)
