from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.models import ChakraUser

# Every action of XMLPageViewset that works on one page: (method, what follows the id).
ACTIONS = [
    ('get', ''),
    ('put', ''),
    ('delete', ''),
    ('get', 'get_logs/'),
    ('get', 'get_shorturls/'),
    ('get', 'get_page_maintainers/'),
    ('post', 'duplicate_page/'),
    ('get', 'page_info/'),
    ('get', 'restore_publish/'),
    ('put', 'update_head/'),
    ('get', 'eng/'),
    ('post', 'convert_hindi/'),
]
NOT_FOUND = {'msg': 'XMLPage does not exist', 'error': 'XMLPage does not exist'}


class PageLookupTests(APITestCase):
    """No action answers 500 for a page that isn't there, whatever its id looks like."""

    def setUp(self):
        admin = ChakraUser.objects.create(username='admin', email='admin@iitr.ac.in', is_chakra_admin=True)
        self.client.force_authenticate(user=admin)

    def request(self, method, pk, action):
        return getattr(self.client, method)(f'/generator/xml_pages/{pk}/{action}', {}, format='json')

    def test_a_page_that_does_not_exist_is_not_found(self):
        for method, action in ACTIONS:
            with self.subTest(method=method, action=action):
                response = self.request(method, 999999, action)
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
                self.assertEqual(response.data, NOT_FOUND)

    def test_an_id_that_is_not_a_number_is_not_found(self):
        for method, action in ACTIONS:
            for pk in ('abc', '12abc', '1.5', '-1'):
                with self.subTest(method=method, action=action, pk=pk):
                    response = self.request(method, pk, action)
                    self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_an_id_too_large_for_the_database_is_not_found(self):
        for method, action in ACTIONS:
            with self.subTest(method=method, action=action):
                response = self.request(method, '9' * 30, action)
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
