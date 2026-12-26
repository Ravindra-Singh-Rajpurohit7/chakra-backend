import os
import shutil
from unittest.mock import Mock, patch

from django.conf import settings
from django.core.cache import cache
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.models import ChakraUser
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import XMLPage

LOCMEM = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}


def page_xml(name):
    head = f'<Head><Title innerText="{name}"/></Head>'
    return f'<HTML>{head}<Body><TypographyText innerText="{name}"/></Body></HTML>'


@override_settings(CACHES=LOCMEM)
class RenamedPageTests(APITestCase):
    """A page keeps its file when its title changes, so its Hindi page is found by file name."""

    def setUp(self):
        cache.clear()
        xml = Folder.objects.create(folder_name='XML')
        self.folder = Folder.objects.create(folder_name='ECE', parent=xml)
        self.other_folder = Folder.objects.create(folder_name='CSE', parent=xml)
        self.hindi_folder = Folder.objects.create(
            folder_name='ECE', parent=Folder.objects.create(folder_name='Hindi', parent=xml)
        )
        for folder in (self.folder, self.other_folder, self.hindi_folder):
            os.makedirs(folder.path, exist_ok=True)
        self.page = self.published('about')
        admin = ChakraUser.objects.create(username='admin', email='admin@iitr.ac.in', is_chakra_admin=True)
        self.client.force_authenticate(user=admin)
        patcher = patch('generator.views.xmlpage.write_xml_hindi')
        self.queue = patcher.start().delay
        self.queue.side_effect = self.translate
        self.addCleanup(patcher.stop)

    def tearDown(self):
        cache.clear()
        if '/tmp/' in settings.PERSONAL_ROOT or settings.PERSONAL_ROOT.startswith('/var/folders'):
            for item in os.listdir(settings.PERSONAL_ROOT):
                path = os.path.join(settings.PERSONAL_ROOT, item)
                shutil.rmtree(path, ignore_errors=True) if os.path.isdir(path) else os.remove(path)

    def translate(self, _page_data, path, _pk, hindi_page_pk):
        """Stands in for the translation task, which writes the draft."""
        with open(path, 'w') as handle:
            handle.write(page_xml('hindi'))
        return Mock(id='task-id')

    def file(self, folder, name, text):
        file = create_file(parent_folder=folder, file_name=name)
        with open(file.path, 'w') as handle:
            handle.write(page_xml(text))
        return file

    def published(self, name, folder=None, title=None):
        return XMLPage.objects.create(
            title=title or name, file=self.file(folder or self.folder, f'{name}.xml', f'english {name}')
        )

    def rename(self, page, title):
        return self.client.put(
            f'/generator/xml_pages/{page.pk}/update_head/', {'title': title, 'description': 'd'}, format='json'
        )

    def convert(self, page=None, overwrite=False, expected=status.HTTP_200_OK):
        cache.clear()  # the last conversion has finished
        response = self.client.post(
            f'/generator/xml_pages/{(page or self.page).pk}/convert_hindi/',
            {'force_overwrite': overwrite},
            format='json',
        )
        self.assertEqual(response.status_code, expected, response.data)

    def english(self, hindi):
        return self.client.get(f'/generator/xml_pages/{hindi.pk}/eng/')

    def hindi_pages(self):
        return [page for page in XMLPage.objects.order_by('pk') if page.get_folder == self.hindi_folder]

    def test_converting_a_renamed_page_updates_its_hindi_page(self):
        self.convert()
        [hindi] = self.hindi_pages()

        self.assertEqual(self.rename(self.page, 'About us').status_code, status.HTTP_200_OK)
        self.convert(expected=status.HTTP_409_CONFLICT)
        self.convert(overwrite=True)

        self.assertEqual(self.hindi_pages(), [hindi])
        self.assertEqual(hindi.draft_file.file_name, 'about.xml.draft')

    def test_a_published_hindi_page_gets_a_draft_next_to_it(self):
        hindi = self.published('about', folder=self.hindi_folder)
        self.rename(self.page, 'About us')

        self.convert(expected=status.HTTP_409_CONFLICT)
        self.convert(overwrite=True)

        self.assertEqual(self.hindi_pages(), [hindi])
        hindi.refresh_from_db()
        self.assertEqual(hindi.draft_file.file_name, 'about.xml.draft')

    def test_first_conversion_after_a_rename_uses_the_english_file_name(self):
        self.rename(self.page, 'About us')

        self.convert()

        [hindi] = self.hindi_pages()
        self.assertEqual(hindi.draft_file.file_name, 'about.xml.draft')
        self.assertEqual(self.english(hindi).status_code, status.HTTP_200_OK)

    def test_an_unpublished_page_converts_to_its_own_file_name(self):
        draft = XMLPage.objects.create(title='Renamed', draft_file=self.file(self.folder, 'news.xml.draft', 'news'))

        self.convert(draft)
        self.convert(draft, overwrite=True)

        [hindi] = self.hindi_pages()
        self.assertEqual(hindi.draft_file.file_name, 'news.xml.draft')

    def test_a_page_that_took_over_an_old_title_gets_its_own_hindi_page(self):
        self.convert()
        self.rename(self.page, 'About us')
        namesake = self.published('info', title='about')

        self.convert(namesake)

        names = [page.draft_file.file_name for page in self.hindi_pages()]
        self.assertEqual(names, ['about.xml.draft', 'info.xml.draft'])

    def test_english_source_of_a_hindi_page_named_after_the_title(self):
        self.rename(self.page, 'About us')
        self.published('other', folder=self.other_folder, title='About us')
        hindi = XMLPage.objects.create(
            title='About us', draft_file=self.file(self.hindi_folder, 'About us.xml.draft', 'hindi')
        )

        response = self.english(hindi)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('english about', str(response.data['json']))

    def test_a_hindi_page_without_an_english_page_is_not_found(self):
        hindi = XMLPage.objects.create(title='gone', draft_file=self.file(self.hindi_folder, 'gone.xml.draft', 'hindi'))

        response = self.english(hindi)

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(response.data, {'msg': 'The English page was not found'})

    def test_renaming_to_a_title_in_the_same_folder_is_refused(self):
        self.published('contact')

        response = self.rename(self.page, 'contact')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data, {'msg': 'Page with given name already exists'})
        self.page.refresh_from_db()
        self.assertEqual(self.page.title, 'about')
        self.assertIsNone(self.page.draft_file)

    def test_a_title_is_free_in_another_folder_and_a_page_can_take_its_own_name_back(self):
        self.published('contact', folder=self.other_folder)

        for title in ('contact', 'about', 'about'):
            with self.subTest(title=title):
                self.assertEqual(self.rename(self.page, title).status_code, status.HTTP_200_OK)
                self.page.refresh_from_db()
                self.assertEqual(self.page.title, title)
