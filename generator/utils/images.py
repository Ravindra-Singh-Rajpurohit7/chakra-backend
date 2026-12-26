"""WebP conversion for uploaded and existing images."""

import io
import os
import shutil
from hashlib import sha256
from pathlib import Path
from urllib.parse import unquote, urlsplit

from lxml import etree as ET
from PIL import Image, ImageOps

from generator.utils.parse_xml import parse_xml_file

MAX_WIDTH = 1920
WEBP_QUALITY = 82
CONVERTIBLE_SUFFIXES = {'.png', '.jpg', '.jpeg'}
ALPHA_MODES = {'RGBA', 'LA', 'PA'}
ASSET_REF_PREFIX = './assets/'  # how page XML points at its uploaded images

# Suffixes an upload may be stored under, by detected format. The first is the default.
FORMAT_SUFFIXES = {
    'JPEG': ('.jpg', '.jpeg'),
    'MPO': ('.jpg', '.jpeg'),
    'PNG': ('.png',),
    'GIF': ('.gif',),
    'WEBP': ('.webp',),
    'BMP': ('.bmp',),
    'ICO': ('.ico',),
    'AVIF': ('.avif',),
    'TIFF': ('.tif', '.tiff'),
}


def is_convertible(filename):
    return os.path.splitext(filename)[1].lower() in CONVERTIBLE_SUFFIXES


def stored_image_name(filename, image_format):
    """Return filename with a suffix that matches image_format, or None if the format is not accepted."""
    suffixes = FORMAT_SUFFIXES.get(image_format)
    if suffixes is None:
        return None
    stem, suffix = os.path.splitext(filename)
    if suffix.lower() in suffixes:
        return filename
    return stem + suffixes[0]


def to_webp(source, max_width=MAX_WIDTH, quality=WEBP_QUALITY):
    """Return WebP bytes, or None for animated images."""
    if hasattr(source, 'seek'):
        source.seek(0)

    with Image.open(source) as img:
        if getattr(img, 'n_frames', 1) > 1:
            return None

        # Apply EXIF rotation.
        img = ImageOps.exif_transpose(img)

        # WebP accepts only RGB and RGBA.
        target = 'RGBA' if img.mode in ALPHA_MODES or 'transparency' in img.info else 'RGB'
        if img.mode != target:
            img = img.convert(target)

        # thumbnail preserves aspect ratio and never upscales.
        img.thumbnail((max_width, img.height), Image.LANCZOS)

        buffer = io.BytesIO()
        img.save(buffer, format='WEBP', quality=quality, method=6)
        return buffer.getvalue()


def page_images(xml_path, assets_dir, pk):
    """Names in assets_dir saved under this pk or referenced by the page XML.

    A page whose row was recreated keeps images named after its previous pk.
    """
    if not os.path.isdir(assets_dir):
        return set()
    stored = set(os.listdir(assets_dir))
    prefix = sha256(str(pk).encode('utf-8')).hexdigest()
    return {name for name in stored if name.startswith(prefix)} | (_referenced_assets(xml_path) & stored)


def _referenced_assets(xml_path):
    try:
        tree = parse_xml_file(xml_path)
    except (OSError, ET.XMLSyntaxError):
        return set()
    names = set()
    for element in tree.iter():
        for value in element.attrib.values():
            if value.startswith(ASSET_REF_PREFIX):
                name = unquote(urlsplit(value).path.removeprefix(ASSET_REF_PREFIX))
                if name not in {'', '.', '..'} and not any(c in name for c in ('/', '\\', '\x00')):
                    names.add(name)
    return names


def copy_legacy_images(xml_path, destination):
    """Only references left on ./assets/ after migration need a local copy."""
    directory = Path(xml_path).parent / 'assets'
    target = Path(destination)
    if not directory.is_dir() or directory.is_symlink() or target.is_symlink():
        return
    for name in _referenced_assets(xml_path):
        source, output = directory / name, target / name
        if source.is_symlink() or not source.is_file() or output.is_symlink():
            continue
        if output.is_file():
            src, dst = source.stat(), output.stat()
            if src.st_size == dst.st_size and dst.st_mtime_ns >= src.st_mtime_ns:
                continue
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, output)
