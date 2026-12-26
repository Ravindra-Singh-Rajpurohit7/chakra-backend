import os
import shutil

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import NODE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from filemanager.models import Folder


class ValidNodesTests(APITestCase):
    """The folders a node maintainer may add pages to, grouped by top-level node."""

    def setUp(self):
        self.user = ChakraUser.objects.create_user(username='maintainer', password='x')
        self.client.force_authenticate(user=self.user)
        xml = Folder.objects.create(folder_name='XML')
        self.departments = Folder.objects.create(folder_name='Departments', parent=xml)
        self.centres = Folder.objects.create(folder_name='Centres', parent=xml)

    def tearDown(self):
        if '/tmp/' in settings.PERSONAL_ROOT or settings.PERSONAL_ROOT.startswith('/var/folders'):
            for item in os.listdir(settings.PERSONAL_ROOT):
                shutil.rmtree(os.path.join(settings.PERSONAL_ROOT, item), ignore_errors=True)

    def node(self, name, parent, maintained=True):
        folder = Folder.objects.create(folder_name=name, parent=parent)
        if maintained:
            Permission.objects.create(
                user=self.user,
                role=NODE_MAINTAINER,
                content_type=ContentType.objects.get_for_model(Folder),
                object_id=folder.pk,
            )
        return folder

    def valid_nodes(self):
        response = self.client.get('/generator/valid_nodes/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.data

    def test_two_nodes_under_one_top_level_node_are_both_listed(self):
        cse = self.node('CSE', self.departments)
        ece = self.node('ECE', self.departments)
        labs = self.node('Labs', cse, maintained=False)

        self.assertEqual(
            self.valid_nodes(),
            {
                'Departments': [
                    {'id': cse.pk, 'name': 'CSE'},
                    {'id': ece.pk, 'name': 'ECE'},
                    {'id': labs.pk, 'name': 'Labs'},
                ]
            },
        )

    def test_nodes_are_listed_by_name_under_their_own_top_level_node(self):
        physics = self.node('Physics', self.departments)
        civil = self.node('Civil', self.departments)
        nano = self.node('Nanotechnology', self.centres)
        self.node('Chemistry', self.departments, maintained=False)

        self.assertEqual(
            self.valid_nodes(),
            {
                'Departments': [{'id': civil.pk, 'name': 'Civil'}, {'id': physics.pk, 'name': 'Physics'}],
                'Centres': [{'id': nano.pk, 'name': 'Nanotechnology'}],
            },
        )

    def test_a_node_maintained_twice_over_is_listed_once(self):
        cse = self.node('CSE', self.departments)
        labs = self.node('Labs', cse)

        self.assertEqual(
            self.valid_nodes(),
            {'Departments': [{'id': cse.pk, 'name': 'CSE'}, {'id': labs.pk, 'name': 'Labs'}]},
        )
