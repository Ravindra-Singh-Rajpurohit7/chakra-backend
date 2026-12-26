import os
import shutil
from unittest.mock import patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import NODE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from filemanager.models import File, Folder
from filemanager.utils.file import create_file
from generator.models import EditLog, XMLPage

LOCMEM = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
ENGLISH = '<HTML><Head/><Body/></HTML>'
EDITED_HINDI = '<HTML><Head/><Body><Text>edited by hand</Text></Body></HTML>'


@override_settings(CACHES=LOCMEM)
class ConvertHindiOverwriteTests(APITestCase):
    """Converting again must not replace a Hindi page unless the editor confirmed it."""

    def setUp(self):
        cache.clear()
        xml = Folder.objects.create(folder_name='XML')
        self.folder = Folder.objects.create(folder_name='ECE', parent=xml)
        self.hindi_folder = Folder.objects.create(
            folder_name='ECE', parent=Folder.objects.create(folder_name='Hindi', parent=xml)
        )
        for folder in (self.folder, self.hindi_folder):
            os.makedirs(folder.path, exist_ok=True)
        self.page = XMLPage.objects.create(title='Home', file=self.write(self.folder, 'Home.xml', ENGLISH))
        user = ChakraUser.objects.create_user(username='maintainer', password='x')
        Permission.objects.create(
            user=user,
            role=NODE_MAINTAINER,
            content_type=ContentType.objects.get_for_model(Folder),
            object_id=self.folder.pk,
        )
        self.client.force_authenticate(user=user)
        patcher = patch('generator.views.xmlpage.write_xml_hindi')
        self.queue = patcher.start().delay
        self.queue.return_value.id = 'task-id'
        self.addCleanup(patcher.stop)

    def tearDown(self):
        cache.clear()
        if '/tmp/' in settings.PERSONAL_ROOT or settings.PERSONAL_ROOT.startswith('/var/folders'):
            for item in os.listdir(settings.PERSONAL_ROOT):
                path = os.path.join(settings.PERSONAL_ROOT, item)
                shutil.rmtree(path, ignore_errors=True) if os.path.isdir(path) else os.remove(path)

    @staticmethod
    def write(folder, name, content):
        file = create_file(parent_folder=folder, file_name=name)
        with open(file.path, 'w') as handle:
            handle.write(content)
        return file

    @staticmethod
    def read(file):
        with open(file.path) as handle:
            return handle.read()

    def convert(self, data=None, **kwargs):
        return self.client.post(f'/generator/xml_pages/{self.page.pk}/convert_hindi/', data, **kwargs)

    def state(self):
        rows = [sorted(model.objects.values_list('pk', flat=True)) for model in (Folder, File, XMLPage, EditLog)]
        on_disk = sorted(
            os.path.join(root, name) for root, _, names in os.walk(settings.PERSONAL_ROOT) for name in names
        )
        return rows, on_disk

    def assert_refused(self, response):
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertIn('already exists', response.data['msg'])
        self.queue.assert_not_called()

    def test_first_conversion_needs_no_confirmation(self):
        response = self.convert()

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        hindi = XMLPage.objects.exclude(pk=self.page.pk).get()
        self.assertEqual(hindi.draft_file.folder, self.hindi_folder)
        self.queue.assert_called_once()

    def test_existing_draft_is_refused_and_nothing_changes(self):
        hindi = XMLPage.objects.create(
            title='Home', draft_file=self.write(self.hindi_folder, 'Home.xml.draft', EDITED_HINDI)
        )
        before = self.state()

        self.assert_refused(self.convert())

        self.assertEqual(self.state(), before)
        self.assertEqual(self.read(hindi.draft_file), EDITED_HINDI)
        self.assertIsNone(cache.get(str(self.page.pk)))

    def test_existing_published_page_is_refused_and_gets_no_draft(self):
        hindi = XMLPage.objects.create(title='Home', file=self.write(self.hindi_folder, 'Home.xml', EDITED_HINDI))
        before = self.state()

        self.assert_refused(self.convert())

        self.assertEqual(self.state(), before)
        hindi.refresh_from_db()
        self.assertIsNone(hindi.draft_file)

    def test_only_true_confirms(self):
        XMLPage.objects.create(title='Home', file=self.write(self.hindi_folder, 'Home.xml', EDITED_HINDI))
        for value in (False, 'false', '', None, 0):
            with self.subTest(value=value):
                self.assert_refused(self.convert({'force_overwrite': value}, format='json'))

    def test_confirmed_conversion_overwrites_the_same_draft(self):
        hindi = XMLPage.objects.create(
            title='Home', draft_file=self.write(self.hindi_folder, 'Home.xml.draft', EDITED_HINDI)
        )
        for data, content_type in (({'force_overwrite': True}, 'json'), ({'force_overwrite': 'true'}, 'multipart')):
            with self.subTest(content_type=content_type):
                cache.clear()
                self.queue.reset_mock()
                response = self.convert(data, format=content_type)

                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(self.queue.call_args.args[1:], (hindi.draft_file.path, str(self.page.pk), hindi.pk))
        self.assertEqual(XMLPage.objects.count(), 2)

    def test_confirmed_conversion_of_a_published_page_writes_a_draft(self):
        hindi = XMLPage.objects.create(title='Home', file=self.write(self.hindi_folder, 'Home.xml', EDITED_HINDI))

        self.assertEqual(self.convert({'force_overwrite': True}, format='json').status_code, status.HTTP_200_OK)

        hindi.refresh_from_db()
        self.assertEqual(self.queue.call_args.args[1], hindi.draft_file.path)
        self.assertEqual(self.read(hindi.file), EDITED_HINDI)

    def test_a_running_conversion_is_reported_instead_of_asking_to_overwrite(self):
        self.convert()
        self.queue.reset_mock()
        before = self.state()

        with patch('generator.views.xmlpage.AsyncResult') as result:
            result.return_value.result = None
            result.return_value.state = 'PENDING'
            for data in ({}, {'force_overwrite': True}):
                with self.subTest(data=data):
                    response = self.convert(data, format='json')
                    self.assertEqual(response.status_code, status.HTTP_200_OK)
                    self.assertEqual(response.data, {'error': 'Page Conversion is already in Progress'})

        self.assertEqual(self.state(), before)
        self.queue.assert_not_called()
