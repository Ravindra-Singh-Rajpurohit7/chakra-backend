import io
import os
import shutil
import zipfile

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.models import ChakraUser
from filemanager.models import File, Folder
from filemanager.utils.file import create_file


def make_zip(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, body in members.items():
            archive.writestr(name, body)
    return buffer.getvalue()


class StaticFolderTestCase(APITestCase):
    """A static folder and an ordinary folder, with a chakra admin logged in."""

    def setUp(self):
        self.user = ChakraUser.objects.create(username='admin', email='admin@iitr.ac.in', is_chakra_admin=True)
        self.client.force_authenticate(user=self.user)
        root = Folder.objects.create(folder_name='HTML', parent=None)
        self.static = Folder.objects.create(folder_name='static', parent=root, is_website_uploadable=False)
        self.ordinary = Folder.objects.create(folder_name='site', parent=root)

    def tearDown(self):
        if '/tmp/' in settings.PERSONAL_ROOT or settings.PERSONAL_ROOT.startswith('/var/folders'):
            for item in os.listdir(settings.PERSONAL_ROOT):
                path = os.path.join(settings.PERSONAL_ROOT, item)
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)

    def add(self, folder, name, body=b'a,b\n1,2\n'):
        file = create_file(folder, name)
        with open(file.path, 'wb') as handle:
            handle.write(body)
        return file


class FileRenameTests(StaticFolderTestCase):
    def rename(self, file, new_name):
        return self.client.post(f'/filemanager/files/{file.pk}/rename_file/', {'new_name': new_name})

    def test_rename_in_a_static_folder_keeps_the_file_type(self):
        file = self.add(self.static, 'report.csv')

        response = self.rename(file, 'report.html')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(os.listdir(self.static.path), ['report.csv'])
        file.refresh_from_db()
        self.assertEqual(file.file_name, 'report.csv')

    def test_rename_in_a_static_folder_with_the_same_type_succeeds(self):
        file = self.add(self.static, 'report.csv')

        response = self.rename(file, 'annual report.CSV')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(os.listdir(self.static.path), ['annual report.CSV'])

    def test_rename_in_an_ordinary_folder_may_change_the_type(self):
        file = self.add(self.ordinary, 'notes.txt')

        response = self.rename(file, 'notes.html')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(os.listdir(self.ordinary.path), ['notes.html'])


class FileCopyTests(StaticFolderTestCase):
    def copy(self, file, destination, **extra):
        data = {'destination': destination.pk, **extra}
        return self.client.post(f'/filemanager/files/{file.pk}/copy_file/', data, format='multipart')

    def test_copy_into_a_static_folder_checks_the_stored_file(self):
        file = self.add(self.ordinary, 'page.html', b'<p>hello</p>')
        described = SimpleUploadedFile('data.csv', b'a,b\n1,2\n', content_type='text/csv')

        response = self.copy(file, self.static, file_name='data.csv', upload=described)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(os.listdir(self.static.path), [])
        self.assertFalse(File.objects.filter(folder=self.static).exists())

    def test_copy_of_an_allowed_file_into_a_static_folder_succeeds(self):
        file = self.add(self.ordinary, 'data.csv')

        response = self.copy(file, self.static)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(os.listdir(self.static.path), ['data.csv'])


class FileBadInputTests(StaticFolderTestCase):
    """Copy, move and rename answer 400 for a request they can't use, not 500."""

    def setUp(self):
        super().setUp()
        self.file = self.add(self.ordinary, 'notes.html')

    def post(self, action, data=None, **kwargs):
        return self.client.post(f'/filemanager/files/{self.file.pk}/{action}/', data or {}, **kwargs)

    def assert_refused(self, response, message):
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.content.decode(), message)
        self.assertEqual(os.listdir(self.ordinary.path), ['notes.html'])
        self.assertEqual(File.objects.count(), 1)

    def test_copy_and_move_need_a_destination(self):
        for action in ('copy_file', 'move_file'):
            for data in ({}, {'destination': ''}, {'destination': 'abc'}):
                with self.subTest(action=action, data=data):
                    self.assert_refused(self.post(action, data), 'destination must be the id of a folder')

    def test_copy_and_move_refuse_a_destination_that_does_not_exist(self):
        for action in ('copy_file', 'move_file'):
            with self.subTest(action=action):
                self.assert_refused(self.post(action, {'destination': 999999}), 'destination folder doesnot found')

    def test_rename_needs_a_new_name(self):
        for data in ({}, {'new_name': ''}):
            with self.subTest(data=data):
                self.assert_refused(self.post('rename_file', data), 'new_name is required')

    def test_rename_takes_the_whole_name_from_json(self):
        response = self.post('rename_file', {'new_name': 'minutes.html'}, format='json')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(os.listdir(self.ordinary.path), ['minutes.html'])


class ZipUploadTests(StaticFolderTestCase):
    def unzip(self, folder, members):
        upload = SimpleUploadedFile('bundle.zip', make_zip(members), content_type='application/zip')
        data = {'folder': folder.pk, 'file_name': 'bundle.zip', 'upload': upload}
        return self.client.post('/filemanager/files/zip/', data, format='multipart')

    def test_zip_with_other_file_types_is_refused_in_a_static_folder(self):
        response = self.unzip(self.static, {'docs/report.pdf': b'%PDF-1.4', 'docs/page.HTML': b'<p>hello</p>'})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(os.listdir(self.static.path), [])

    def test_zip_of_documents_and_images_unpacks_into_a_static_folder(self):
        response = self.unzip(self.static, {'docs/report.pdf': b'%PDF-1.4', 'docs/img/logo.PNG': b'png', 'a.txt': b'a'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(sorted(os.listdir(self.static.path)), ['a.txt', 'docs'])
        self.assertEqual(sorted(os.listdir(os.path.join(self.static.path, 'docs'))), ['img', 'report.pdf'])

    def test_folders_unpacked_into_a_static_folder_stay_static(self):
        self.unzip(self.static, {'docs/img/logo.png': b'png'})

        created = Folder.objects.filter(folder_name__in=['docs', 'img'])
        self.assertEqual(created.count(), 2)
        self.assertFalse(created.filter(is_website_uploadable=True).exists())

    def test_zip_unpacks_any_file_type_into_an_ordinary_folder(self):
        response = self.unzip(self.ordinary, {'site/index.html': b'<p>hello</p>'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(os.listdir(os.path.join(self.ordinary.path, 'site')), ['index.html'])
        self.assertTrue(Folder.objects.get(folder_name='site', parent=self.ordinary).is_website_uploadable)


class FileDownloadTests(StaticFolderTestCase):
    """The download action in filemanager.views.file.FileViewSet."""

    def download(self, file):
        return self.client.get(f'/filemanager/files/{file.pk}/download/')

    def assert_saved_as(self, name, header):
        response = self.download(self.add(self.ordinary, name, body=b'%PDF-1.4 notice'))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response['Content-Disposition'], header)
        self.assertEqual(b''.join(response.streaming_content), b'%PDF-1.4 notice')

    def test_download_quotes_a_filename_holding_spaces(self):
        self.assert_saved_as('annual report.pdf', 'attachment; filename="annual report.pdf"')

    def test_download_quotes_a_filename_holding_a_comma(self):
        self.assert_saved_as('report, final.pdf', 'attachment; filename="report, final.pdf"')

    def test_download_keeps_a_filename_that_is_not_ascii(self):
        self.assert_saved_as(
            'सूचना.pdf', "attachment; filename*=utf-8''%E0%A4%B8%E0%A5%82%E0%A4%9A%E0%A4%A8%E0%A4%BE.pdf"
        )

    def test_download_is_streamed_with_the_type_of_the_file(self):
        response = self.download(self.add(self.ordinary, 'notice.pdf', body=b'%PDF-1.4'))

        self.assertTrue(response.streaming)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertEqual(response['Content-Length'], '8')

    def test_download_of_a_file_missing_on_disk_is_not_found(self):
        file = self.add(self.ordinary, 'notice.pdf')
        os.remove(file.path)

        response = self.download(file)

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
