################################################################################
# email_header.py                                                             #
################################################################################

"""
The image at the top of every email.

It's kept in the database, so it's in backups, and it travels inside each email as an
attachment that the HTML refers to. Mail programs show those without asking, unlike images
on a website, and the emails keep their header even if this server moves.
"""

import base64
import binascii
import struct
from typing import Optional, Tuple

MAX_BYTES = 1024 * 1024
CONTENT_ID = 'header@ephemeralrest'
# From this share of the email's width an image is a banner: against the top and both sides.
BANNER_FROM = 0.75
EXTENSIONS = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/gif': 'gif'}


class BadImage(ValueError):
    """Its message is for the person who chose the image."""


def _jpeg_size(data: bytes) -> Optional[Tuple[int, int]]:
    i = 2
    while i + 9 <= len(data):
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:  # padding
            i += 1
            continue
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack('>HH', data[i + 5:i + 9])
            return width, height
        i += 2 + struct.unpack('>H', data[i + 2:i + 4])[0]
    return None


def inspect(data: bytes) -> Tuple[str, int, int]:
    """(content type, width, height), going by what's in the file and not what it's called."""
    kind, size = '', None
    if data[:8] == b'\x89PNG\r\n\x1a\n' and data[12:16] == b'IHDR' and len(data) >= 24:
        kind, size = 'image/png', struct.unpack('>II', data[16:24])
    elif data[:6] in (b'GIF87a', b'GIF89a') and len(data) >= 10:
        kind, size = 'image/gif', struct.unpack('<HH', data[6:10])
    elif data[:3] == b'\xff\xd8\xff':
        kind, size = 'image/jpeg', _jpeg_size(data)
    if not kind:
        raise BadImage('Choose a PNG, JPEG or GIF image. Many mail programs can\'t show other kinds, such as SVG or WebP.')
    if not size or not size[0] or not size[1]:
        raise BadImage('That image looks damaged. Try saving it again, or choose another.')
    return kind, size[0], size[1]


def decode(encoded) -> bytes:
    """The bytes of a base64 image, with or without the data: part in front."""
    if not isinstance(encoded, str):
        raise BadImage('The image must be sent as base64 text.')
    if encoded.startswith('data:'):
        encoded = encoded.partition(',')[2]
    if len(encoded) > MAX_BYTES * 4 // 3 + 8:
        raise BadImage('That image is over 1 MB. It goes in every email, so choose a smaller one.')
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise BadImage('That image looks damaged. Try saving it again, or choose another.') from None
    if len(data) > MAX_BYTES:
        raise BadImage('That image is over 1 MB. It goes in every email, so choose a smaller one.')
    return data


def display_width(value, natural: int) -> int:
    """How wide to show it, in pixels: as asked, or its own width, up to 1200."""
    if value in (None, '', 0):
        return min(natural, 600)
    if isinstance(value, bool) or not isinstance(value, int) or not 20 <= value <= 1200:
        raise BadImage('The header\'s width must be a whole number from 20 to 1200.')
    return value
