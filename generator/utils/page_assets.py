"""Keep the image picker and the references in both versions of a page in sync."""

from pathlib import Path
from urllib.parse import unquote, urlsplit

from django.conf import settings
from django.db import transaction
from lxml import etree as ET

from generator.models import Asset, XMLPage
from generator.utils.parse_xml import parse_xml_file


def referenced_files(*documents):
    """Return storage names, or None if we cannot safely rule out existing references."""
    names = set()
    media = urlsplit(settings.MEDIA_URL)
    hosts = {
        media.hostname,
        urlsplit(settings.IITR_BASE_WEBSITE).hostname,
        urlsplit(settings.CMSREDESIGN_BASE_URL).hostname,
    }
    hosts.update(host.lower() for host in settings.ALLOWED_HOSTS if host != '*')
    hosts.discard(None)
    prefix = media.path + 'assets/'
    for document in documents:
        if not document:
            continue
        try:
            tree = parse_xml_file(document.path)
        except (OSError, ET.XMLSyntaxError):
            return None
        for element in tree.iter():
            for value in element.attrib.values():
                if prefix not in value:
                    continue
                try:
                    url = urlsplit(value)
                except ValueError:
                    continue
                if url.scheme not in ('', 'http', 'https') or (url.netloc and url.hostname not in hosts):
                    continue
                if url.path.startswith(prefix):
                    names.add(unquote(url.path.removeprefix(media.path)))
    return names


def image_in_use(link):
    page = link.page
    names = referenced_files(page.file, page.draft_file)
    if names is None or link.asset.file.name in names:
        return True
    if page.page and page.page.file:
        html = Path(page.page.path)
        return html.is_file() and link.asset.file.url.encode() in html.read_bytes()
    return False


def attach_image(page, asset, name, *, uploaded=False):
    """Keep both images when an imported filename collides with a different upload."""
    candidate = name
    index = 1
    while True:
        link, created = page.images.get_or_create(name=candidate, defaults={'asset': asset, 'uploaded': uploaded})
        if created or link.asset_id == asset.pk:
            return link
        index += 1
        candidate = f'{Path(name).stem} ({index}){Path(name).suffix}'


@transaction.atomic
def sync_page_images(page, *, incoming=None):
    """Link pasted URLs and translated images, retaining uploads and live published references."""
    XMLPage.objects.select_for_update().get(pk=page.pk)
    names = referenced_files(incoming) if incoming else referenced_files(page.file, page.draft_file)
    if names is None:
        return
    # During translation, keep the current Hindi draft alive until the worker replaces it.
    if not incoming:
        page.images.filter(uploaded=False).exclude(asset__file__in=names).delete()
    if not names:
        return
    linked = set(page.images.values_list('asset__file', flat=True))
    for asset in Asset.objects.select_for_update().filter(file__in=names - linked).order_by('pk'):
        label = asset.images.values_list('name', flat=True).first()
        attach_image(page, asset, label or Path(asset.file.name).name)
