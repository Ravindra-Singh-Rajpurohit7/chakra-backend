import logging

from django.db.models import Q

from generator.models import Menu, XMLPage

logger = logging.getLogger(__name__)


def publish_result_key(folder_pk):
    """Cache key of the summary of the last finished publish of a folder"""
    return f'publish_all:result:{folder_pk}'


def publish_folder(folder, all_pages=True, include_draft=False):
    """
    Publish the pages of a folder and its subfolders.

    With include_draft, a page that has a draft is published from it; otherwise drafts are ignored.
    Without all_pages, subfolders that have their own Menu are left out.
    :return: number of published and skipped pages, and the failed pages with their messages
    """
    summary = {'published': 0, 'skipped': 0, 'failed': []}
    folders = [folder]

    while folders:
        current = folders.pop()
        files = current.files.all()
        for page in XMLPage.objects.filter(Q(file__in=files) | Q(draft_file__in=files)):
            publish_page(page, include_draft, summary)

        subfolders = current.folders.all()
        if not all_pages:
            subfolders = subfolders.exclude(pk__in=Menu.objects.filter(folder__in=subfolders).values('folder'))
        folders.extend(subfolders)

    return summary


def publish_page(page, include_draft, summary):
    use_draft = include_draft and page.draft_file is not None
    if not use_draft and page.file is None:
        summary['skipped'] += 1
        return

    try:
        success, message = page.publish(republish=not use_draft)
    except Exception as e:
        logger.exception('Publishing page %s failed', page.pk)
        success, message = False, str(e)
    else:
        if not success:
            logger.error('Publishing page %s failed: %s', page.pk, message)

    if success:
        summary['published'] += 1
    else:
        summary['failed'].append({'id': page.pk, 'title': page.title, 'message': message})
