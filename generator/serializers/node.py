from django.db.models import Q
from rest_framework import serializers

from filemanager.models import Folder
from generator.models.page import XMLPage
from generator.serializers.xmlpage import XMLPageSerializer


def share_folder(page, folder):
    """Point the page's files at one folder instance, so its ancestor chain is fetched once per node."""
    for file in (page.file, page.draft_file):
        if file is not None and file.folder_id == folder.pk:
            file.folder = folder


class SubNodeFolderSerializer(serializers.ModelSerializer):
    class Meta:
        model = Folder
        fields = ['id', 'folder_name']


class NodeSerializer(serializers.ModelSerializer):
    """ """

    pages = serializers.SerializerMethodField()
    folders = serializers.SerializerMethodField()

    def get_folders(self, obj):
        request = self.context.get('request', None)
        children = obj.folders.all()
        if request.user.is_chakra_admin is not True:
            permitted_nodes = set()
            for node in children:
                if request.user.id in node.maintainers.values_list('user', flat=True):
                    permitted_nodes.add(node)
        else:
            permitted_nodes = children
        serializers = SubNodeFolderSerializer(permitted_nodes, many=True, context=self.context)
        return serializers.data

    def get_pages(self, obj):
        request = self.context.get('request', None)
        pages = XMLPage.objects.filter(Q(file__folder=obj) | Q(draft_file__folder=obj)).select_related(
            'file', 'draft_file'
        )
        for page in pages:
            share_folder(page, obj)
        if request.user.is_chakra_admin is not True:
            permitted_pages = set()
            for page in pages:
                if request.user.id in page.maintainers.values_list('user', flat=True):
                    permitted_pages.add(page)
        else:
            permitted_pages = pages
        serializers = XMLPageSerializer(permitted_pages, many=True, context=self.context)

        return serializers.data

    class Meta:
        model = Folder
        exclude = ['path_cache']
