import io
import os
import shutil
import tempfile
import zipfile

from django.conf import settings
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.models import ChakraUser
from filemanager.models import Folder
from filemanager.utils.sanitize_filename import sanitize


class FolderViewTestCase(APITestCase):
    """An XML root folder with a chakra admin logged in."""

    def setUp(self):
        self.user = ChakraUser.objects.create(username='admin', email='admin@iitr.ac.in', is_chakra_admin=True)
        self.client.force_authenticate(user=self.user)
        self.root = Folder.objects.create(folder_name='XML', parent=None)

    def tearDown(self):
        if '/tmp/' in settings.PERSONAL_ROOT or settings.PERSONAL_ROOT.startswith('/var/folders'):
            for item in os.listdir(settings.PERSONAL_ROOT):
                path = os.path.join(settings.PERSONAL_ROOT, item)
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)


class FolderMoveTests(FolderViewTestCase):
    """The move_folder action in filemanager.views.folder.FolderViewSet."""

    def move(self, folder, destination):
        return self.client.post(f'/filemanager/folder/{folder.pk}/move_folder/', {'destination': destination.pk})

    def test_move_relocates_the_folder_and_reparents_the_row(self):
        destination = Folder.objects.create(folder_name='HTML', parent=None)
        folder = Folder.objects.create(folder_name='CSE', parent=self.root)
        old_path = folder.path

        response = self.move(folder, destination)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        folder.refresh_from_db()
        self.assertEqual(folder.parent, destination)
        self.assertTrue(os.path.isdir(folder.path))
        self.assertFalse(os.path.exists(old_path))

    def test_move_onto_an_existing_name_is_rejected(self):
        destination = Folder.objects.create(folder_name='HTML', parent=None)
        Folder.objects.create(folder_name='CSE', parent=destination)
        folder = Folder.objects.create(folder_name='CSE', parent=self.root)

        response = self.move(folder, destination)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        folder.refresh_from_db()
        self.assertEqual(folder.parent, self.root)


class FolderBadInputTests(FolderViewTestCase):
    """Copy, move and rename answer 400 for a request they can't use, not 500."""

    def setUp(self):
        super().setUp()
        self.folder = Folder.objects.create(folder_name='CSE', parent=self.root)

    def post(self, action, data=None, pk=None, **kwargs):
        return self.client.post(f'/filemanager/folder/{pk or self.folder.pk}/{action}/', data or {}, **kwargs)

    def assert_refused(self, response, message):
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.content.decode(), message)
        self.folder.refresh_from_db()
        self.assertEqual((self.folder.folder_name, self.folder.parent), ('CSE', self.root))
        self.assertEqual(Folder.objects.count(), 2)

    def test_copy_and_move_need_a_destination(self):
        for action in ('copy_folder', 'move_folder'):
            for data in ({}, {'destination': ''}, {'destination': 'abc'}):
                with self.subTest(action=action, data=data):
                    self.assert_refused(self.post(action, data), 'destination must be the id of a folder')

    def test_copy_and_move_refuse_a_destination_that_is_not_a_number_in_json(self):
        for action in ('copy_folder', 'move_folder'):
            for destination in (None, 'abc', [1]):
                with self.subTest(action=action, destination=destination):
                    response = self.post(action, {'destination': destination}, format='json')
                    self.assert_refused(response, 'destination must be the id of a folder')

    def test_copy_and_move_refuse_a_destination_that_does_not_exist(self):
        for action in ('copy_folder', 'move_folder'):
            with self.subTest(action=action):
                self.assert_refused(self.post(action, {'destination': 999999}), 'destination folder doesnot found')

    def test_rename_needs_a_new_name(self):
        for data in ({}, {'new_name': ''}, {'new_name': '   '}):
            with self.subTest(data=data):
                self.assert_refused(self.post('rename_folder', data), 'new_name is required')

    def test_rename_of_a_folder_that_does_not_exist_is_refused(self):
        response = self.post('rename_folder', {'new_name': 'ECE'}, pk=999999)
        self.assert_refused(response, 'Folder doesnot found')

    def test_rename_takes_the_whole_name_from_a_form_and_from_json(self):
        for new_name, kwargs in (('ECE', {}), ('Mech', {'format': 'json'})):
            with self.subTest(new_name=new_name):
                response = self.post('rename_folder', {'new_name': new_name}, **kwargs)
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.folder.refresh_from_db()
                self.assertEqual(self.folder.folder_name, new_name)
                self.assertTrue(os.path.isdir(self.folder.path))


class FolderCreateNodeTests(FolderViewTestCase):
    """The create_node action in filemanager.views.folder.FolderViewSet."""

    def setUp(self):
        super().setUp()
        self.node = Folder.objects.create(folder_name='CSE', parent=self.root)
        html_root = Folder.objects.create(folder_name='HTML', parent=None)
        Folder.objects.create(folder_name='CSE', parent=html_root)
        hindi_root = Folder.objects.create(folder_name='Hindi', parent=self.root)
        Folder.objects.create(folder_name='CSE', parent=hindi_root)

    def create_node(self, folder_name):
        return self.client.post(
            '/filemanager/folder/create_node/',
            {'parent_node_pk': self.node.pk, 'folder_name': folder_name},
        )

    def assert_created_inside_the_node(self, folder_name):
        created = Folder.objects.get(parent=self.node)
        self.assertEqual(created.folder_name, sanitize(folder_name))
        self.assertEqual(os.path.dirname(created.path), self.node.path)
        self.assertTrue(os.path.isdir(os.path.join(created.path, 'assets')))

    def test_create_node_makes_the_folder_in_all_three_trees(self):
        response = self.create_node('Faculty')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assert_created_inside_the_node('Faculty')
        self.assertEqual(Folder.objects.filter(folder_name='Faculty').count(), 3)

    def test_create_node_strips_a_relative_path_from_the_folder_name(self):
        response = self.create_node('../evil')

        self.assertNotIn('evil', os.listdir(self.root.path))
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assert_created_inside_the_node('../evil')

    def test_create_node_strips_an_absolute_path_from_the_folder_name(self):
        outside = tempfile.mkdtemp()
        try:
            response = self.create_node(os.path.join(outside, 'evil'))

            self.assertEqual(os.listdir(outside), [])
            self.assertEqual(response.status_code, status.HTTP_201_CREATED)
            self.assert_created_inside_the_node(os.path.join(outside, 'evil'))
        finally:
            shutil.rmtree(outside, ignore_errors=True)


class FolderDownloadTests(FolderViewTestCase):
    """The download action in filemanager.views.folder.FolderViewSet."""

    def download(self, folder):
        return self.client.get(f'/filemanager/folder/{folder.pk}/download/')

    def test_download_quotes_a_filename_holding_spaces(self):
        folder = Folder.objects.create(folder_name='Mathematics Department', parent=self.root)

        response = self.download(folder)
        payload = b''.join(response.streaming_content)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response['Content-Type'], 'application/zip')
        self.assertEqual(response['Content-Disposition'], 'attachment; filename="Mathematics Department.zip"')
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(payload)))

    def test_download_returns_the_contents_of_the_folder(self):
        folder = Folder.objects.create(folder_name='Notices', parent=self.root)
        with open(os.path.join(folder.path, 'notice.txt'), 'w') as handle:
            handle.write('hello')

        response = self.download(folder)
        payload = b''.join(response.streaming_content)

        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertEqual(archive.read('notice.txt'), b'hello')
