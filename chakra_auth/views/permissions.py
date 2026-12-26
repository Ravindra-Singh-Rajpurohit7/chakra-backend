from django.contrib.contenttypes.models import ContentType
from django.db.models import Exists, OuterRef, Q, Value
from django.db.models.functions import Concat
from django.db.models.lookups import StartsWith
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from chakra_auth.constants import JOSH_USER, NODE_MAINTAINER, PAGE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from chakra_auth.permissions import IsChakraAdmin
from chakra_auth.serializers import PermissionSerializer
from filemanager.models import Folder
from filemanager.serializers import RootFolderSerializer
from generator.constants import JOSH_USER_FOLDER, XML_FOLDER
from generator.models import XMLPage
from generator.serializers import XMLPageSerializer
from generator.utils.validnodes_config import VALID_CHILDREN


class UserPermissionsViewset(viewsets.ViewSet):
    """
    Class Viewsey to handle permissions related
    to node, page maintainer and josh users
    """

    permission_classes_by_action = {
        'create': [IsChakraAdmin],
        'list': [IsChakraAdmin],
        'destroy': [IsChakraAdmin],
        'get_pages': [IsChakraAdmin],
        'get_nodes': [IsChakraAdmin],
        'get_special_nodes': [IsChakraAdmin],
        'default': [IsAuthenticated],
    }

    def get_permissions(self):
        try:
            return [permission() for permission in self.permission_classes_by_action[self.action]]
        except KeyError:
            return [permission() for permission in self.permission_classes_by_action['default']]

    def list(self, request):
        """
        List the permissions objects

        params = {
            "role": "nod"|"jos"|"pag",
            "pk": Could be of Folder or XMLPage,
        }
        """

        role = request.GET.get('role', '')
        pk = request.GET.get('pk', None)
        if role not in [NODE_MAINTAINER, JOSH_USER, PAGE_MAINTAINER]:
            return Response({'error': 'Invalid role'}, status=status.HTTP_400_BAD_REQUEST)
        if pk is None:
            return Response({'error': 'Invalid pk'}, status=status.HTTP_400_BAD_REQUEST)

        if role == PAGE_MAINTAINER:
            ct_page = ContentType.objects.get_for_model(XMLPage)
            permissions = Permission.objects.filter(
                content_type=ct_page,
                object_id=pk,
                role=PAGE_MAINTAINER,
            )
            # Also send Node maintainers permissions for that page
            try:
                xml_page_obj = XMLPage.objects.get(pk=pk)
            except XMLPage.DoesNotExist:
                return Response({'msg': f'XMLPage with id {pk} does not exist'}, status=status.HTTP_404_NOT_FOUND)
            permissions = permissions.union(xml_page_obj.get_node_maintainers_permissions)

        else:
            # For Josh Users and Node Maintainers
            try:
                folder_obj = Folder.objects.get(pk=pk)
            except Folder.DoesNotExist:
                return Response({'msg': f'Folder with id {pk} does not exist'}, status=status.HTTP_404_NOT_FOUND)

            permissions = folder_obj.maintainers.filter(role=role)

        serializer = PermissionSerializer(permissions, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def create(self, request):
        """
        Create new user permission

        data = {
            "users_pk": [],
            "role": "nod"|"jos"|"pag",
            "pk": [Could be of Folder or XMLPage],
        }
        """

        users_pk = request.data.get('users_pk', [])
        role = request.data.get('role', '')
        pk = request.data.get('pk', [])
        if role not in [NODE_MAINTAINER, JOSH_USER, PAGE_MAINTAINER]:
            return Response({'error': 'Invalid role'}, status=status.HTTP_400_BAD_REQUEST)
        if not pk:
            return Response({'error': 'Empty pk'}, status=status.HTTP_400_BAD_REQUEST)
        chakra_users = []
        for _pk in users_pk:
            try:
                chakra_user_obj = ChakraUser.objects.get(pk=_pk)
            except ChakraUser.DoesNotExist:
                return Response({'msg': f'ChakraUser with id {_pk} does not exist'}, status=status.HTTP_404_NOT_FOUND)
            chakra_users.append(chakra_user_obj)

        if role == PAGE_MAINTAINER:
            if len(XMLPage.objects.filter(id__in=pk)) != len(pk):
                return Response({'msg': f'XMLPage for an id {pk} does not exist'}, status=status.HTTP_404_NOT_FOUND)
            ct = ContentType.objects.get_for_model(XMLPage)
        else:
            # For Josh Users and Node Maintainers
            if len(Folder.objects.filter(id__in=pk)) != len(pk):
                return Response({'msg': f'Folder with an id {pk} does not exist'}, status=status.HTTP_404_NOT_FOUND)
            ct = ContentType.objects.get_for_model(Folder)

        for entity_pk in pk:
            if role == PAGE_MAINTAINER:
                obj = XMLPage.objects.get(pk=entity_pk)
            else:
                obj = Folder.objects.get(pk=entity_pk)
            maintainers = obj.maintainers
            for chakra_user in chakra_users:
                if chakra_user not in maintainers:
                    Permission.objects.get_or_create(user=chakra_user, content_type=ct, object_id=entity_pk, role=role)

        return Response({'msg': 'Permissions created successfully'}, status=status.HTTP_201_CREATED)

    def destroy(self, request, pk=None):
        """
        Delete user permissions
        """
        try:
            permission = Permission.objects.get(pk=pk)
            permission.delete()
            return Response({'msg': 'Permissions deleted successfully'}, status=status.HTTP_200_OK)
        except Permission.DoesNotExist:
            return Response('Permission object does not exist', status=status.HTTP_404_NOT_FOUND)

    @action(methods=['get'], detail=True)
    def get_pages(self, request, pk):
        """
        Returns the list of pages from
        given parent node

        params = {
            "parent_node_pk": pk of parent node,
        }
        """

        try:
            parent_node = Folder.objects.get(pk=pk)
        except Folder.DoesNotExist:
            return Response({'msg': 'Parent node does not exist'}, status=status.HTTP_404_NOT_FOUND)
        xml_pages = XMLPage.objects.exclude(file=None).filter(file__folder=parent_node)
        xml_pages |= XMLPage.objects.exclude(draft_file=None).filter(draft_file__folder=parent_node)
        xml_pages = xml_pages.distinct()
        serializer = XMLPageSerializer(xml_pages, many=True)

        return Response(serializer.data)

    @action(methods=['get'], detail=False)
    def get_folders(self, request):
        """
        Returns list of ROOT folders that the user has permission for
        """

        user = request.user

        if user.is_chakra_admin:
            folders = Folder.objects.filter(parent__folder_name=XML_FOLDER)
        else:
            ct = ContentType.objects.get(model='folder')
            permissions = Permission.objects.filter(user=user, content_type=ct, role=NODE_MAINTAINER)

            folders = Folder.objects.none()
            for permission in permissions:
                folders |= permission.folders.all()
            ct = ContentType.objects.get(model='xmlpage', app_label='generator')
            permissions = Permission.objects.filter(user=user, content_type=ct, role=PAGE_MAINTAINER)
            for permission in permissions:
                # Permissions are generic FKs, so nothing cascades: the page may be gone, and a
                # page whose folder was deleted survives with file and draft_file both NULL.
                page = permission.xml_pages.first()
                folder = page.get_folder if page else None
                if folder is not None:
                    folders |= Folder.objects.filter(id=folder.id)
        folders.distinct()
        serializer = RootFolderSerializer(folders, many=True)
        return Response(serializer.data)

    @action(methods=['GET'], detail=False)
    def get_all_folders(self, request):
        """
        Returns list of all the folders(all descendents included) that the user has permission for
        """

        user = request.user
        if user.is_chakra_admin:
            folders = Folder.objects.filter(parent__folder_name=XML_FOLDER)
        else:
            folders = Folder.objects.filter(permissions__user=user, permissions__role=NODE_MAINTAINER)
        roots = folders.filter(
            Q(pk=OuterRef('pk')) | StartsWith(OuterRef('path_cache'), Concat('path_cache', Value('/')))
        )
        all_folders = Folder.objects.filter(Exists(roots))
        serializer = RootFolderSerializer(all_folders, many=True)
        return Response(serializer.data)

    @action(methods=['get'], detail=False)
    def get_nodes(self, request):
        """
        Returns the list of nodes from
        given special node

        params = {
            "parent_node_pk": pk of special node,
        }
        """

        parent_node_pk = request.query_params.get('parent_node_pk', None)
        if parent_node_pk is None:
            return Response({'msg': 'parent_node_pk is required'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            parent_node = Folder.objects.get(pk=parent_node_pk)
        except Folder.DoesNotExist:
            return Response({'msg': 'Parent node does not exist'}, status=status.HTTP_404_NOT_FOUND)

        nodes = Folder.objects.filter(parent=parent_node)
        serializer = RootFolderSerializer(nodes, many=True)

        return Response(serializer.data)

    @action(methods=['get'], detail=False)
    def get_josh_folders(self, request):
        """
        Returns the list of josh folders
        """

        user = request.user

        if user.is_chakra_admin:
            folders = Folder.objects.filter(Q(parent__folder_name=JOSH_USER_FOLDER) | Q(is_website_uploadable=False))
        else:
            ct = ContentType.objects.get(model='folder')
            permissions = Permission.objects.filter(user=user, content_type=ct, role=JOSH_USER)
            folders = Folder.objects.none()
            for permission in permissions:
                folders |= permission.folders.all()
            folders.distinct()
        serializer = RootFolderSerializer(folders, many=True)
        return Response(serializer.data)

    @action(methods=['get'], detail=False)
    def get_special_nodes(self, request):
        """
        Returns the list of special nodes
        """

        special_nodes = Folder.objects.filter(folder_name__in=VALID_CHILDREN.keys(), parent__folder_name=XML_FOLDER)
        serializer = RootFolderSerializer(special_nodes, many=True)

        return Response(serializer.data)
