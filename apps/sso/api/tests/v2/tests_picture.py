from io import BytesIO

from PIL import Image
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from sso.oauth2.models import Client
from sso.test.client import SSOClient

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(1)</script></svg>'


def image_content(image_format, size=(10, 10), **save_options):
    content = BytesIO()
    Image.new('RGB', size, color='red').save(content, format=image_format, **save_options)
    return content.getvalue()


class PictureUploadTest(TestCase):
    """
    the stored file gets its extension from the image format of the content, not from the Content-Type header
    """
    fixtures = ['roles.json', 'test_l10n_data.json', 'app_roles.json', 'test_organisation_data.json', 'test_app_roles.json', 'test_user_data.json',
                'test_oauth2_data.json', 'browser_client_data.json']

    def setUp(self):
        # requests with the session cookie get the scopes of the browser client
        browser_client = Client.objects.get(uuid=settings.SSO_BROWSER_CLIENT_ID)
        browser_client.scopes += ' picture'
        browser_client.save()

        self.client = SSOClient()
        self.assertTrue(self.client.login(username='GunnarScherf', password='gsf'))
        self.url = reverse('api:v2_picture_me')

    def picture_name(self):
        return get_user_model().objects.get(username='GunnarScherf').picture.name

    def test_upload_supported_formats(self):
        for image_format, file_ext in [('PNG', '.png'), ('JPEG', '.jpg'), ('GIF', '.gif'), ('WEBP', '.webp')]:
            response = self.client.post(self.url, image_content(image_format), content_type='image/%s' % image_format.lower())
            self.assertEqual(response.status_code, 201, image_format)
            self.assertTrue(self.picture_name().endswith(file_ext), self.picture_name())

    def test_upload_jpeg_with_two_pictures(self):
        # some smartphone cameras write JPEG files with a second picture in it, which Pillow calls MPO
        second_picture = Image.new('RGB', (10, 10), color='blue')
        content = image_content('MPO', save_all=True, append_images=[second_picture])
        with Image.open(BytesIO(content)) as image:
            self.assertEqual(image.format, 'MPO')

        response = self.client.post(self.url, content, content_type='image/jpeg')
        self.assertEqual(response.status_code, 201)
        self.assertTrue(self.picture_name().endswith('.jpg'), self.picture_name())

    def test_extension_is_independent_of_content_type(self):
        response = self.client.post(self.url, image_content('PNG'), content_type='image/svg+xml')
        self.assertEqual(response.status_code, 201)
        self.assertTrue(self.picture_name().endswith('.png'), self.picture_name())

    def test_refused_content(self):
        png = image_content('PNG')
        self.client.post(self.url, png, content_type='image/png')
        picture_name = self.picture_name()

        refused = [
            ('image/svg+xml', SVG),  # no image for Pillow
            ('image/png', SVG),
            ('image/png', b'no image'),
            ('image/png', png[:40]),  # truncated
            ('image/bmp', image_content('BMP')),  # an image, but not in the list of formats
            ('image/png', image_content('PNG', size=(6000, 5000))),  # a small file with too many pixels
            ('text/html', png),
        ]
        for content_type, content in refused:
            response = self.client.post(self.url, content, content_type=content_type)
            self.assertEqual(response.status_code, 400, (content_type, content[:20]))
            # the existing picture is kept
            self.assertEqual(self.picture_name(), picture_name)
