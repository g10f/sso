import importlib
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage, default_storage
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils.timezone import now

from sso.accounts.management.commands.cleanup_users import clean_pictures
from sso.settings import defaults
from sso.storage import MediaS3Storage, walk_files

MEDIA_S3_ENV = {
    'MEDIA_S3_BUCKET': 'sso-media',
    'MEDIA_S3_ENDPOINT_URL': 'https://fsn1.your-objectstorage.com',
    'MEDIA_S3_REGION': 'fsn1',
    'MEDIA_S3_ACCESS_KEY_ID': 'key-id',
    'MEDIA_S3_SECRET_ACCESS_KEY': 'secret',
    'MEDIA_S3_ADDRESSING_STYLE': 'path',
}


class MediaStorageSettingsTests(SimpleTestCase):
    """
    MEDIA_S3_BUCKET switches the media files from the filesystem to an S3 bucket.
    """
    def load_defaults(self, **env):
        with mock.patch.dict(os.environ, env):
            for name in MEDIA_S3_ENV.keys() - env.keys():
                os.environ.pop(name, None)
            return importlib.reload(defaults)

    def tearDown(self):
        importlib.reload(defaults)

    def test_filesystem_by_default(self):
        loaded = self.load_defaults()
        self.assertEqual({"BACKEND": "django.core.files.storage.FileSystemStorage"}, loaded.MEDIA_STORAGE)

    def test_bucket_selects_s3_storage_with_the_settings_from_the_environment(self):
        loaded = self.load_defaults(**MEDIA_S3_ENV)
        options = dict(loaded.MEDIA_STORAGE["OPTIONS"])
        # botocore's Config has no equality, so its values are checked one by one
        client_config = options.pop("client_config")
        self.assertEqual("sso.storage.MediaS3Storage", loaded.MEDIA_STORAGE["BACKEND"])
        self.assertEqual({
            "bucket_name": 'sso-media',
            "endpoint_url": 'https://fsn1.your-objectstorage.com',
            "region_name": 'fsn1',
            "access_key": 'key-id',
            "secret_key": 'secret',
            "file_overwrite": False,
        }, options)
        self.assertEqual({"addressing_style": 'path'}, client_config.s3)
        self.assertEqual(5, client_config.connect_timeout)
        self.assertEqual(15, client_config.read_timeout)
        self.assertEqual({"max_attempts": 2}, client_config.retries)

    def test_storage_keeps_the_timeouts_and_the_addressing_style(self):
        loaded = self.load_defaults(**MEDIA_S3_ENV)
        storage = MediaS3Storage(**loaded.MEDIA_STORAGE["OPTIONS"])
        self.assertEqual({"addressing_style": 'path'}, storage.client_config.s3)
        self.assertEqual(5, storage.client_config.connect_timeout)


class MediaS3StorageTests(SimpleTestCase):
    @override_settings(MEDIA_URL='https://sso.example.org/media/')
    def test_url_is_media_url_plus_name_without_signature(self):
        storage = MediaS3Storage(bucket_name='sso-media')
        self.assertEqual('https://sso.example.org/media/image/0123/my%20face.png', storage.url('image/0123/my face.png'))

    def test_walk_files_lists_the_prefix_once(self):
        modified_time = now()
        bucket = mock.Mock()
        bucket.objects.filter.return_value = [mock.Mock(key='image/a/face.png', last_modified=modified_time),
                                              mock.Mock(key='image/b/face.png', last_modified=modified_time)]
        with mock.patch.object(MediaS3Storage, 'bucket', new_callable=mock.PropertyMock, return_value=bucket):
            files = list(walk_files(MediaS3Storage(bucket_name='sso-media'), 'image'))

        bucket.objects.filter.assert_called_once_with(Prefix='image/')
        self.assertEqual([('image/a/face.png', modified_time), ('image/b/face.png', modified_time)], files)


class WalkFilesTests(SimpleTestCase):
    def test_yields_the_files_of_all_subdirectories(self):
        storage = InMemoryStorage()
        for name in ['image/a/face.png', 'image/b/c/face.png', 'other/face.png']:
            storage.save(name, ContentFile(b'x'))

        files = dict(walk_files(storage, 'image'))

        self.assertEqual({'image/a/face.png', 'image/b/c/face.png'}, files.keys())
        self.assertEqual(storage.get_modified_time('image/a/face.png'), files['image/a/face.png'])

    def test_missing_directory_yields_nothing(self):
        self.assertEqual([], list(walk_files(InMemoryStorage(), 'image')))


class CleanPicturesTests(TestCase):
    def setUp(self):
        self.referenced = default_storage.save('image/0123/face.png', ContentFile(b'x'))
        self.orphan = default_storage.save('image/4567/old.png', ContentFile(b'x'))
        get_user_model().objects.create_user(username='with-picture', picture=self.referenced)

    def tearDown(self):
        for name in [self.referenced, self.orphan]:
            default_storage.delete(name)

    def test_deletes_unreferenced_pictures_older_than_5_minutes(self):
        with mock.patch('sso.accounts.management.commands.cleanup_users.now', return_value=now() + timedelta(minutes=6)):
            clean_pictures()

        self.assertTrue(default_storage.exists(self.referenced))
        self.assertFalse(default_storage.exists(self.orphan))

    def test_keeps_recent_uploads(self):
        clean_pictures()

        self.assertTrue(default_storage.exists(self.orphan))


class CleanPicturesOnTheFilesystemTests(TestCase):
    def test_deletes_unreferenced_pictures_and_their_empty_directories(self):
        with tempfile.TemporaryDirectory() as media_root, override_settings(STORAGES={
                **settings.STORAGES,
                'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage', 'OPTIONS': {'location': media_root}}}):
            referenced = default_storage.save('image/0123/face.png', ContentFile(b'x'))
            orphan = default_storage.save('image/4567/old.png', ContentFile(b'x'))
            get_user_model().objects.create_user(username='with-picture', picture=referenced)

            with mock.patch('sso.accounts.management.commands.cleanup_users.now', return_value=now() + timedelta(minutes=6)):
                clean_pictures()

            self.assertTrue(default_storage.exists(referenced))
            self.assertFalse(default_storage.exists(orphan))
            self.assertFalse(Path(media_root, 'image', '4567').exists())
