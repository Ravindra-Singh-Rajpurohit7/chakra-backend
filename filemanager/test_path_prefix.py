import shutil
import tempfile

from django.test import TestCase, override_settings

from chakra_backend.settings import IITR_BASE_WEBSITE
from filemanager.models import Folder
from filemanager.serializers import FileSerializer, RootFolderSerializer
from filemanager.utils.file import create_file


class PathPrefixTests(TestCase):
    """Only the leading XML/ or HTML is taken off a path, never letters of a name."""

    def setUp(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        override = override_settings(PERSONAL_ROOT=root)
        override.enable()
        self.addCleanup(override.disable)

    def folder(self, path, **more):
        folder = None
        for name in path.split('/'):
            folder, _ = Folder.objects.get_or_create(folder_name=name, parent=folder, defaults=more)
        return folder

    def test_a_folder_path_loses_only_the_xml_root(self):
        paths = {
            'XML/Mathematics': 'Mathematics',
            'XML/Library/Staff': 'Library/Staff',
            'XML/Departments/CIVIL': 'Departments/CIVIL',
            'XML/XML/LXM': 'XML/LXM',
            'HTML/Mathematics': 'HTML/Mathematics',
        }
        for path, expected in paths.items():
            with self.subTest(path=path):
                self.assertEqual(RootFolderSerializer(self.folder(path)).data['path'], expected)

    def test_a_static_file_link_keeps_the_whole_file_name(self):
        names = ['NOTICE.TXT', 'MATH', 'HTML', 'logo.png']
        static = self.folder('HTML/site/static', is_website_uploadable=False)
        for name in names:
            with self.subTest(name=name):
                file = create_file(static, name)

                self.assertEqual(FileSerializer(file).data['link'], f'{IITR_BASE_WEBSITE}/site/static/{name}')
