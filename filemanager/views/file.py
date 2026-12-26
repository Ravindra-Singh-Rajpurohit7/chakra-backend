import os
import shutil
import zipfile
from pathlib import PurePosixPath

from django.http import FileResponse, HttpResponse
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from chakra_auth.constants import JOSH_USER
from chakra_backend.settings import PERSONAL_ROOT
from filemanager.constants import STATIC_ARCHIVE_FILES, ZIP_MIME
from filemanager.models import File, Folder, network_storage
from filemanager.permissions.file import HasFileOwnerPermission, HasFileUploadPermission
from filemanager.permissions.folder import HasFolderOwnerPermission
from filemanager.serializers import FileSerializer
from filemanager.utils.check_mime_type import has_mime_type
from filemanager.utils.check_permission import check_permission
from filemanager.utils.copy_folder import shift_single_folder
from filemanager.utils.file import create_file
from filemanager.utils.request_params import BAD_DESTINATION, NO_NEW_NAME, read_destination, read_new_name
from filemanager.utils.sanitize_filename import sanitize


def _get_safe_zip_top_level_entries(zip_ref):
    top_level_entries = set()

    for member_name in zip_ref.namelist():
        parts = []
        for part in PurePosixPath(member_name).parts:
            if part in ('', '.', '..'):
                continue
            parts.append(part)

        if parts:
            top_level_entries.add(parts[0])

    return list(top_level_entries)


def _get_safe_zip_member_path(directory_path, member_name):
    member_path = PurePosixPath(member_name)
    if member_path.is_absolute():
        return None

    normalized_parts = []
    for part in member_path.parts:
        if part in ('', '.'):
            continue
        if part == '..':
            return None
        if part.endswith(':'):
            return None
        normalized_parts.append(part)

    if not normalized_parts:
        return None

    path = os.path.normpath(os.path.join(directory_path, *normalized_parts))
    if os.path.commonpath([directory_path, path]) != directory_path:
        return None

    return path


def _suffix(name):
    return os.path.splitext(name)[1].lower()


def _zip_fits_static_folder(zip_ref):
    return all(member.is_dir() or _suffix(member.filename) in STATIC_ARCHIVE_FILES for member in zip_ref.infolist())


def _extract_safe_zip_member(zip_ref, member, directory_path):
    path = _get_safe_zip_member_path(directory_path, member.filename)
    if path is None:
        return None

    if member.is_dir():
        os.makedirs(path, exist_ok=True)
    else:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with zip_ref.open(member, 'r') as source, open(path, 'wb') as target:
            shutil.copyfileobj(source, target)

    return path


class FileView(
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """
    This view allows a user to upload, edit and delete a file
    """

    serializer_class = FileSerializer
    parser_classes = (FormParser, MultiPartParser, JSONParser)

    permission_classes_by_action = {
        'default': [IsAuthenticated],
        'retrieve': [HasFileOwnerPermission],
        'create': [HasFolderOwnerPermission],
        'copy': [HasFileOwnerPermission],
        'move': [HasFileOwnerPermission],
        'rename': [HasFileOwnerPermission],
        'destroy': [HasFileOwnerPermission],
        'download': [HasFileOwnerPermission],
        'update_content': [HasFileOwnerPermission],
        'get_root_files': [IsAuthenticated],
        'zip': [HasFolderOwnerPermission],
        'update': [HasFileOwnerPermission],
        'partial_update': [HasFileOwnerPermission],
    }

    def get_permissions(self):
        try:
            return [permission() for permission in self.permission_classes_by_action[self.action]]
        except KeyError:
            return [permission() for permission in self.permission_classes_by_action['default']]

    def get_queryset(self):
        queryset = File.objects.all()
        return queryset

    def create(self, request):
        data = request.data
        try:
            folder = Folder.objects.get(pk=int(data.get('folder')))
            parent_folder = folder
        except Folder.DoesNotExist:
            return HttpResponse('parent folder doesnot found', status=status.HTTP_400_BAD_REQUEST)
        self.check_object_permissions(self.request, parent_folder)
        check_permission(self.request, self, HasFileUploadPermission, data, parent_folder)
        file_name = data.get('file_name')
        file_name = sanitize(file_name)
        path = os.path.join(parent_folder.get_path(), file_name)
        if not network_storage.exists(path):
            new_file = File.objects.create(
                upload=data.get('upload'),
                file_name=file_name,
                folder=parent_folder,
            )
            serializer = self.get_serializer(new_file)
            headers = self.get_success_headers(serializer.data)
            return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)
        else:
            return HttpResponse('a file with same name already exists', status=status.HTTP_400_BAD_REQUEST)

    @action(methods=['post'], detail=False, url_name='zip', url_path='zip')
    def zip(self, request):
        from filemanager.utils.temp_manager import chakra_temp_directory

        data = request.data
        try:
            folder = Folder.objects.get(pk=int(data.get('folder')))
            parent_folder = folder
        except Folder.DoesNotExist:
            return HttpResponse('parent folder doesnot found', status=status.HTTP_400_BAD_REQUEST)
        self.check_object_permissions(self.request, parent_folder)
        check_permission(self.request, self, HasFileUploadPermission, data, parent_folder)
        if not has_mime_type(data, ZIP_MIME):
            return HttpResponse('only Zip files allowed', status=status.HTTP_400_BAD_REQUEST)
        file = data.get('upload')
        file_path = file.temporary_file_path()
        with chakra_temp_directory() as directory_path:
            with zipfile.ZipFile(file_path, 'r') as zip_ref:
                if not parent_folder.is_website_uploadable and not _zip_fits_static_folder(zip_ref):
                    return HttpResponse('zip contains a file type not allowed here', status=status.HTTP_400_BAD_REQUEST)
                contents = _get_safe_zip_top_level_entries(zip_ref)
                safe_roots = set(contents)
                for member in zip_ref.infolist():
                    path = _get_safe_zip_member_path(directory_path, member.filename)
                    if path is None:
                        return HttpResponse('unsafe zip entry detected', status=status.HTTP_400_BAD_REQUEST)

                    normalized_parts = PurePosixPath(member.filename).parts
                    if not normalized_parts or normalized_parts[0] not in safe_roots:
                        continue
                    _extract_safe_zip_member(zip_ref, member, directory_path)
            for content in contents:
                path = os.path.normpath(os.path.join(directory_path, content))
                if os.path.commonpath([directory_path, path]) != directory_path:
                    continue
                content = sanitize(content)
                final_destination = os.path.join(parent_folder.path, content)
                if os.path.isdir(path) and not os.path.exists(final_destination):
                    shift_single_folder(path, parent_folder.relative_path, parent_folder.is_website_uploadable)
                elif os.path.isfile(path) and not os.path.exists(final_destination):
                    create_file(parent_folder, content)
                    shutil.copy(path, os.path.join(parent_folder.path, content))
        return HttpResponse('Created', status=status.HTTP_200_OK)

    @action(methods=['post'], detail=True, url_name='copy_file', url_path='copy_file')
    def copy(self, request, pk):
        destination_id = read_destination(request)
        if destination_id is None:
            return HttpResponse(BAD_DESTINATION, status=status.HTTP_400_BAD_REQUEST)
        try:
            file = File.objects.get(pk=pk)
        except File.DoesNotExist:
            return HttpResponse('file doesnot found', status=status.HTTP_400_BAD_REQUEST)
        self.check_object_permissions(self.request, file)
        try:
            folder = Folder.objects.get(pk=destination_id)
        except Folder.DoesNotExist:
            return HttpResponse('destination folder doesnot found', status=status.HTTP_400_BAD_REQUEST)
        check_permission(self.request, self, HasFolderOwnerPermission, folder)
        check_permission(self.request, self, HasFileUploadPermission, file, folder)
        folder_path = folder.get_path()
        file_name = file.file_name
        initial_destination_path = os.path.join(PERSONAL_ROOT, file.path)
        final_destination_path = os.path.join(PERSONAL_ROOT, folder_path, file_name)
        if not network_storage.exists(final_destination_path):
            shutil.copy(initial_destination_path, final_destination_path)
            new_file = create_file(folder, file_name)
            serializer = self.get_serializer(new_file)
            return Response(serializer.data, status=status.HTTP_200_OK)
        else:
            return HttpResponse('a file with same name already exists', status=status.HTTP_400_BAD_REQUEST)

    @action(methods=['post'], detail=True, url_name='move_file', url_path='move_file')
    def move(self, request, pk):
        destination_id = read_destination(request)
        if destination_id is None:
            return HttpResponse(BAD_DESTINATION, status=status.HTTP_400_BAD_REQUEST)
        try:
            file = File.objects.get(pk=pk)
        except File.DoesNotExist:
            return HttpResponse('file doesnot found', status=status.HTTP_400_BAD_REQUEST)
        self.check_object_permissions(request, file)
        try:
            destination = Folder.objects.get(pk=destination_id)
        except Folder.DoesNotExist:
            return HttpResponse('destination folder doesnot found', status=status.HTTP_400_BAD_REQUEST)
        check_permission(self.request, self, HasFileUploadPermission, file, destination)
        check_permission(self.request, self, HasFolderOwnerPermission, destination)
        folder_path = destination.get_path()
        file_name = file.file_name
        initial_destination_path = file.path
        final_destination_path = os.path.join(PERSONAL_ROOT, folder_path, file_name)
        upload_name = os.path.join(folder_path, file_name)
        if not os.path.exists(final_destination_path):
            os.rename(initial_destination_path, final_destination_path)
            file.folder = destination
            file.upload.name = str(upload_name)
            file.save(overide=True)
            serializer = self.get_serializer(file)
            return Response(serializer.data, status=status.HTTP_200_OK)
        else:
            return HttpResponse('a file with same name already exists', status=status.HTTP_400_BAD_REQUEST)

    @action(methods=['post'], detail=True, url_name='rename_file', url_path='rename_file')
    def rename(self, request, pk):
        new_name = read_new_name(request)
        if new_name is None:
            return HttpResponse(NO_NEW_NAME, status=status.HTTP_400_BAD_REQUEST)
        try:
            file = File.objects.get(pk=pk)
        except File.DoesNotExist:
            return HttpResponse('File doesnot found', status=status.HTTP_400_BAD_REQUEST)
        self.check_object_permissions(request, file)
        new_name = sanitize(new_name)
        old_name = file.file_name
        if old_name and new_name and old_name != new_name:
            if not file.folder.is_website_uploadable and _suffix(new_name) != _suffix(old_name):
                return HttpResponse('File type cannot be changed here', status=status.HTTP_400_BAD_REQUEST)
            folder_path = str(file.folder.get_path())
            updated_filename = new_name
            initial_destination = file.path
            final_destination = os.path.join(
                PERSONAL_ROOT,
                folder_path,
                updated_filename,
            )
            upload_name = os.path.join(folder_path, updated_filename)
            if not os.path.exists(final_destination):
                os.rename(initial_destination, final_destination)
                file.upload.name = str(upload_name)
                file.file_name = new_name
                file.save(overide=True)
                serializer = self.get_serializer(file)
                return Response(serializer.data, status=status.HTTP_200_OK)
            else:
                return HttpResponse('a file with same name already exists', status=status.HTTP_400_BAD_REQUEST)
        else:
            return HttpResponse('No Change in file name!', status=status.HTTP_400_BAD_REQUEST)

    @action(methods=['get'], detail=True, url_name='download', url_path='download')
    def download(self, request, pk):
        try:
            file = File.objects.get(pk=pk)
        except File.DoesNotExist:
            return HttpResponse('file not found', status=status.HTTP_400_BAD_REQUEST)
        self.check_object_permissions(request, file)
        try:
            handle = open(file.path, 'rb')
        except FileNotFoundError:
            return HttpResponse('file is missing on the server', status=status.HTTP_404_NOT_FOUND)
        # FileResponse sends the file in pieces and quotes the name, as the folder download does.
        return FileResponse(handle, as_attachment=True, filename=file.file_name)

    @action(methods=['get'], detail=False, url_name='get_root_files', url_path='get_root_files')
    def get_root_files(self, request):
        person = self.request.user
        files = File.objects.filter(permissions__user=person, permissions__role=JOSH_USER)
        serializer = self.get_serializer(files, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(methods=['post'], detail=True, url_name='update_content', url_path='update_content')
    def update_content(self, request, pk):
        data = dict(request.data)
        new_content = data.get('new_content', None)
        if new_content is None:
            return HttpResponse('No content', status=status.HTTP_400_BAD_REQUEST)
        try:
            file = File.objects.get(pk=pk)
        except File.DoesNotExist:
            return HttpResponse('File not found', status=status.HTTP_400_BAD_REQUEST)
        self.check_object_permissions(request, file)
        f = open(file.path, 'w')
        f.write(new_content)
        f.close()
        return HttpResponse(status=status.HTTP_200_OK)
