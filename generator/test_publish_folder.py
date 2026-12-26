import os
import shutil
import tempfile
from io import StringIO
from unittest.mock import patch

from celery.result import EagerResult
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import override_settings
from rest_framework.test import APITestCase

from chakra_auth.models import ChakraUser
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import Menu, XMLPage
from generator.tasks import publish_for_a_folder

LOCMEM = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}


def fake_transpile(xml_path, html_path, *_args):
    with open(xml_path) as xml:
        content = xml.read()
    if content == 'broken':
        raise ValueError('cannot transpile')
    with open(html_path, 'w') as html:
        html.write(content)


@override_settings(CACHES=LOCMEM)
class PublishFolderTestCase(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        for patcher in (
            self.settings(PERSONAL_ROOT=root + '/'),
            patch('generator.models.page.generate_html', fake_transpile),
        ):
            patcher.__enter__()
            self.addCleanup(patcher.__exit__, None, None, None)

        self.xml = Folder.objects.create(folder_name='XML')
        self.html = Folder.objects.create(folder_name='HTML')
        self.dept = self.make_folder('ECE', self.xml, self.html)

    def make_folder(self, name, xml_parent, html_parent):
        folder = Folder.objects.create(folder_name=name, parent=xml_parent)
        for path in (folder.path, Folder.objects.create(folder_name=name, parent=html_parent).path):
            os.makedirs(os.path.join(path, 'assets'), exist_ok=True)
        return folder

    def make_page(self, name, published=None, draft=None, folder=None):
        files = {}
        for field, suffix, content in (('file', 'xml', published), ('draft_file', 'draft', draft)):
            if content is not None:
                files[field] = create_file(parent_folder=folder or self.dept, file_name=f'{name}.{suffix}')
                with open(files[field].path, 'w') as handle:
                    handle.write(content)
        return XMLPage.objects.create(title=name, **files)

    def html_of(self, page):
        page.refresh_from_db()
        if page.page is None:
            return None
        with open(page.page.path) as handle:
            return handle.read()

    def run_command(self, *args):
        out = StringIO()
        call_command('masspublish', '--folder_path', 'XML/ECE', *args, stdout=out)
        return out.getvalue()

    def run_task(self, **kwargs):
        return publish_for_a_folder(folder_pk=self.dept.pk, **kwargs)


class SamePagesTests(PublishFolderTestCase):
    def both(self, check, command_args=(), **task_kwargs):
        for name, run in (
            ('command', lambda: self.run_command(*command_args)),
            ('task', lambda: self.run_task(**task_kwargs)),
        ):
            with self.subTest(name):
                check(run, name)

    def test_draft_is_published_when_drafts_are_included(self):
        def check(run, name):
            page = self.make_page(name, published='old', draft='new')
            published = self.make_page(f'{name}-published', published='kept')
            run()
            self.assertEqual(self.html_of(page), 'new')
            self.assertIsNone(page.draft_file)
            self.assertEqual(self.html_of(published), 'kept')

        self.both(check, ['--include-draft'], include_draft=True)

    def test_drafts_are_ignored_by_default(self):
        def check(run, name):
            page = self.make_page(name, published='old', draft='new')
            draft_only = self.make_page(f'{name}-draft', draft='new')
            run()
            self.assertEqual(self.html_of(page), 'old')
            self.assertIsNotNone(page.draft_file)
            self.assertIsNone(self.html_of(draft_only))

        self.both(check)

    def test_subfolders_with_a_menu_need_all(self):
        html_dept = Folder.objects.get(folder_name='ECE', parent=self.html)
        lab = self.make_folder('Lab', self.dept, html_dept)
        plain = self.make_folder('Plain', self.dept, html_dept)
        for folder in (self.dept, lab):
            Menu.objects.get_or_create(folder=folder, defaults={'menu': '[]'})

        def check(run_all, name):
            top = self.make_page(name, published='top')
            in_lab = self.make_page(f'{name}-lab', published='lab', folder=lab)
            in_plain = self.make_page(f'{name}-plain', published='plain', folder=plain)
            if name == 'command':
                self.run_command()
            else:
                self.run_task(all_pages=False)
            self.assertEqual(self.html_of(top), 'top')
            self.assertEqual(self.html_of(in_plain), 'plain')
            self.assertIsNone(self.html_of(in_lab))
            run_all()
            self.assertEqual(self.html_of(in_lab), 'lab')

        self.both(check, ['--all'])


class FailureTests(PublishFolderTestCase):
    def test_summary_lists_failures_and_the_rest_is_published(self):
        good = self.make_page('good', published='good')
        bad = self.make_page('bad', published='broken')
        self.make_page('draft', draft='draft')

        with self.assertLogs('generator.utils.publish_folder', 'ERROR'):
            summary = self.run_task()

        self.assertEqual(self.html_of(good), 'good')
        self.assertEqual(
            summary,
            {
                'published': 1,
                'skipped': 1,
                'failed': [{'id': bad.pk, 'title': 'bad', 'message': 'cannot transpile'}],
            },
        )

    def test_an_exception_in_one_page_does_not_stop_the_others(self):
        self.make_page('one', published='one')
        self.make_page('two', published='two')

        with (
            patch.object(XMLPage, 'publish', side_effect=[OSError('disk full'), (True, '')]),
            self.assertLogs('generator.utils.publish_folder', 'ERROR') as logs,
        ):
            summary = self.run_task()

        self.assertEqual((summary['published'], summary['failed'][0]['message']), (1, 'disk full'))
        self.assertIn('Traceback', logs.output[0])

    def test_command_reports_only_the_errors_of_its_own_run(self):
        bad = self.make_page('bad', published='broken')
        for _ in range(2):
            with self.assertRaises(CommandError) as error:
                self.run_command()
            self.assertEqual(str(error.exception).count('cannot transpile'), 1)

        with open(bad.file.path, 'w') as handle:
            handle.write('fixed')
        self.assertIn('Published 1 pages, skipped 0', self.run_command())


class PublishAllApiTests(PublishFolderTestCase):
    def setUp(self):
        super().setUp()
        user = ChakraUser.objects.create(username='admin', email='admin@iitr.ac.in', is_superuser=True)
        self.client.force_authenticate(user=user)

    def poll(self):
        return self.client.get('/generator/poll_state/', {'folder_id': self.dept.pk}).data

    def poll_task(self, value, state):
        cache.set(str(self.dept.pk), 'task-id')
        with patch('generator.views.publish.AsyncResult', return_value=EagerResult('task-id', value, state)):
            return self.poll()

    def test_all_defaults_to_true_and_can_be_turned_off(self):
        for data, expected in (({}, True), ({'all': False}, False)):
            with (
                self.subTest(data),
                patch('generator.views.publish.IsNodeMaintainer.has_object_permission', return_value=True),
                patch('generator.views.publish.publish_for_a_folder.delay') as delay,
            ):
                delay.return_value.id = 'task-id'
                response = self.client.post(
                    '/generator/publish_all/', {'folder_pk': self.dept.pk, **data}, format='json'
                )
                self.assertEqual(response.status_code, 200)
                delay.assert_called_once_with(folder_pk=self.dept.pk, all_pages=expected, include_draft=False)

    def test_poll_reports_a_running_and_a_crashed_task(self):
        with patch('generator.views.publish.AsyncResult') as result:
            result.return_value.ready.return_value = False
            cache.set(str(self.dept.pk), 'task-id')
            self.assertEqual(self.poll(), {'msg': 'PENDING'})
        self.assertEqual(self.poll_task(ValueError('boom'), 'FAILURE'), {'msg': 'FAILURE'})

    def test_poll_reports_the_pages_that_failed(self):
        self.make_page('good', published='good')
        bad = self.make_page('bad', published='broken')
        cache.set(str(self.dept.pk), 'task-id')
        with self.assertLogs('generator.utils.publish_folder', 'ERROR'):
            summary = self.run_task()

        expected = {
            'msg': 'FAILURE',
            'published': 1,
            'skipped': 0,
            'failed': 1,
            'failed_pages': [{'id': bad.pk, 'title': 'bad'}],
        }
        self.assertIsNone(cache.get(str(self.dept.pk)))
        self.assertEqual(self.poll(), expected)
        self.assertEqual(self.poll_task(summary, 'SUCCESS'), expected)

    def test_poll_reports_success(self):
        self.assertEqual(self.poll(), {'msg': 'SUCCESS'})
        self.assertEqual(self.poll_task(None, 'SUCCESS'), {'msg': 'SUCCESS'})
        self.make_page('good', published='good')
        self.run_task()
        self.assertEqual(self.poll()['msg'], 'SUCCESS')
        self.assertEqual(self.poll()['published'], 1)

    def test_poll_needs_a_folder_id(self):
        self.assertEqual(self.client.get('/generator/poll_state/').status_code, 400)
