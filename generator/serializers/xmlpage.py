from rest_framework import serializers

from chakra_backend.settings import IITR_BASE_WEBSITE
from generator.models import XMLPage


class XMLPageSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(read_only=True)
    title = serializers.CharField()
    status = serializers.SerializerMethodField()
    can_duplicate = serializers.SerializerMethodField()
    link = serializers.SerializerMethodField()
    parent_folder_id = serializers.SerializerMethodField(read_only=True)

    def get_status(self, obj):
        return 'draft' if obj.draft_file is not None else 'published'

    def get_can_duplicate(self, obj):
        request = self.context.get('request', None)
        if request is not None:
            user = request.user
            if user.is_chakra_admin is True:
                return True
            node_maintainers = obj.get_node_maintainers_permissions.values_list('user', flat=True)
            if user.id in node_maintainers:
                return True
        return False

    def get_link(self, obj):
        if obj.file:
            page_path = obj.file.relative_path
            page_path = page_path.replace('.xml', '.html')
            page_path = page_path.removeprefix('XML')
            link = f'{IITR_BASE_WEBSITE}{page_path}'
            return link

        return None

    def get_parent_folder_id(self, obj):
        if obj.get_folder is not None:
            return obj.get_folder.id

    class Meta:
        """
        Meta class to specify what fields of the specified model needs to be sent in serialized data
        """

        model = XMLPage
        fields = ['id', 'title', 'status', 'can_duplicate', 'link', 'parent_folder_id']
