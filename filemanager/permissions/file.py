import os

from rest_framework import permissions

from chakra_auth.constants import JOSH_USER
from filemanager.constants import (
    CSV,
    DOCX,
    DOCX_MIME,
    MKV,
    MKV_MIME,
    MP4,
    MP4_MIME,
    PDF,
    PDF_MIME,
    WEBSITE_UPLOADABLE_FILES,
    XLSX,
    ZIP,
    ZIP_MIME,
)
from filemanager.models.file import File
from filemanager.utils.check_mime_type import (
    has_mime_type,
    is_csv_file,
    is_xlsx_file,
)


class HasFileOwnerPermission(permissions.IsAuthenticated):
    def has_object_permission(self, request, view, obj):
        """
        Checks if the user is the owner of the file
        """

        user = request.user
        if user is None:
            return False
        if user.is_chakra_admin:
            return True
        persons = obj.permissions.filter(role=JOSH_USER).values_list('user', flat=True).distinct()
        if user.id in persons:
            return True
        folder = obj.folder
        return folder.ancestors().filter(permissions__role=JOSH_USER, permissions__user=user).exists()


class HasFileUploadPermission(permissions.IsAuthenticated):
    def has_object_permission(self, request, view, file, folder):
        """
        Checks if the file is uploadable or not in given folder
        """
        if folder.is_website_uploadable:
            return True
        if isinstance(file, File):
            file_name = file.file_name
        else:
            file_name = file.get('file_name')
        extension = os.path.splitext(file_name)[-1]
        print(extension)
        if extension not in WEBSITE_UPLOADABLE_FILES:
            return False
        if extension == PDF:
            return has_mime_type(file, PDF_MIME)
        if extension == CSV:
            return is_csv_file(file)
        if extension == XLSX:
            return is_xlsx_file(file)
        if extension == DOCX:
            return has_mime_type(file, DOCX_MIME)
        if extension == MP4:
            return has_mime_type(file, MP4_MIME)
        if extension == MKV:
            return has_mime_type(file, MKV_MIME)
        if extension == ZIP:
            return has_mime_type(file, ZIP_MIME)
        return False
