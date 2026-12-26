import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from chakra_auth.constants import JOSH_USER, NODE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from chakra_auth.views.permissions import UserPermissionsViewset
from filemanager.models import Folder
from filemanager.permissions.file import HasFileOwnerPermission
from filemanager.permissions.folder import HasFolderMoveCopyPermission, HasFolderOwnerPermission
from filemanager.utils.file import create_file
from generator.models import XMLPage
from generator.permissions.footer import FooterPermission


class FolderPathTests(TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.enterContext(self.settings(PERSONAL_ROOT=self.directory))
        self.root = Folder.objects.create(folder_name='XML')
        self.dept = Folder.objects.create(parent=self.root, folder_name='CS')
        self.lab = Folder.objects.create(parent=self.dept, folder_name='Lab')
        self.neighbour = Folder.objects.create(parent=self.root, folder_name='CSE')
        self.file = create_file(self.lab, 'project.xml')
        self.user = ChakraUser.objects.create(username='editor')
        self.request = SimpleNamespace(user=self.user, method='GET')

    def grant(self, folder, role=NODE_MAINTAINER):
        return Permission.objects.create(
            user=self.user, role=role, content_type=ContentType.objects.get_for_model(Folder), object_id=folder.pk
        )

    def test_non_admin_cannot_create_a_folder_without_a_parent(self):
        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post('/filemanager/folder/', {'folder_name': 'orphan'}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Folder.objects.filter(folder_name='orphan').exists())

    def test_deep_path_and_unsaved_children(self):
        folder = self.lab
        for name in ['a', 'b', 'c', 'd']:
            folder = Folder.objects.create(parent=folder, folder_name=name)
        leaf = Folder.objects.get(pk=folder.pk)
        with self.assertNumQueries(0):
            self.assertEqual(leaf.path, os.path.join(self.directory, 'XML/CS/Lab/a/b/c/d'))
            child = Folder(parent=leaf, folder_name='new')
            self.assertEqual(child.get_path(), 'XML/CS/Lab/a/b/c/d/new')
        with self.assertNumQueries(1):
            self.assertEqual(self.root.descendents.count(), 7)
        with self.assertNumQueries(1):
            self.assertEqual(self.dept.descendents.count(), 5)

    def test_rename_then_move_rewrites_only_the_leading_prefix(self):
        repeated = Folder.objects.create(
            parent=Folder.objects.create(parent=self.lab, folder_name='XML'), folder_name='CS'
        )
        self.dept.folder_name = 'ECE'
        self.dept.save(update_fields=['folder_name'], overide=True)
        repeated.refresh_from_db()
        self.assertEqual(repeated.get_path(), 'XML/ECE/Lab/XML/CS')
        self.dept.parent = self.neighbour
        self.dept.save(overide=True)
        self.file.refresh_from_db()
        repeated.refresh_from_db()
        self.assertEqual(repeated.get_path(), 'XML/CSE/ECE/Lab/XML/CS')
        self.assertEqual(self.file.upload.name, 'XML/CSE/ECE/Lab/project.xml')
        self.assertEqual(self.file.relative_path, self.file.upload.name)
        self.neighbour.refresh_from_db()
        self.assertEqual(self.neighbour.get_path(), 'XML/CSE')

    def test_partial_save_uses_only_persisted_fields(self):
        self.lab.folder_name = 'ignored'
        self.lab.parent = self.neighbour
        self.lab.save(update_fields=['parent'], overide=True)
        self.lab.refresh_from_db()
        self.assertEqual(self.lab.path_cache, 'XML/CSE/Lab')
        self.lab.is_website_uploadable = False
        self.lab.save(update_fields=['is_website_uploadable'])
        self.lab.refresh_from_db()
        self.assertFalse(self.lab.is_website_uploadable)
        self.assertEqual(self.lab.path_cache, 'XML/CSE/Lab')

    def test_cyclic_move_is_rejected(self):
        self.assertFalse(HasFolderMoveCopyPermission().has_object_permission(self.request, None, self.dept, self.lab))
        self.dept.parent = self.lab
        with self.assertRaises(ValidationError):
            self.dept.save(overide=True)
        self.dept.refresh_from_db()
        self.assertEqual(self.dept.path_cache, 'XML/CS')

    def test_scope_of_inherited_permissions_after_move(self):
        self.grant(self.root)
        permission = self.grant(self.dept)
        page = XMLPage.objects.create(file=self.file)
        with self.assertNumQueries(1):
            self.assertEqual(list(page.get_node_maintainers_permissions), [permission])
        self.assertTrue(page.check_ancestor_folder(self.root))
        self.assertFalse(page.check_ancestor_folder(self.neighbour))
        self.assertTrue(FooterPermission().has_object_permission(self.request, None, self.file))
        self.lab.parent = self.neighbour
        self.lab.save(overide=True)
        page.refresh_from_db()
        self.assertFalse(page.get_node_maintainers_permissions.exists())
        self.grant(self.neighbour, JOSH_USER)
        self.file.refresh_from_db()
        self.assertTrue(HasFolderOwnerPermission().has_object_permission(self.request, None, self.lab))
        self.assertTrue(HasFileOwnerPermission().has_object_permission(self.request, None, self.file))

    def test_folder_listing_uses_one_query_and_excludes_siblings(self):
        self.grant(self.dept)
        self.grant(self.lab)
        view = UserPermissionsViewset()
        with self.assertNumQueries(1):
            rows = view.get_all_folders(self.request).data
        self.assertCountEqual([row['id'] for row in rows], [self.dept.pk, self.lab.pk])
        self.assertNotIn('path_cache', rows[0])
        self.user.is_chakra_admin = True
        with self.assertNumQueries(1):
            rows = view.get_all_folders(self.request).data
        self.assertCountEqual([row['id'] for row in rows], [self.dept.pk, self.lab.pk, self.neighbour.pk])


class FolderPathMigrationTests(TransactionTestCase):
    def test_duplicate_paths_identify_both_folders_and_allow_retry(self):
        before = [('filemanager', '0009_alter_file_upload')]
        after = [('filemanager', '0010_folder_path_cache')]
        old_apps = MigrationExecutor(connection).migrate(before).apps
        old_folder = old_apps.get_model('filemanager', 'Folder')
        root = old_folder.objects.create(folder_name='XML')
        first = old_folder.objects.create(parent=root, folder_name='CS')
        duplicate = old_folder.objects.create(parent=root, folder_name='CS')
        try:
            with self.assertRaisesMessage(RuntimeError, 'Resolve duplicate folder paths') as error:
                MigrationExecutor(connection).migrate(after)
            for folder in (first, duplicate):
                self.assertIn(f"'XML/CS' (folder ID {folder.pk}, parent ID {root.pk})", str(error.exception))
        finally:
            duplicate.delete()
            MigrationExecutor(connection).migrate(after)
        self.assertEqual(Folder.objects.get(pk=first.pk).path_cache, 'XML/CS')
