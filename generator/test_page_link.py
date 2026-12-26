import shutil
import tempfile

from django.test import override_settings
from rest_framework.test import APITestCase

from chakra_auth.models import ChakraUser
from chakra_backend.settings import IITR_BASE_WEBSITE
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import XMLPage


class PageLinkTests(APITestCase):
    """A page's link starts after the XML root, whatever its folders and file are called."""

    def setUp(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        override = override_settings(PERSONAL_ROOT=root)
        override.enable()
        self.addCleanup(override.disable)
        admin = ChakraUser.objects.create(username='admin', email='admin@iitr.ac.in', is_chakra_admin=True)
        self.client.force_authenticate(user=admin)

    def test_a_page_link_starts_after_the_xml_root(self):
        folder = None
        for name in ('XML', 'Mathematics', 'XML'):
            folder = Folder.objects.create(folder_name=name, parent=folder)
        page = XMLPage.objects.create(title='XML Lab', file=create_file(folder, 'XMLLab.xml'))
        link = f'{IITR_BASE_WEBSITE}/Mathematics/XML/XMLLab.html'

        self.assertEqual(page.link, link)
        pages = self.client.get(f'/confman/subdomains/{folder.pk}/get_homepages/').data['pages']
        self.assertEqual([listed['link'] for listed in pages], [link])
