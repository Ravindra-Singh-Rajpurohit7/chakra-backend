from rest_framework import permissions

from chakra_auth.constants import JOSH_USER
from filemanager.models.folder import Folder


class HasFolderOwnerPermission(permissions.IsAuthenticated):
    def has_object_permission(self, request, view, obj):
        """
        Checks if the user is the owner of the folder
        """

        user = request.user
        if user is None or obj is None:
            return False
        if user.is_chakra_admin:
            return True
        return obj.ancestors().filter(permissions__role=JOSH_USER, permissions__user=user).exists()


class HasFolderMoveCopyPermission(permissions.IsAuthenticated):
    def has_object_permission(self, request, view, source: Folder, destination: Folder):
        # normal folder should not be copied or moved into static folder
        if not destination.is_website_uploadable and source.is_website_uploadable:
            return False

        return not destination.ancestors().filter(pk=source.pk).exists()
