from rest_framework import serializers

from chakra_backend.settings import IITR_BASE_WEBSITE
from filemanager.models import File


class FileSerializer(serializers.ModelSerializer):
    """
    Serializer for File object
    """

    link = serializers.SerializerMethodField()

    def get_link(self, obj):
        if not obj.folder.is_website_uploadable:
            path = obj.relative_path
            path = path.removeprefix('HTML')
            return f'{IITR_BASE_WEBSITE}{path}'
        return None

    class Meta:
        model = File
        exclude = ['upload']
