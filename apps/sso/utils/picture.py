from io import BytesIO

from PIL import Image

# the picture formats users can upload, with the file extension they are stored with
# MPO is what Pillow calls a JPEG file with more than one picture in it, as some smartphone cameras write them
PICTURE_FILE_EXTENSIONS = {'JPEG': '.jpg', 'MPO': '.jpg', 'PNG': '.png', 'GIF': '.gif', 'WEBP': '.webp'}
# A small file can declare a huge picture, which needs width * height * 3 bytes of memory when it is decoded.
# 25 million pixels are enough for the photo of a 24 megapixel camera and need about 75 MB.
MAX_PICTURE_PIXELS = 25_000_000


def get_picture_file_extension(content):
    """
    The file extension for an uploaded picture, taken from the format Pillow finds in the content.
    Raises a ValueError if the content is not a complete picture in one of the supported formats.

    The content type the client declares is not used for it: with "image/svg+xml" any content was
    stored as .svg, and an SVG file can contain scripts that run when the file is opened in a browser.
    """
    try:
        image = Image.open(BytesIO(content))
    except Exception as e:
        # Pillow raises different exception types for content that is no image or a broken one
        raise ValueError("the content is not a valid image: %s" % e)

    with image:
        # Image.open reads only the header, so format and size are checked before the picture is decoded
        if image.format not in PICTURE_FILE_EXTENSIONS:
            raise ValueError("unsupported image format %s. Supported formats are %s."
                             % (image.format, ', '.join(PICTURE_FILE_EXTENSIONS)))
        width, height = image.size
        if width * height > MAX_PICTURE_PIXELS:
            raise ValueError("the image has %d x %d pixels, the maximum is %d pixels in total."
                             % (width, height, MAX_PICTURE_PIXELS))
        try:
            # Decode the whole picture, as it is done for the thumbnails. Image.verify() is not enough,
            # it accepts a JPEG file that was cut off during the upload.
            image.load()
        except Exception as e:
            raise ValueError("the image is incomplete or damaged: %s" % e)
        return PICTURE_FILE_EXTENSIONS[image.format]
