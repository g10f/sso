from django.conf import settings
from django.utils.encoding import filepath_to_uri
from storages.backends.s3 import S3Storage


class MediaS3Storage(S3Storage):
    """
    Media files in an S3 bucket. The URLs stay MEDIA_URL + name, like with FileSystemStorage: a read-only proxy in
    front of the private bucket serves MEDIA_URL. Presigned URLs would expire, but clients store the picture URLs
    from the API and the OIDC picture claim.
    """

    def url(self, name, parameters=None, expire=None, http_method=None):
        return f"{settings.MEDIA_URL}{filepath_to_uri(name)}"

    def walk_files(self, path):
        for obj in self.bucket.objects.filter(Prefix=f"{path.rstrip('/')}/"):
            yield obj.key, obj.last_modified


def walk_files(storage, path):
    """
    Yield (name, modified time) of every file below path. In S3 one listing of the prefix replaces one request per
    directory.
    """
    if isinstance(storage, MediaS3Storage):
        yield from storage.walk_files(path)
        return
    try:
        directories, files = storage.listdir(path)
    except FileNotFoundError:
        return
    for file_name in files:
        name = f"{path}/{file_name}"
        yield name, storage.get_modified_time(name)
    for directory in directories:
        yield from walk_files(storage, f"{path}/{directory}")
