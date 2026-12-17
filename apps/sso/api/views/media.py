import logging
from io import BytesIO

from PIL import Image
from django.conf import settings
from sorl.thumbnail import get_thumbnail

from django.core.files.base import ContentFile
from django.db import transaction
from django.urls import reverse
from django.utils.crypto import get_random_string
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from sso.accounts.models import User
from sso.api.decorators import catch_errors
from sso.api.decorators import condition
from sso.api.views.generic import JsonDetailView
from sso.api.views.users_v2 import read_permission
from sso.utils.url import absolute_url, get_base_url

logger = logging.getLogger(__name__)


# the picture formats the API accepts, with the file extension they are stored with
# MPO is what Pillow calls a JPEG file with more than one picture in it, as some smartphone cameras write them
PICTURE_FILE_EXTENSIONS = {'JPEG': '.jpg', 'MPO': '.jpg', 'PNG': '.png', 'GIF': '.gif', 'WEBP': '.webp'}
# A small file can declare a huge picture, which needs width * height * 3 bytes of memory when the thumbnails
# are made. 25 million pixels are enough for the photo of a 24 megapixel camera and need about 75 MB.
MAX_PICTURE_PIXELS = 25_000_000


def get_picture_file_extension(content):
    """
    The file extension for an uploaded picture, taken from the format Pillow finds in the content.

    The Content-Type header of the request is not used for it: with "image/svg+xml" any content was
    stored as .svg, and an SVG file can contain scripts that run when the file is opened in a browser.
    """
    try:
        with Image.open(BytesIO(content)) as image:
            image_format = image.format
            width, height = image.size
            image.verify()
    except Exception as e:
        # Pillow raises different exception types for content that is no image or a broken one
        raise ValueError("the content is not a valid image: %s" % e)

    if image_format not in PICTURE_FILE_EXTENSIONS:
        raise ValueError("unsupported image format %s. Supported formats are %s."
                         % (image_format, ', '.join(PICTURE_FILE_EXTENSIONS)))
    if width * height > MAX_PICTURE_PIXELS:
        raise ValueError("the image has %d x %d pixels, the maximum is %d pixels in total."
                         % (width, height, MAX_PICTURE_PIXELS))
    return PICTURE_FILE_EXTENSIONS[image_format]


def get_last_modified_and_etag(request, uuid):
    obj = User.objects.get(uuid=uuid)
    last_modified = obj.last_modified
    etag = '"%s/%s"' % (uuid, obj.last_modified)
    return last_modified, etag


def get_last_modified_and_etag_for_me(request, *args, **kwargs):
    if request.user.is_authenticated:
        return get_last_modified_and_etag(request, request.user.uuid)
    else:
        return None, None


def modify_permission(request, obj):
    """
    user is the authenticated user
    permission to change user the obj
    """
    if 'picture' in request.scopes:
        user = request.user
        if not user.is_authenticated:
            return False, 'User not authenticated'
        else:
            if user.uuid == obj.uuid:
                return True, None
            else:
                if not user.has_perm('accounts.change_user'):
                    return False, "User has no permission '%s" % 'accounts.change_user'
                elif not user.has_user_access(obj.uuid):
                    return False, "User has no access to object"
                else:
                    return True, None
    return False, "picture not in scope '%s'" % request.scopes

def delete_permission(request, obj):
    if settings.SSO_USER_PICTURE_REQUIRED:
        return False, "picture required"
    else:
        return modify_permission(request, obj)


class UserPictureDetailView(JsonDetailView):
    model = User
    http_method_names = ['get', 'post', 'delete', 'options']  # , 'delete'
    permissions_tests = {
        'read': read_permission,
        'create': modify_permission,
        'delete': delete_permission,
    }
    operations = {
        'create': {'@type': 'CreateResourceOperation', 'method': 'POST'},
        'delete': {'@type': 'DeleteResourceOperation', 'method': 'DELETE'},
    }

    @method_decorator(csrf_exempt)
    @method_decorator(catch_errors)
    @method_decorator(condition(last_modified_and_etag_func=get_last_modified_and_etag))
    def dispatch(self, request, *args, **kwargs):
        return super().dispatch(request, *args, **kwargs)

    def get_object_data(self, request, obj):
        base = get_base_url(request)
        data = {
            '@id': "%s%s" % (base, reverse('api:v2_picture', kwargs={'uuid': obj.uuid.hex})),
            'id': '%s' % obj.uuid.hex,
            'last_modified': obj.last_modified,
            'max_size': User.MAX_PICTURE_SIZE
        }
        if obj.picture:
            data['url'] = absolute_url(request, obj.picture.url)
            data['30x30'] = absolute_url(request, get_thumbnail(obj.picture, "30x30", crop="center").url)
            data['60x60'] = absolute_url(request, get_thumbnail(obj.picture, "60x60", crop="center").url)
            data['120x120'] = absolute_url(request, get_thumbnail(obj.picture, "120x120", crop="center").url)
            data['240x240'] = absolute_url(request, get_thumbnail(obj.picture, "240x240", crop="center").url)
            data['480x480'] = absolute_url(request, get_thumbnail(obj.picture, "480x480", crop="center").url)
        return data

    def delete_object(self, request, obj):
        obj.picture.delete(save=False)
        obj.save(update_fields=['last_modified', 'picture'])

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        self.check_permission('create', self.object)

        content_length = int(request.META['CONTENT_LENGTH'])
        if content_length <= 0:
            raise ValueError('content_lenght <= 0')
        if content_length > User.MAX_PICTURE_SIZE:
            raise ValueError('content_lenght exceeds maximum of %d.' % User.MAX_PICTURE_SIZE)

        content_type = request.META['CONTENT_TYPE']
        if not content_type.startswith("image"):
            raise ValueError(
                "unsupported content type %s. content type must be of type image/*" % request.META['CONTENT_TYPE'])

        file_ext = get_picture_file_extension(request.body)

        image_file_name = "%s%s" % (
            get_random_string(7, allowed_chars='abcdefghijklmnopqrstuvwxyz0123456789'), file_ext)

        # update the database at the end
        self.object.picture.delete(save=False)
        self.object.picture.save(image_file_name, ContentFile(request.body), save=False)
        self.object.save(update_fields=['last_modified', 'picture'])

        context = self.get_context_data(object=self.object)
        response = self.render_to_response(context, status=201)
        response['Access-Control-Allow-Origin'] = request.META.get('HTTP_ORIGIN')
        response['Location'] = self.object.picture.url
        return response


class MyUserPictureDetailView(UserPictureDetailView):
    operations = {
        'create': {'@type': 'CreateResourceOperation', 'method': 'POST'},
        'delete': {'@type': 'DeleteResourceOperation', 'method': 'DELETE'},
    }

    @method_decorator(csrf_exempt)
    @method_decorator(catch_errors)
    @method_decorator(condition(last_modified_and_etag_func=get_last_modified_and_etag_for_me))
    def dispatch(self, request, *args, **kwargs):
        return super(UserPictureDetailView, self).dispatch(request, *args, **kwargs)

    def get_object(self, queryset=None):
        return self.request.user
