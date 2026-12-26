import os
import shutil
from hashlib import sha256
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.management import call_command
from django.db import transaction
from django.test import override_settings
from PIL import Image
from rest_framework.test import APITestCase

from chakra_auth.constants import NODE_MAINTAINER, PAGE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import Asset, Menu, Page, XMLPage
from generator.tasks import write_xml_hindi
from generator.test_images import make_image
from generator.utils.images import page_images, to_webp
from generator.utils.page_assets import sync_page_images
from generator.utils.parse_xml import parse_xml_file

LOCMEM = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
OLD_PREFIX = sha256(b'6776').hexdigest()  # images saved while the page had another pk


def grant(target, role, model):
    user = ChakraUser.objects.create(username='editor', email='editor@iitr.ac.in')
    Permission.objects.create(
        user=user, content_type=ContentType.objects.get_for_model(model), object_id=target.pk, role=role
    )
    return user


class PageImagesTestMixin:
    """A published page whose XML references an image saved under an older pk."""

    def setUp(self):
        cache.clear()
        self.xml_folder = Folder.objects.create(folder_name='ECE', parent=Folder.objects.create(folder_name='XML'))
        self.html_folder = Folder.objects.create(folder_name='ECE', parent=Folder.objects.create(folder_name='HTML'))
        self.xml_assets = os.path.join(self.xml_folder.path, 'assets')
        self.html_assets = os.path.join(self.html_folder.path, 'assets')
        self.preview_dir = os.path.join(settings.PERSONAL_ROOT, 'preview')
        for path in (self.xml_assets, self.html_assets, self.preview_dir):
            os.makedirs(path, exist_ok=True)

        self.page = XMLPage.objects.create(
            title='Home',
            file=create_file(parent_folder=self.xml_folder, file_name='Home.xml'),
            page=Page.objects.create(file=create_file(parent_folder=self.html_folder, file_name='Home.html')),
        )
        self.own = sha256(str(self.page.pk).encode()).hexdigest() + '_new.webp'
        self.old = OLD_PREFIX + '_head image.jpg'
        for name, fmt in [(self.own, 'WEBP'), (self.old, 'JPEG'), ('unrelated.png', 'PNG')]:
            self.write(os.path.join(self.xml_assets, name), make_image(size=(8, 6), fmt=fmt))
        body = f'<Image src="./assets/{self.old}"/><Image src="./assets/../../secret.txt"/>'
        self.write(self.page.file.path, f'<HTML><Body>{body}</Body></HTML>'.encode())

    def migrate(self, *args):
        out = StringIO()
        call_command('migrate_central_images', *args, stdout=out, stderr=out)
        return out.getvalue()

    def tearDown(self):
        cache.clear()
        if '/tmp/' in settings.PERSONAL_ROOT or settings.PERSONAL_ROOT.startswith('/var/folders'):
            for item in os.listdir(settings.PERSONAL_ROOT):
                path = os.path.join(settings.PERSONAL_ROOT, item)
                shutil.rmtree(path, ignore_errors=True) if os.path.isdir(path) else os.remove(path)

    @staticmethod
    def write(path, data):
        with open(path, 'wb') as handle:
            handle.write(data)


class PageImagesHelperTests(PageImagesTestMixin, APITestCase):
    def test_lists_own_and_referenced_images_only(self):
        self.assertEqual(page_images(self.page.file.path, self.xml_assets, self.page.pk), {self.own, self.old})

    def test_unreadable_xml_falls_back_to_own_images(self):
        self.write(self.page.file.path, b'<HTML>')
        self.assertEqual(page_images(self.page.file.path, self.xml_assets, self.page.pk), {self.own})

    def test_missing_assets_folder_lists_nothing(self):
        shutil.rmtree(self.xml_assets)
        self.assertEqual(page_images(self.page.file.path, self.xml_assets, self.page.pk), set())


@override_settings(CACHES=LOCMEM)
class MigratePageImagesTests(PageImagesTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(user=grant(self.page, PAGE_MAINTAINER, XMLPage))

    def listed(self):
        response = self.client.get('/generator/image/', {'xml_page_pk': self.page.pk})
        return {image['label']: image['value'] for image in response.data['images']}

    def test_dry_run_changes_neither_markup_nor_storage(self):
        xml = Path(self.page.file.path)
        before = xml.read_bytes()
        self.assertIn('Dry run: 2 image sources, 1 documents', self.migrate('--dry-run'))
        self.assertEqual(before, xml.read_bytes())
        self.assertFalse(Asset.objects.exists())
        self.assertFalse(Path(settings.MEDIA_ROOT, 'assets').exists())

    def test_migrates_draft_published_xml_and_html_once(self):
        self.page.draft_file = create_file(parent_folder=self.xml_folder, file_name='Home.xml.draft')
        self.page.save()
        draft = Path(self.page.draft_file.path)
        draft.write_text('<HTML><Body><Image src="./assets/unrelated.png"/></Body></HTML>')
        html = Path(self.page.page.path)
        encoded = self.old.replace(' ', '%20')
        markup = (
            f'<!doctype html>\n<img src="./assets/{encoded}?v=1#x">'
            f"<img src='./assets/{self.old}'><p>./assets/{self.old}</p>"
            f'<script>let src="./assets/{self.old}"</script><img src="https://example.org/logo.png">'
        )
        html.write_text(markup)
        self.migrate()
        images = self.listed()
        self.assertEqual(set(images), {'head image.jpg', 'new.webp', 'unrelated.png'})
        value = images['head image.jpg']
        self.assertTrue(value.startswith('/media/assets/'))
        self.assertIn(value, Path(self.page.file.path).read_text())
        self.assertIn(images['unrelated.png'], draft.read_text())
        expected = markup.replace(f'./assets/{encoded}', value).replace(f"'./assets/{self.old}'", f"'{value}'")
        self.assertEqual(html.read_text(), expected)
        self.assertEqual(
            Path(settings.MEDIA_ROOT, value.removeprefix('/media/')).read_bytes(),
            to_webp(Path(self.xml_assets, self.old)),
        )
        self.assertIn('0 documents', self.migrate())
        self.assertEqual(self.listed(), images)
        self.assertEqual(Asset.objects.count(), 3)
        self.assertEqual(len(os.listdir(Path(settings.MEDIA_ROOT, 'assets'))), 3)

    def test_converts_legacy_png_to_webp(self):
        source = Path(self.xml_assets, 'unrelated.png')
        original = source.read_bytes()
        Path(self.page.file.path).write_text('<HTML><Image src="./assets/unrelated.png"/></HTML>')
        self.migrate()
        asset = self.page.images.get(name='unrelated.png').asset
        self.assertTrue(asset.file.name.endswith('.webp'))
        with Image.open(asset.file.path) as image:
            self.assertEqual(image.format, 'WEBP')
        self.assertIn(asset.file.url, Path(self.page.file.path).read_text())
        self.assertEqual(source.read_bytes(), original)

    @patch('generator.management.commands.migrate_central_images.to_webp', side_effect=OSError)
    def test_keeps_original_when_conversion_fails(self, convert):
        source = Path(self.xml_assets, 'unrelated.png')
        Path(self.page.file.path).write_text('<HTML><Image src="./assets/unrelated.png"/></HTML>')
        self.migrate()
        asset = self.page.images.get(name='unrelated.png').asset
        self.assertTrue(asset.file.name.endswith('.png'))
        self.assertEqual(Path(asset.file.path).read_bytes(), source.read_bytes())
        self.assertIn(asset.file.url, Path(self.page.file.path).read_text())
        convert.assert_called()

    @override_settings(MEDIA_URL='https://cdn.example.org/media/')
    def test_numeric_xml_entities_and_custom_media_host(self):
        Path(self.xml_assets, 'हिंदी.png').write_bytes(make_image())
        src = 'हिंदी.png'.encode('ascii', 'xmlcharrefreplace').decode()
        Path(self.page.file.path).write_text(f'<HTML><Image src="./assets/{src}"/></HTML>')
        self.migrate()
        url = self.listed()['हिंदी.png']
        self.assertTrue(url.startswith('https://cdn.example.org/media/assets/'))
        self.assertIn(url, Path(self.page.file.path).read_text())

    def test_skips_symlinked_folders_and_generated_sidecars(self):
        source = Path(self.xml_assets, self.own.replace('.webp', '.png'))
        source.write_bytes(make_image())
        Path(str(source) + '.webp').write_bytes(make_image(fmt='WEBP'))
        self.migrate()
        self.assertNotIn('new.png.webp', self.listed())
        self.page.draft_file = create_file(self.xml_folder, 'Home.xml.draft')
        self.page.save()
        Path(self.page.draft_file.path).symlink_to(self.page.file.path)
        Path(self.xml_assets).rename(Path(self.xml_folder.path, 'originals'))
        Path(self.xml_assets).symlink_to(Path(self.xml_folder.path, 'originals'))
        self.assertIn('0 image sources', self.migrate())

    def test_bad_encoding_skips_the_whole_page_and_migrates_the_next(self):
        bad = Path(self.page.page.path)
        bad.write_bytes(b'\xff')
        original = Path(self.page.file.path).read_bytes()
        good = XMLPage.objects.create(title='Next', file=create_file(self.xml_folder, 'Next.xml'))
        Path(good.file.path).write_bytes(original)

        report = self.migrate()
        self.assertIn(f'Page {self.page.pk}: skipping non-UTF-8 file {bad}', report)
        self.assertIn('1 skipped', report)
        self.assertEqual(bad.read_bytes(), b'\xff')
        self.assertEqual(Path(self.page.file.path).read_bytes(), original)
        self.assertFalse(self.page.images.exists())
        self.assertIn(good.images.get().asset.file.url, Path(good.file.path).read_text())

    def test_uses_html_backup_when_only_published_copy_survives(self):
        Path(self.xml_assets, self.old).rename(Path(self.html_assets, self.old))
        self.migrate()
        self.assertIn(self.listed()['head image.jpg'], Path(self.page.file.path).read_text())

    def test_ignores_missing_unsafe_or_invalid_targets(self):
        folder = Path(self.xml_assets)
        (folder / 'link.jpg').symlink_to(folder / self.old)
        (folder / 'invalid.jpg').write_bytes(b'not an image')
        (folder / 'unsupported.png').write_bytes(make_image(fmt='PPM'))
        html = Path(self.page.page.path)
        markup = ''.join(
            f'<img src="./assets/{name}">'
            for name in ['invalid.jpg', 'unsupported.png', 'missing.jpg', 'link.jpg', '..%2Fsecret.jpg']
        )
        html.write_text(markup)
        report = self.migrate()
        self.assertIn('Skipping', report)
        self.assertIn('missing image missing.jpg', report)
        self.assertEqual(html.read_text(), markup)
        self.assertEqual(Asset.objects.count(), 2)

    def test_preserves_different_published_bytes_with_the_same_label(self):
        html = Path(self.page.page.path)
        html.write_text(f'<img src="./assets/{self.old}">')
        Path(self.html_assets, self.old).write_bytes(make_image(fmt='JPEG', colour=(1, 2, 3)))
        self.migrate()
        values = self.listed()
        self.assertIn(values['head image (2).jpg'], html.read_text())
        self.assertIn(values['head image.jpg'], Path(self.page.file.path).read_text())
        self.assertNotEqual(values['head image.jpg'], values['head image (2).jpg'])

    def test_hindi_page_with_missing_assets_uses_english_original(self):
        hindi = Folder.objects.create(folder_name='Hindi', parent=self.xml_folder.parent)
        node = Folder.objects.create(folder_name='ECE', parent=hindi)
        draft = create_file(node, 'Home.xml.draft')
        translated = XMLPage.objects.create(title='Home', draft_file=draft)
        Path(draft.path).write_bytes(Path(self.page.file.path).read_bytes())
        self.migrate()
        link = translated.images.get()
        self.assertEqual(link.asset.file.url, self.listed()['head image.jpg'])
        self.assertIn(link.asset.file.url, Path(draft.path).read_text())
        self.assertEqual(Asset.objects.count(), 2)

    @patch('generator.utils.transpiler.requests.post')
    def test_preview_and_republish_send_the_same_central_src_to_core(self, post):
        self.migrate()
        Menu.objects.create(folder=self.xml_folder, menu='[]')
        value = self.listed()['head image.jpg']
        post.return_value.status_code = 200
        post.return_value.content = f'<img src="{value}">'.encode()
        with patch('shutil.copyfile') as copy:
            response = self.client.get('/generator/preview/', {'xml_page_pk': self.page.pk})
            self.assertContains(response, value)
            ok, msg = self.page.publish(republish=True)
            self.assertTrue(ok, msg)
        copy.assert_not_called()
        self.assertEqual(post.call_count, 2)
        for call in post.call_args_list:
            self.assertIn(value, Path(call.kwargs['json']['input_path']).read_text())
        self.assertEqual(os.listdir(self.preview_dir), [])
        self.assertEqual(os.listdir(self.html_assets), [])


@override_settings(CACHES=LOCMEM)
class SharedImageTests(PageImagesTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.migrate()
        self.asset = self.page.images.get(name='head image.jpg').asset
        self.client.force_authenticate(user=grant(self.xml_folder, NODE_MAINTAINER, Folder))

    @patch('generator.views.xmlpage.write_xml_hindi')
    def test_hindi_link_survives_deleting_the_source_page(self, write):
        write.delay.return_value.id = 'translation-task'
        hindi = Folder.objects.create(folder_name='Hindi', parent=self.xml_folder.parent)
        node = Folder.objects.create(folder_name='ECE', parent=hindi)
        response = self.client.post(f'/generator/xml_pages/{self.page.pk}/convert_hindi/')
        self.assertEqual(response.status_code, 200, response.data)
        write.delay.assert_called_once()
        translated = XMLPage.objects.get(draft_file__folder=node)
        self.assertEqual(translated.images.get().asset, self.asset)
        self.assertFalse(Path(node.path, 'assets').exists())
        with patch('generator.tasks.unindex_page.delay'), self.captureOnCommitCallbacks(execute=True):
            result = self.client.delete(f'/generator/xml_pages/{self.page.pk}/')
        self.assertEqual(result.status_code, 200)
        self.assertTrue(Path(self.asset.file.path).is_file())
        self.assertEqual(Asset.objects.count(), 1)
        write_xml_hindi(*write.delay.call_args.args)
        self.assertIn(self.asset.file.url, Path(translated.draft_file.path).read_text())
        with self.captureOnCommitCallbacks(execute=True):
            XMLPage.objects.filter(pk=translated.pk).delete()
        self.assertFalse(Path(self.asset.file.path).exists())
        self.assertFalse(Asset.objects.exists())

    @override_settings(IITR_BASE_WEBSITE='https://iitr.ac.in', CMSREDESIGN_BASE_URL='https://cms.channeli.in')
    def test_local_absolute_urls_keep_the_file_alive_but_external_hosts_do_not(self):
        other = XMLPage.objects.create(title='Other', file=create_file(self.xml_folder, 'Other.xml'))
        src = self.asset.file.url
        for host in ('https://iitr.ac.in.example.org', 'https://[bad', 'https://iitr.ac.in@external.org'):
            Path(other.file.path).write_text(f'<HTML><Image src="{host}{src}"/></HTML>')
            sync_page_images(other)
            self.assertFalse(other.images.exists())
        for host in ('//cms.channeli.in', 'https://IITR.ac.in'):
            Path(other.file.path).write_text(f'<HTML><Image src="{host}{src}?v=2#image"/></HTML>')
            sync_page_images(other)
            self.assertEqual(other.images.get().asset, self.asset)
        with self.captureOnCommitCallbacks(execute=True):
            self.page.images.all().delete()
        self.assertTrue(Path(self.asset.file.path).is_file())
        self.assertEqual(other.images.get().asset, self.asset)

    def test_pasted_url_is_retained_until_both_versions_drop_it(self):
        other = XMLPage.objects.create(title='Other', file=create_file(self.xml_folder, 'Other.xml'))
        src = self.asset.file.url
        Path(other.file.path).write_text(f'<HTML><Body><Image src="{src}?v=1"/></Body></HTML>')
        data = {'label': 'HTML', 'children': [{'label': 'Head'}, {'label': 'Body'}]}
        saved = self.client.put(f'/generator/xml_pages/{other.pk}/', {'page_data': data}, format='json')
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(other.images.get().asset, self.asset)
        other.refresh_from_db()
        with (
            patch('generator.models.page.generate_html'),
            self.captureOnCommitCallbacks(execute=True),
            patch('generator.models.page.XMLPage._queue_search_indexing'),
        ):
            ok, msg = other.publish(republish=False)
        self.assertTrue(ok, msg)
        self.assertFalse(other.images.exists())
        self.assertTrue(Path(self.asset.file.path).exists())

    def test_pasting_then_discarding_a_draft_releases_only_its_link(self):
        other = XMLPage.objects.create(title='Other', file=create_file(self.xml_folder, 'Other.xml'))
        Path(other.file.path).write_text('<HTML><Head/><Body/></HTML>')
        body = {'label': 'Body', 'children': [{'label': 'Image', 'src': self.asset.file.url}]}
        data = {'label': 'HTML', 'children': [{'label': 'Head'}, body]}
        url = f'/generator/xml_pages/{other.pk}/'
        saved = self.client.put(url, {'page_data': data}, format='json')
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(other.images.get().asset, self.asset)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.get(url + 'restore_publish/').status_code, 200)
        self.assertFalse(other.images.exists())
        self.assertTrue(Path(self.asset.file.path).exists())

    def test_a_rendered_image_is_protected_when_the_xml_has_changed(self):
        Path(self.page.file.path).write_text('<HTML/>')
        Path(self.page.page.path).write_text(f'<img src="{self.asset.file.url}">')
        url = f'/generator/image/?xml_page_pk={self.page.pk}&image_name=head%20image.jpg'
        self.assertEqual(self.client.delete(url).status_code, 409)
        self.assertTrue(Path(self.asset.file.path).exists())

    def test_rollback_cancels_last_reference_cleanup(self):
        with self.captureOnCommitCallbacks(execute=True), transaction.atomic():
            self.page.images.all().delete()
            transaction.set_rollback(True)
        self.assertTrue(Path(self.asset.file.path).is_file())
        self.assertTrue(self.page.images.filter(asset=self.asset).exists())

    def test_cannot_delete_a_published_image_or_another_pages_image(self):
        url = f'/generator/image/?xml_page_pk={self.page.pk}&image_name='
        self.assertEqual(self.client.delete(url + 'head%20image.jpg').status_code, 409)
        self.assertEqual(self.client.delete(url + 'unknown.png').status_code, 404)
        self.assertTrue(Path(self.asset.file.path).is_file())

    def test_broken_xml_cannot_drop_a_shared_link(self):
        self.page.images.update(uploaded=False)
        Path(self.page.file.path).write_text('<HTML>')
        sync_page_images(self.page)
        self.assertTrue(self.page.images.filter(asset=self.asset).exists())


@override_settings(CACHES=LOCMEM)
class LegacyImageTests(PageImagesTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(user=grant(self.xml_folder, NODE_MAINTAINER, Folder))
        self.source = Path(self.xml_assets, self.old)
        self.source.write_bytes(b'unsupported image')
        self.migrate()
        self.assertIn(f'./assets/{self.old}', Path(self.page.file.path).read_text())

    def assert_only_legacy_image(self, folder):
        self.assertEqual(os.listdir(folder), [self.old])
        self.assertEqual(Path(folder, self.old).read_bytes(), self.source.read_bytes())

    @patch('generator.views.preview.generate_html', return_value=b'<html/>')
    def test_preview_copies_only_remaining_references_and_refreshes_changed_files(self, generate):
        with override_settings(PREVIEW_IMAGE_PATH=self.preview_dir):

            def preview():
                self.assertEqual(self.client.get('/generator/preview/', {'xml_page_pk': self.page.pk}).status_code, 200)
                self.assert_only_legacy_image(self.preview_dir)

            preview()
            with patch('shutil.copyfile') as copy:
                preview()
                copy.assert_not_called()
            self.source.write_bytes(b'updated')
            preview()
            generate.assert_called_once()

    @patch('generator.models.page.generate_html')
    @patch.object(XMLPage, '_queue_search_indexing')
    def test_republish_copies_only_remaining_references(self, _index, _generate):
        encoded = self.old.replace(' ', '%20')
        Path(self.xml_assets, 'link.jpg').symlink_to(self.source)
        Path(self.page.file.path).write_text(
            f'<HTML><Image src="./assets/{encoded}?v=2#section"/>'
            '<Image src="./assets/link.jpg"/><Image src="./assets/..%2FHome.xml"/></HTML>'
        )
        ok, message = self.page.publish(republish=True)
        self.assertTrue(ok, message)
        self.assert_only_legacy_image(self.html_assets)

    @patch('generator.views.xmlpage.write_xml_hindi')
    def test_hindi_conversion_copies_only_remaining_references(self, write):
        write.delay.return_value.id = 'translation'
        hindi = Folder.objects.create(folder_name='Hindi', parent=self.xml_folder.parent)
        node = Folder.objects.create(folder_name='ECE', parent=hindi)
        response = self.client.post(f'/generator/xml_pages/{self.page.pk}/convert_hindi/')
        self.assertEqual(response.status_code, 200, response.data)
        self.assert_only_legacy_image(Path(node.path, 'assets'))


@override_settings(CACHES=LOCMEM)
class DuplicatePageImageTests(PageImagesTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(user=grant(self.xml_folder, NODE_MAINTAINER, Folder))

    def duplicate(self, body):
        Path(self.page.file.path).write_text(f'<HTML><Body>{body}</Body></HTML>')
        self.migrate()
        response = self.client.post(f'/generator/xml_pages/{self.page.pk}/duplicate_page/', {'title': 'Copy'})
        self.assertEqual(response.status_code, 201, response.data)
        return XMLPage.objects.get(pk=response.data['duplicate_id'])

    def sources(self, page):
        tree = parse_xml_file((page.file or page.draft_file).path)
        return [element.get('src') for element in tree.iter('Image', 'FluidImage')]

    def test_copy_shows_the_same_images_without_another_file(self):
        copy = self.duplicate(f'<Image src="./assets/{self.own}"/><FluidImage src="./assets/{self.old}"/>')
        self.assertEqual(self.sources(copy), self.sources(self.page))
        self.assertCountEqual(
            copy.images.values_list('asset__file', flat=True), self.page.images.values_list('asset__file', flat=True)
        )
        self.assertEqual(len(os.listdir(Path(settings.MEDIA_ROOT, 'assets'))), 2)
        self.assertCountEqual(os.listdir(self.xml_assets), [self.old, self.own, 'unrelated.png'])

    def assert_survives_deletion(self, deleted, remaining):
        asset = remaining.images.get(name='new.webp').asset
        with patch('generator.tasks.unindex_page.delay'), self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(f'/generator/xml_pages/{deleted.pk}/')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(XMLPage.objects.filter(pk=deleted.pk).exists())
        self.assertEqual(self.sources(remaining), [asset.file.url])
        self.assertTrue(remaining.images.filter(asset=asset).exists())
        self.assertTrue(Path(asset.file.path).is_file())

    def test_deleting_the_original_keeps_the_images_of_the_copy(self):
        copy = self.duplicate(f'<Image src="./assets/{self.own}"/>')
        self.assert_survives_deletion(self.page, copy)

    def test_deleting_the_copy_keeps_the_images_of_the_original(self):
        copy = self.duplicate(f'<Image src="./assets/{self.own}"/>')
        self.assert_survives_deletion(copy, self.page)

    def test_missing_and_external_urls_are_preserved_without_extra_links(self):
        copy = self.duplicate(
            f'<Image src="./assets/gone.png"/><Image src="./assets/{self.own}"/>'
            '<Image src="https://iitr.ac.in/logo.png"/>'
        )
        self.assertEqual(
            self.sources(copy), ['./assets/gone.png', copy.images.get().asset.file.url, 'https://iitr.ac.in/logo.png']
        )

    def test_images_with_the_same_name_stay_apart(self):
        older = OLD_PREFIX + '_new.webp'
        Path(self.xml_assets, older).write_bytes(make_image(fmt='WEBP', colour=(1, 2, 3)))
        copy = self.duplicate(f'<Image src="./assets/{older}"/><Image src="./assets/{self.own}"/>')
        self.assertEqual(self.sources(copy), self.sources(self.page))
        self.assertEqual(len(set(self.sources(copy))), 2)
        self.assertCountEqual(copy.images.values_list('name', flat=True), ['new.webp', 'new (2).webp'])
