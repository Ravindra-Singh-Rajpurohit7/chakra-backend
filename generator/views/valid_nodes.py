from django.contrib.contenttypes.models import ContentType
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from chakra_auth.constants import NODE_MAINTAINER


class ValidNodesApiView(APIView):
    permission_classes = [IsAuthenticated]

    def get_folders(self, parent, subfolders: set):
        subfolders.add((parent.folder_name, parent.id))

        for folder in parent.folders.all():
            subfolders.add((folder.folder_name, folder.id))

            for child in folder.folders.all():
                self.get_folders(child, subfolders)

    def get(self, request):
        """
        Returns the available Parent Nodes corresponding to a special node.
        Returns empty corresponding to a special node if the user is not a
        NODE MAINTAINER in any of the parent nodes lying within it.

        {
            special_node1: [parent_node1, parent_node2 ...],
            special_node2: [parent_node1, parent_node2 ...],
            .
            .
            special_nodeN: [parent_node1, parent_node2 ...]
        }
        """
        usr_prms = request.user.user_perms.all()
        node_dict = {}
        ctype = ContentType.objects.get(model='folder')
        for perm in usr_prms:
            if perm.content_type != ctype:
                continue

            if perm.role == NODE_MAINTAINER:
                curr_folder = perm.folders.get()
                parent_subfolders = set()
                while curr_folder.parent.parent is not None:
                    curr_folder = curr_folder.parent
                self.get_folders(perm.folders.get(), parent_subfolders)
                # Two nodes under one top-level node share a list: add to it.
                node_dict.setdefault(curr_folder.folder_name, set()).update(parent_subfolders)

        for key in node_dict.keys():
            lt = []
            for item in sorted(node_dict[key]):
                parent_node_dict = {'id': item[1], 'name': item[0]}
                lt.append(parent_node_dict)
            node_dict[key] = lt

        return Response(node_dict, status.HTTP_200_OK)
