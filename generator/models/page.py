import os
import re
import shutil
from functools import partial

from django.contrib.contenttypes.fields import GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models, transaction

from chakra_auth.constants import NODE_MAINTAINER, PAGE_MAINTAINER
from chakra_auth.models import Permission
from chakra_backend.settings import IITR_BASE_WEBSITE, PERSONAL_ROOT
from confman.models import Shorturl
from filemanager.models import File, Folder
from filemanager.utils.file import create_file
from generator.models.menu import Menu
from generator.utils.images import copy_legacy_images
from generator.utils.transpiler import generate_html, get_html_folder_from_xml_folder

XML_FILE_REGEX = r'\.xml$'
XML_DRAFT_REGEX = r'\.draft$'


class Page(models.Model):
    """
    Pages abstracted into the Page model with the fields
    essential for regulating permissions on different pages.
    """

    file = models.OneToOneField(File, null=True, blank=True, on_delete=models.CASCADE)
    short_url = models.CharField(max_length=100, null=True, blank=True)

    class Meta:
        app_label = 'generator'

    def __str__(self):
        """
        Return the string representation of the model
        :return: the string representation of the model
        """

        return f'{self.pk}--{self.file.path} | {self.short_url}'

    @property
    def get_folder(self):
        return self.file.folder

    @property
    def path(self):
        return self.file.path


class XMLPage(models.Model):
    """
    This models will store the path to the XML file of
    Page. page be none if the Page is not published.
    """

    title = models.CharField(max_length=255, blank=True, null=True)
    file = models.OneToOneField(File, null=True, blank=True, on_delete=models.SET_NULL, related_name='xml_page')
    draft_file = models.OneToOneField(
        File, null=True, blank=True, on_delete=models.SET_NULL, related_name='draft_xml_page'
    )
    page = models.OneToOneField(Page, on_delete=models.SET_NULL, blank=True, null=True, related_name='xml_page')
    page_maintainers = GenericRelation(Permission, related_query_name='xml_pages')

    shorturl = GenericRelation(Shorturl, related_query_name='shorturl_pages')

    def __str__(self):
        """
        Return the string representation of the model
        :return: the string representation of the model
        """

        return f'{self.pk}: {self.title}'

    @property
    def get_folder(self):
        if self.draft_file:
            return self.draft_file.folder
        elif self.file:
            return self.file.folder

    @property
    def link(self):
        if self.file:
            page_path = self.file.relative_path
            page_path = page_path.replace('.xml', '.html')
            page_path = page_path.removeprefix('XML')
            link = f'{IITR_BASE_WEBSITE}{page_path}'
        else:
            link = 'None (publish page to view link)'
        return link

    def check_ancestor_folder(self, parent_folder):
        folder = self.get_folder
        return (
            folder is not None and parent_folder is not None and folder.ancestors().filter(pk=parent_folder.pk).exists()
        )

    @property
    def get_node_maintainers_permissions(self):
        return self.get_folder.maintainers.filter(role=NODE_MAINTAINER)

    @property
    def maintainers(self):
        maintainers = self.get_node_maintainers_permissions
        ct_page = ContentType.objects.get_for_model(XMLPage)
        maintainers |= Permission.objects.filter(content_type=ct_page, object_id=self.id, role=PAGE_MAINTAINER)
        return maintainers.distinct()

    @property
    def get_menu_for_page(self):
        parent_folder = self.get_folder
        try:
            folder = Folder.objects.get(id=parent_folder.id)
        except Folder.DoesNotExist:
            return None

        menu = Menu.objects.none
        while True:
            if folder is None:
                return None
            menu = Menu.objects.filter(folder=folder)
            if menu.exists():
                break
            folder = folder.parent
        return menu.get()

    def clean(self) -> None:
        super().clean()
        if self.file is None and self.draft_file is None:
            raise ValidationError('Both file and draft_file cannot be None!')

    def publish(self, republish=True):
        """
        Method to publish an XML Page
        """

        from generator.utils.page_assets import sync_page_images

        try:
            if republish is True:
                if self.file is None:
                    return (False, 'Republish True but no XML file')
                xml_file = self.file

            else:
                if self.draft_file is None:
                    return (False, "Draft doesn't exist")

                if self.file is not None:
                    xml_file = self.file
                    shutil.copy(self.draft_file.path, self.file.path)
                else:
                    xml_file = create_file(
                        parent_folder=self.get_folder,
                        file_name=f'{re.sub(XML_DRAFT_REGEX, "", self.draft_file.file_name)}',
                    )
                    self.file = xml_file
                    self.save()
                    shutil.copy(self.draft_file.path, xml_file.path)
            html_folder = get_html_folder_from_xml_folder(
                self.get_folder,
            )

            if self.page:
                generate_html(xml_file.path, self.page.path, False)
            else:
                html_file = create_file(
                    parent_folder=html_folder,
                    file_name=f'{re.sub(XML_FILE_REGEX, "", xml_file.file_name)}.html',
                )
                self.page = Page.objects.create(file=html_file)
                self.save()
                generate_html(xml_file.path, html_file.path, False)
        except Exception as e:
            print(e)
            return (False, str(e))

        if republish is False:
            self.file = xml_file
            if self.draft_file:
                self.draft_file.delete()
            self.draft_file = None

        try:
            if not self.page:
                page_obj = Page.objects.create(file=html_file)
                self.page = page_obj
                self.save()
            else:
                page_obj = self.page

        except Exception:
            return (False, 'Error creating Page')

        xml_node = self.get_folder.path
        copy_legacy_images(xml_file.path, os.path.join(page_obj.get_folder.path, 'assets'))
        sync_page_images(self)
        self._queue_search_indexing()

        # Inject a hindi-url meta tag on non-Hindi pages; short-url subdomains
        # cannot derive the Hindi URL from window.location.
        if 'Hindi' not in xml_node:
            html_file_path = page_obj.file.path
            personal_root = PERSONAL_ROOT.rstrip('/')
            rel_path = html_file_path.replace(personal_root, '')
            hindi_url = rel_path.replace('/HTML/', '/Hindi/', 1)
            hindi_html_path = html_file_path.replace('/HTML/', '/HTML/Hindi/', 1)
            if os.path.exists(html_file_path) and os.path.exists(hindi_html_path):
                try:
                    with open(html_file_path, 'r', encoding='utf-8') as f:
                        content = f.read()
                    meta_tag = f'<meta name="hindi-url" content="{hindi_url}">'
                    if 'name="hindi-url"' in content:
                        content = re.sub(r'<meta name="hindi-url"[^>]*>', meta_tag, content)
                    else:
                        content = content.replace('<head>', f'<head>\n    {meta_tag}', 1)
                    with open(html_file_path, 'w', encoding='utf-8') as f:
                        f.write(content)
                except Exception:
                    pass

        return (True, 'Page published successfully')

    def _queue_search_indexing(self):
        # generator.tasks imports this module, so the task is resolved at call time.
        from generator.tasks import index_page

        transaction.on_commit(partial(index_page.delay, self.pk))

    class Meta:
        app_label = 'generator'
