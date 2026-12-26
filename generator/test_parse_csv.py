import os
import shutil
from unittest.mock import Mock, patch

import requests
from django.conf import settings
from django.test import SimpleTestCase
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.models import ChakraUser
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.constants import CSV_FETCH_TIMEOUT_SECONDS
from generator.models import XMLPage
from generator.utils.parse_csv import parse_csv

SHEET_URL = 'https://docs.google.com/spreadsheets/d/e/abc/pub?gid=1940484652&single=true&output=csv'


def csv_response(body):
    response = Mock(is_redirect=False)
    response.iter_content.return_value = [body if isinstance(body, bytes) else body.encode('utf-8')]
    response.raise_for_status.return_value = None
    return response


def cell_text(table):
    return [[cell['innerText'] for cell in row['children']] for row in table['children']]


@patch('generator.utils.parse_csv.requests.Session.get')
class ParseCsvTestCase(SimpleTestCase):
    def test_builds_table_from_sheet(self, get):
        get.return_value = csv_response('Name,Year\nGuntu Ravikumar,2024\n')

        table = parse_csv(SHEET_URL)

        header, row = table['children']
        self.assertEqual(table['src'], SHEET_URL)
        self.assertEqual([cell['innerText'] for cell in header['children']], ['Name', 'Year'])
        self.assertEqual([cell['label'] for cell in header['children']], ['TableHeadCell', 'TableHeadCell'])
        self.assertEqual([cell['innerText'] for cell in row['children']], ['Guntu Ravikumar', '2024'])

    def test_hindi_text_and_the_rupee_sign_come_through_unchanged(self, get):
        get.return_value = csv_response('शुल्क,Name\n₹500,हिन्दी\n€20,Café\n')

        self.assertEqual(cell_text(parse_csv(SHEET_URL)), [['शुल्क', 'Name'], ['₹500', 'हिन्दी'], ['€20', 'Café']])

    def test_a_byte_order_mark_is_not_part_of_the_first_header(self, get):
        get.return_value = csv_response('\ufeffFee,Name\n₹500,हिन्दी\n')

        self.assertEqual(cell_text(parse_csv(SHEET_URL)), [['Fee', 'Name'], ['₹500', 'हिन्दी']])

    def test_a_sheet_that_is_not_utf8_is_read_as_latin1(self, get):
        get.return_value = csv_response('Name,Place\nRenée,Café\n'.encode('ISO-8859-1'))

        self.assertEqual(cell_text(parse_csv(SHEET_URL)), [['Name', 'Place'], ['Renée', 'Café']])

    def test_fetch_is_bounded_by_timeout(self, get):
        get.return_value = csv_response('Name\nA\n')

        parse_csv(SHEET_URL)

        self.assertEqual(get.call_args.kwargs['timeout'], CSV_FETCH_TIMEOUT_SECONDS)

    def test_timeout_names_the_sheet(self, get):
        get.side_effect = requests.Timeout()

        with self.assertRaisesMessage(ValueError, 'gid 1940484652) for a table: timed out after'):
            parse_csv(SHEET_URL)

    def test_http_error_is_reported(self, get):
        get.return_value.is_redirect = False
        get.return_value.raise_for_status.side_effect = requests.HTTPError('400 Client Error')

        with self.assertRaisesMessage(ValueError, "Couldn't load the Google Sheet (gid 1940484652) for a table."):
            parse_csv(SHEET_URL)

    def test_connection_error_without_gid(self, get):
        get.side_effect = requests.ConnectionError()

        with self.assertRaisesMessage(ValueError, "Couldn't load the Google Sheet for a table."):
            parse_csv('https://example.com/table.csv')


class SaveDraftWithUnreachableSheetTestCase(APITestCase):
    def setUp(self):
        self.user = ChakraUser.objects.create_user(username='testadmin', password='password', is_chakra_admin=True)
        self.folder = Folder.objects.create(folder_name='Alumni', parent=Folder.objects.create(folder_name='XML'))
        os.makedirs(self.folder.path, exist_ok=True)
        self.xml_page = XMLPage.objects.create(
            title='Alumni', draft_file=create_file(parent_folder=self.folder, file_name='Alumni.xml.draft')
        )
        self.client.force_authenticate(user=self.user)

    def tearDown(self):
        if '/tmp/' in settings.PERSONAL_ROOT or settings.PERSONAL_ROOT.startswith('/var/folders'):
            for item in os.listdir(settings.PERSONAL_ROOT):
                item_path = os.path.join(settings.PERSONAL_ROOT, item)
                if os.path.isdir(item_path):
                    shutil.rmtree(item_path)

    @patch('generator.utils.parse_csv.requests.Session.get', side_effect=requests.Timeout())
    def test_save_returns_readable_error(self, get):
        page_data = {'label': 'HTML', 'children': [{'label': 'Table', 'src': SHEET_URL}]}

        response = self.client.put(f'/generator/xml_pages/{self.xml_page.pk}/', {'page_data': page_data}, format='json')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('timed out after', response.data['msg'])

    @patch('generator.utils.parse_csv.requests.Session.get', side_effect=requests.Timeout())
    def test_failed_first_save_keeps_published_page_editable(self, get):
        published = XMLPage.objects.create(
            title='Alumni Published', file=create_file(parent_folder=self.folder, file_name='Alumni Published.xml')
        )
        with open(published.file.path, 'w') as xml:
            xml.write('<HTML><Head/><Body/></HTML>')
        page_data = {'label': 'HTML', 'children': [{'label': 'Table', 'src': SHEET_URL}]}

        response = self.client.put(f'/generator/xml_pages/{published.pk}/', {'page_data': page_data}, format='json')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        published.refresh_from_db()
        self.assertIsNone(published.draft_file)
        self.assertEqual(self.client.get(f'/generator/xml_pages/{published.pk}/').status_code, status.HTTP_200_OK)
