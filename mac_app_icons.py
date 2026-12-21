"""
mac_app_icons.py
Apps Version Control: optional app icons. Whatever is uploaded (PNG, JPEG,
GIF, WebP, BMP, TIFF, ICO or a macOS .icns) is normalized so every icon
looks the same size: decoded with Pillow, fully transparent borders trimmed,
scaled to fit ICON_SIZE x ICON_SIZE keeping its proportions, centred on a
transparent square and saved as PNG. The original file is never kept, and
re-encoding drops any metadata it carried.

Icons are stored as <ICONS_DIR>/<app id>.png (MAC_APP_ICONS_DIR overrides
the folder).
"""
import io
import os

from PIL import Image, ImageOps, UnidentifiedImageError

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ICONS_DIR = os.environ.get("MAC_APP_ICONS_DIR", os.path.join(BASE_DIR, "data", "mac_app_icons"))
ICON_SIZE = 256
MAX_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 50_000_000  # refuse huge images before decoding them
FORMATS = {"PNG", "JPEG", "GIF", "WEBP", "BMP", "TIFF", "ICO", "ICNS"}
ACCEPT = ".png,.jpg,.jpeg,.gif,.webp,.bmp,.tif,.tiff,.ico,.icns"


class IconError(ValueError):
    """The upload is not an image this tool can use; the message is shown to the user."""


def normalize(data):
    """Turn uploaded bytes into the normalized PNG bytes, or raise IconError."""
    if not data:
        raise IconError("Choose an image file.")
    if len(data) > MAX_BYTES:
        raise IconError("That image is over 5 MB.")
    try:
        im = Image.open(io.BytesIO(data))
        if im.format not in FORMATS:
            raise IconError("Use a PNG, JPEG, GIF, WebP, BMP, TIFF, ICO or ICNS image (SVG is not supported).")
        if im.width * im.height > MAX_PIXELS:
            raise IconError("That image is too large.")
        if im.format == "ICO":  # pick the biggest picture in the icon file
            im.size = max(im.ico.sizes(), key=lambda s: s[0] * s[1])
        im.seek(0)  # first frame of an animated GIF/WebP
        im = ImageOps.exif_transpose(im).convert("RGBA")
    except IconError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise IconError("That file is not an image that can be read. Use a PNG, JPEG, GIF, WebP, BMP, TIFF, ICO or ICNS file.")
    box = im.getchannel("A").getbbox()
    if not box:
        raise IconError("That image is completely transparent.")
    im = im.crop(box)
    scale = ICON_SIZE / max(im.width, im.height)
    im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.LANCZOS)
    canvas = Image.new("RGBA", (ICON_SIZE, ICON_SIZE), (0, 0, 0, 0))
    canvas.paste(im, ((ICON_SIZE - im.width) // 2, (ICON_SIZE - im.height) // 2), im)
    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()


def path(app_id):
    return os.path.join(ICONS_DIR, f"{int(app_id)}.png")


def save(app_id, png):
    os.makedirs(ICONS_DIR, exist_ok=True)
    tmp = path(app_id) + ".tmp"
    with open(tmp, "wb") as f:
        f.write(png)
    os.replace(tmp, path(app_id))


def remove(app_id):
    try:
        os.remove(path(app_id))
    except FileNotFoundError:
        pass
