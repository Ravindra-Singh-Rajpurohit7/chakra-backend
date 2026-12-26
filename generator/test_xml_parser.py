import json
import os
import shutil
import socket
import tempfile
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase
from lxml import etree as ET
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.models import ChakraUser
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.cron import notice_list_publish_cron
from generator.models import XMLPage
from generator.utils.images import _referenced_assets
from generator.utils.parse_xml import json_from_file, parse_xml_file
from generator.utils.write_xml import write_xml

MARKER = 'outside-the-document'

PAGE = {
    'label': 'HTML',
    'children': [
        {
            'label': 'Head',
            'children': [
                {'label': 'Meta', 'name': 'title', 'content': 'Research & Development'},
                {'label': 'Meta', 'name': 'keywords', 'content': 'labs "quoted" <tag>'},
            ],
        },
        {
            'label': 'Body',
            'children': [
                {
                    'label': 'TitleBox',
                    'children': [{'label': 'TypographyText', 'type': 'section-heading', 'innerText': 'R & D'}],
                },
                {'label': 'Description', 'innerText': '<p>a&nbsp;b &copy; \u0939\u093f\u0928\u094d\u0926\u0940</p>'},
                {'label': 'Image', 'src': './assets/photo.png', 'alt': ''},
            ],
        },
    ],
}

CDATA_PAGE = (
    b'<HTML>\n'
    b'    <Head>\n'
    b'        <Meta name="title" content="A &amp; B"/>\n'
    b'    </Head>\n'
    b'    <Body>\n'
    b'        <Description><![CDATA[<p>a&nbsp;b &copy; &lt; 2026</p>]]></Description>\n'
    b'        <TypographyText>x &lt; y &#169; \xc2\xa9</TypographyText>\n'
    b'    </Body>\n'
    b'</HTML>\n'
)

CDATA_PAGE_WRITTEN = (
    b'<HTML>\n'
    b'    <Head>\n'
    b'        <Meta name="title" content="A &amp; B"/>\n'
    b'    </Head>\n'
    b'    <Body>\n'
    b'        <Description>&lt;p&gt;a&amp;nbsp;b &amp;copy; &amp;lt; 2026&lt;/p&gt;</Description>\n'
    b'        <TypographyText>x &lt; y &#169; &#169;</TypographyText>\n'
    b'    </Body>\n'
    b'</HTML>'
)


class XmlFilesMixin:
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def write(self, name, content):
        path = os.path.join(self.dir, name)
        with open(path, 'wb') as handle:
            handle.write(content if isinstance(content, bytes) else content.encode())
        return path

    def page(self, doctype, text='&ref;'):
        return self.write('page.xml', f'<!DOCTYPE HTML {doctype}><HTML><Body><Text>{text}</Text></Body></HTML>')


class EntityReferenceTests(XmlFilesMixin, SimpleTestCase):
    def test_declared_entity_is_not_expanded(self):
        path = self.page(f'[<!ENTITY part "{MARKER}"><!ENTITY ref "&part;&part;&part;">]')
        data, _ = json_from_file(path)
        self.assertNotIn(MARKER, json.dumps(data))
        self.assertEqual(data['children'][0]['children'][0]['innerText'], '')

    def test_text_around_a_reference_still_loads(self):
        path = self.page(f'[<!ENTITY ref "{MARKER}">]', text='before &ref; after')
        data, max_id = json_from_file(path)
        text = data['children'][0]['children'][0]
        self.assertEqual(text['innerText'], 'before ')
        self.assertNotIn('children', text)
        self.assertEqual(max_id, 3)

    def test_entity_naming_a_local_file_is_not_read(self):
        other = self.write('other.txt', MARKER)
        path = self.page(f'[<!ENTITY ref SYSTEM "file://{other}">]')
        data, _ = json_from_file(path)
        self.assertNotIn(MARKER, json.dumps(data))
        self.assertNotIn(MARKER.encode(), ET.tostring(parse_xml_file(path).getroot()))

    def test_entity_naming_a_url_is_not_requested(self):
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        listener.setblocking(False)
        path = self.page(f'[<!ENTITY ref SYSTEM "http://127.0.0.1:{listener.getsockname()[1]}/ref">]')
        json_from_file(path)
        with self.assertRaises(BlockingIOError):
            listener.accept()

    def test_document_type_file_is_not_loaded(self):
        dtd = self.write('page.dtd', f'<!ENTITY ref "{MARKER}">')
        path = self.page(f'SYSTEM "file://{dtd}"')
        data, _ = json_from_file(path)
        self.assertNotIn(MARKER, json.dumps(data))

    def test_asset_scan_uses_the_same_parser(self):
        other = self.write('other.txt', './assets/secret.png')
        path = self.write(
            'page.xml',
            f'<!DOCTYPE HTML [<!ENTITY ref SYSTEM "file://{other}">]>'
            '<HTML><Image src="./assets/photo.png"/><Text>&ref;</Text></HTML>',
        )
        self.assertEqual(_referenced_assets(path), {'photo.png'})


class RoundTripTests(XmlFilesMixin, SimpleTestCase):
    def test_written_page_reads_back_to_the_same_bytes(self):
        path = os.path.join(self.dir, 'page.xml')
        write_xml(PAGE, path)
        with open(path, 'rb') as handle:
            written = handle.read()
        tree = parse_xml_file(path)
        self.assertEqual(ET.tostring(tree), written)
        ET.indent(tree, space='    ')
        self.assertEqual(ET.tostring(tree), written)

    def test_written_page_loads_the_same_json(self):
        path = os.path.join(self.dir, 'page.xml')
        write_xml(PAGE, path)
        data, _ = json_from_file(path)
        description = data['children'][1]['children'][1]
        self.assertEqual(description['innerText'], PAGE['children'][1]['children'][1]['innerText'])
        self.assertEqual(data['children'][0]['children'][1]['content'], 'labs "quoted" <tag>')

    def test_character_data_section_is_written_as_before(self):
        path = self.write('page.xml', CDATA_PAGE)
        tree = parse_xml_file(path)
        self.assertEqual(ET.tostring(tree), CDATA_PAGE_WRITTEN)
        self.assertEqual(ET.tostring(tree), ET.tostring(ET.parse(path)))
        ET.indent(tree, space='    ')
        self.assertEqual(ET.tostring(tree), CDATA_PAGE_WRITTEN)

    def test_character_data_section_text_is_kept_verbatim(self):
        path = self.write('page.xml', CDATA_PAGE)
        data, _ = json_from_file(path)
        self.assertEqual(data['children'][1]['children'][0]['innerText'], '<p>a&nbsp;b &copy; &lt; 2026</p>')


class StoredPageTests(APITestCase):
    """Callers that read a stored page file."""

    def setUp(self):
        xml_root = Folder.objects.create(folder_name='XML', parent=None)
        Folder.objects.create(folder_name='HTML', parent=None)
        self.node = Folder.objects.create(folder_name='CSE', parent=xml_root)
        for name in ('XML', 'HTML'):
            self.addCleanup(shutil.rmtree, os.path.join(settings.PERSONAL_ROOT, name), ignore_errors=True)

    def stored_page(self, title, body):
        file = create_file(self.node, f'{title}.xml')
        with open(file.path, 'w') as handle:
            handle.write(
                f'<!DOCTYPE HTML [<!ENTITY ref "{MARKER}">]>'
                f'<HTML><Head><Meta name="title" content="{title}"/></Head><Body>{body}</Body></HTML>'
            )
        return XMLPage.objects.create(title=title, file=file)

    def test_copy_of_a_page_keeps_references_unexpanded(self):
        page = self.stored_page('notes', '<Menu/><Image src="./assets/a.png"/><Text>&ref;</Text>')
        admin = ChakraUser.objects.create(username='admin', email='admin@iitr.ac.in', is_chakra_admin=True)
        self.client.force_authenticate(user=admin)

        response = self.client.post(f'/generator/xml_pages/{page.pk}/duplicate_page/', {'title': 'copy'})

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        copy = XMLPage.objects.get(pk=response.data['duplicate_id'])
        with open(copy.draft_file.path) as handle:
            written = handle.read()
        self.assertIn('<Text>&ref;</Text>', written)
        self.assertIn(f'<Menu xml_page_id="{copy.pk}"/>', written)
        self.assertIn('<Meta name="title" content="copy"/>', written)
        self.assertIn('<Image src="./assets/a.png"/>', written)

    def duplicate(self, page, title):
        admin = ChakraUser.objects.create(username='admin', email='admin@iitr.ac.in', is_chakra_admin=True)
        self.client.force_authenticate(user=admin)
        return self.client.post(f'/generator/xml_pages/{page.pk}/duplicate_page/', {'title': title})

    def test_copy_can_take_a_title_used_in_another_folder(self):
        page = self.stored_page('about', '<Text>About</Text>')
        other = Folder.objects.create(folder_name='ECE', parent=self.node.parent)
        XMLPage.objects.create(title='index', file=create_file(other, 'index.xml'))

        response = self.duplicate(page, 'index')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        copy = XMLPage.objects.get(pk=response.data['duplicate_id'])
        self.assertEqual((copy.title, copy.draft_file.folder), ('index', self.node))

    def test_copy_cannot_take_a_title_used_in_the_same_folder(self):
        page = self.stored_page('about', '<Text>About</Text>')
        self.stored_page('index', '<Text>Home</Text>')

        response = self.duplicate(page, 'index')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data, {'msg': 'Page with given name already exists'})
        self.assertEqual(XMLPage.objects.filter(title='index').count(), 1)

    def test_copy_is_refused_when_its_file_name_is_taken(self):
        page = self.stored_page('about', '<Text>About</Text>')
        # A file on disk that no page owns, left behind by an upload say.
        with open(os.path.join(os.path.dirname(page.file.path), 'index.xml.draft'), 'w') as handle:
            handle.write('<HTML/>')

        response = self.duplicate(page, 'index')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data, {'msg': 'file with same name already exists'})
        self.assertFalse(XMLPage.objects.filter(title='index').exists())

    def test_scheduled_publish_picks_notice_list_pages_only(self):
        notices = self.stored_page('notices', '<NoticeList/>')
        self.stored_page('plain', '<Text>&ref;</Text>')

        with patch('generator.cron.generate_html') as generate_html:
            notice_list_publish_cron()

        self.assertEqual([call.args[0] for call in generate_html.call_args_list], [notices.file.path])
