"""Move legacy image references to storage without having to republish the website."""

import re
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import unquote

from django.conf import settings
from django.core.files import File
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.db import transaction
from PIL import Image

from generator.models import Asset, XMLPage
from generator.utils.images import is_convertible, page_images, stored_image_name, to_webp
from generator.utils.page_assets import attach_image

PREFIX = re.compile(r'^[0-9a-f]{64}_')
ATTRIBUTE = re.compile(r"""=\s*(?P<quote>["'])(?P<url>.*?)(?P=quote)""", re.DOTALL)


class LegacyReferences(HTMLParser):
    """Locate quoted attribute values without serializing XML, scripts or the rest of the HTML."""

    def __init__(self, text):
        super().__init__()
        self.offsets = [0] + [m.end() for m in re.finditer('\n', text)]
        self.references = []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        line, column = self.getpos()
        offset = self.offsets[line - 1] + column
        for match in ATTRIBUTE.finditer(self.get_starttag_text()):
            url = match['url']
            if not url.startswith('./assets/'):
                continue
            path = re.split(r'\?|(?<!&)#', url, maxsplit=1)[0]
            name = unquote(unescape(path.removeprefix('./assets/')))
            start = offset + match.start('url')
            self.references.append((start, start + len(path), name))


def replace_document(path, text):
    with NamedTemporaryFile(dir=path.parent, delete=False, mode='w', encoding='utf-8') as tmp:
        tmp.write(text)
    temporary = Path(tmp.name)
    try:
        temporary.chmod(path.stat().st_mode)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def asset_directories(documents):
    directories = [path.parent / 'assets' for path in documents]
    # Older Hindi conversions sometimes left the only copy in the English node.
    for directory in list(directories):
        root, *parts = directory.relative_to(settings.PERSONAL_ROOT).parts
        if parts and parts[0] == 'Hindi':
            directories.append(Path(settings.PERSONAL_ROOT, root, *parts[1:]))
    return list(dict.fromkeys(directories))


class Command(BaseCommand):
    help = 'Import page images and rewrite draft XML, published XML and existing HTML. Keep originals for rollback.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Validate and count without writing files or rows.')

    def handle(self, *args, **options):
        self.dry_run = options['dry_run']
        self.sources = self.rewritten = self.skipped = 0
        pages = XMLPage.objects.select_related('file__folder', 'draft_file__folder', 'page__file__folder')
        for page in pages.order_by('pk').iterator():
            self.migrate_page(page)
        prefix = 'Dry run' if self.dry_run else 'Complete'
        self.stdout.write(f'{prefix}: {self.sources} image sources, {self.rewritten} documents, {self.skipped} skipped')

    def migrate_page(self, page):
        sources = [Path(f.path) for f in (page.file, page.draft_file) if f]
        documents = sources.copy()
        if page.page and page.page.file:
            documents.append(Path(page.page.path))
        # Check the whole page before importing files or rewriting any of its documents.
        contents = {}
        for path in documents:
            if not path.is_file() or path.is_symlink():
                continue
            try:
                contents[path] = path.read_bytes().decode('utf-8')
            except UnicodeDecodeError:
                self.stderr.write(f'Page {page.pk}: skipping non-UTF-8 file {path}')
                self.skipped += 1
                return
        directories = asset_directories(documents)
        urls = {}

        def resolve(name, primary):
            if not name or '/' in name or '\\' in name or '\x00' in name or name in {'.', '..'}:
                return None
            for directory in [primary, *directories]:
                source = directory / name
                if directory.is_symlink() or source.is_symlink() or not source.is_file():
                    continue
                if source not in urls:
                    urls[source] = self.import_image(page, source)
                return urls[source]
            self.stderr.write(f'Page {page.pk}: missing image {name}')
            self.skipped += 1
            return None

        for path in sources:
            directory = path.parent / 'assets'
            if path.is_symlink() or directory.is_symlink():
                continue
            for name in sorted(page_images(path, directory, page.pk)):
                source = directory / name
                if name.endswith('.webp') and source.with_suffix('').is_file():
                    continue
                if source.is_file():
                    resolve(name, directory)

        for path, text in contents.items():
            changes = []
            for start, end, name in LegacyReferences(text).references:
                url = resolve(name, path.parent / 'assets')
                if url:
                    changes.append((start, end, url))
            if changes:
                self.rewritten += 1
                if not self.dry_run:
                    for start, end, url in reversed(changes):
                        text = text[:start] + url + text[end:]
                    replace_document(path, text)

    def import_image(self, page, source):
        try:
            with Image.open(source) as image:
                label = stored_image_name(PREFIX.sub('', source.name), image.format)
                image.verify()
                if not label:
                    raise ValueError('unsupported image type')
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
            self.stderr.write(f'Skipping {source}: {error}')
            self.skipped += 1
            return None

        self.sources += 1
        if self.dry_run:
            return source.name
        payload = None
        if is_convertible(label):
            try:
                payload = to_webp(source)
            except Exception:
                payload = None
        with transaction.atomic(), source.open('rb') as handle:
            content = ContentFile(payload) if payload is not None else File(handle)
            stored_name = str(Path(label).with_suffix('.webp')) if payload is not None else label
            asset = Asset.store(content, stored_name)
            attach_image(page, asset, label, uploaded=True)
            return asset.file.url
