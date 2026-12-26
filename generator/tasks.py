import json

from celery import shared_task
from django.core.cache import cache

from filemanager.models import Folder
from generator.constants import CACHE_PUBLISH_ALL_TIMEOUT
from generator.models import XMLPage
from generator.utils import search
from generator.utils.menu import read_menu
from generator.utils.publish_folder import publish_folder, publish_result_key

# TODO: Refactor circular imports by removing scoped imports


@shared_task
def publish_for_a_folder(folder_pk, all_pages=True, include_draft=False):
    summary = publish_folder(Folder.objects.get(pk=folder_pk), all_pages, include_draft)
    cache.set(publish_result_key(folder_pk), summary, CACHE_PUBLISH_ALL_TIMEOUT)
    cache.delete(str(folder_pk))
    return summary


@shared_task(ignore_result=True)
def index_page(xml_page_pk):
    xml_page = XMLPage.objects.filter(pk=xml_page_pk).first()
    if xml_page is not None and xml_page.file is not None:
        search.add(xml_page)


@shared_task(ignore_result=True)
def unindex_page(xml_page_pk):
    search.remove(xml_page_pk)


@shared_task
def write_xml_hindi(page_data: dict, path: str, page_pk: str, hindi_page_pk=None):
    from generator.utils.page_assets import sync_page_images
    from generator.utils.write_xml import write_xml

    write_xml(page_data, path, is_hindi=True)
    if hindi_page_pk is not None:
        sync_page_images(XMLPage.objects.get(pk=hindi_page_pk))
    cache.delete(page_pk)


@shared_task
def create_hindi_menu(instance, **kwargs):
    from generator.models import Menu
    from generator.models.menu import build_hindi_menu

    menuList = read_menu(instance.get('menu'))
    hindi_folder = Folder.objects.get(id=kwargs.get('hindi_folder'))
    qs = Menu.objects.filter(folder=hindi_folder)
    if not qs.exists():
        hindiMenu = json.dumps(build_hindi_menu(menuList))
        cache.delete(hindi_folder.id)
        Menu.objects.create(menu=str(hindiMenu), folder=hindi_folder)
