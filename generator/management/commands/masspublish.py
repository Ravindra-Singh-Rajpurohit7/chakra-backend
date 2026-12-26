from django.core.management.base import BaseCommand, CommandError

from filemanager.models import Folder
from generator.utils.publish_folder import publish_folder


class Command(BaseCommand):
    """
    Class which implements a django-admin command
    """

    help = 'Publish all Pages in a folder (and its subfolders). '

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            '--folder_path',
            type=str,
            help='Path to the folder you want to publish. Publishes the Mail folder '
            '(excluing Departments/Folders having thier own Menu) when run without this arg',
        )
        parser.add_argument('--all', action='store_true', help='Also publish subfolders that have their own Menu')
        parser.add_argument(
            '--include-draft',
            action='store_true',
            help='Publish the draft of every page that has one, and the published file of the others. '
            'Drafts are ignored without this arg',
        )

    def handle(self, *args, **options) -> None:
        folder_path = options.get('folder_path', None)
        if folder_path is None:
            folder_path = 'XML'

        folder = None
        # Get that folder instance from filemanager.
        for path in folder_path.split('/'):
            try:
                folder = Folder.objects.get(folder_name=path, parent=folder)
            except Folder.DoesNotExist:
                raise CommandError(
                    'The given folder Path does not exist. Maybe you used a trailing slash '
                    'in your folder path which is not required?'
                )

        summary = publish_folder(folder, options.get('all', False), options.get('include_draft', False))
        self.stdout.write(f'Published {summary["published"]} pages, skipped {summary["skipped"]}')

        if summary['failed']:
            errors = '\n'.join(f'{page["id"]}: {page["title"]}: {page["message"]}' for page in summary['failed'])
            raise CommandError(f'The following pages had problems publishing:\n{errors}')
