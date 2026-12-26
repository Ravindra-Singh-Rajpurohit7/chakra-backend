from rest_framework import serializers

from filemanager.models import Folder
from filemanager.serializers.file import FileSerializer
from filemanager.utils.sanitize_filename import sanitize


class SubFolderSerializer(serializers.ModelSerializer):
    class Meta:
        model = Folder
        exclude = ['path_cache']


class FolderSerializer(serializers.ModelSerializer):
    """
    Serializer for Folder object
    """

    files = FileSerializer(many=True, read_only=True)
    folders = SubFolderSerializer(read_only=True, many=True)

    def validate_folder_name(self, value):
        value = sanitize(value)
        return value

    class Meta:
        model = Folder
        exclude = ['path_cache']
        read_only_fields = ['is_website_uploadable']


class RootFolderSerializer(serializers.ModelSerializer):
    path = serializers.SerializerMethodField()

    class Meta:
        model = Folder
        exclude = ['path_cache']

    # this is done for get_all_folders view in permission.py
    def get_path(self, obj):
        return obj.relative_path.removeprefix('XML/')
