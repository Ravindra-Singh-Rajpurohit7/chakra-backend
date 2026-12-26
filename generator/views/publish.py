from celery.result import AsyncResult
from django.core.cache import cache
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from chakra_auth.constants import (
    PUBLISHED,
)
from chakra_auth.throttles import LimitBeforePermissionMixin
from filemanager.models import Folder
from generator.constants import CACHE_PUBLISH_ALL_TIMEOUT
from generator.models import EditLog, XMLPage
from generator.permissions.page import IsNodeMaintainer, IsNodeOrPageMaintainer
from generator.permissions.publish import FacultyProfilePermission
from generator.serializers import XMLPageSerializer
from generator.tasks import publish_for_a_folder
from generator.utils.get_faculty_details import get_faculty_details
from generator.utils.publish_folder import publish_result_key


class PublishPageView(APIView):
    """
    Class View to publish a page

    """

    http_method_names = [
        'post',
    ]
    permission_classes = (IsAuthenticated, IsNodeOrPageMaintainer)

    def post(self, request):
        """
        POST request body

        data = {
            "xml_page_pk": pk of the XMLPage object,
        }
        """

        xml_page_pk = request.data.get('xml_page_pk', None)
        request.data.get('page_data', None)

        try:
            xml_page_obj = XMLPage.objects.get(pk=int(xml_page_pk))
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, xml_page_obj)

        published, message = xml_page_obj.publish(republish=False)

        if (published, message) == (False, "Draft doesn't exist"):
            published, message = xml_page_obj.publish()

        res_status = status.HTTP_200_OK

        if published is False:
            res_status = status.HTTP_400_BAD_REQUEST

        EditLog.objects.create(user=request.user, page=xml_page_obj, action=PUBLISHED)

        return Response({'msg': message}, status=res_status)


class PublishFacultyProfileView(LimitBeforePermissionMixin, APIView):
    """
    This APIView is for fac_app and chakra interaction to publish faculty profiles
    """

    permission_classes = [FacultyProfilePermission]
    throttle_scope = 'shared_token'
    http_method_name = ['post']

    def post(self, request):
        """
        This method accepts employee_id and dept_name in order to publish
        the page from fac_app on channeli
        """

        emp_id = request.data.get('employee_id', None)
        dept = request.data.get('dept', None)

        (fac_prof_xml, republish, error, response) = get_faculty_details(dept=dept, emp_id=emp_id)
        if error:
            return response

        success, msg = fac_prof_xml.publish(republish=republish)
        if success:
            return Response(
                status=status.HTTP_200_OK, data={'url': XMLPageSerializer(fac_prof_xml).data.get('link', None)}
            )
        else:
            return Response(status=status.HTTP_400_BAD_REQUEST, data=msg)


class PublishAllPageView(APIView):
    """
    API View to publish all pages
    Corresponds to the masspublish command
    """

    http_method_names = [
        'post',
    ]
    permission_classes = (IsAuthenticated, IsNodeMaintainer)

    def post(self, request):
        """
        POST request body

        data = {

            "folder_pk" : pk of the folder which needs to be published
            "include_draft": boolean to publish draft too
            "all": boolean to also publish subfolders that have their own Menu (default true)

        }
        """

        folder_pk = request.data.get('folder_pk', None)
        all_pages = request.data.get('all', True)
        include_draft = request.data.get('include_draft', False)

        try:
            folder_obj = Folder.objects.get(pk=folder_pk)
        except Folder.DoesNotExist:
            return Response({'msg': 'Foldr does not exist'}, status=status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, folder_obj)
        cache.delete(publish_result_key(folder_obj.pk))
        task = publish_for_a_folder.delay(folder_pk=folder_obj.pk, all_pages=all_pages, include_draft=include_draft)
        cache.set(str(folder_pk), task.id, CACHE_PUBLISH_ALL_TIMEOUT)

        return Response({'msg': 'Publishing folder in progress'}, status=status.HTTP_200_OK)


class PollStateAPIView(APIView):
    """
    State of the last publish of a folder: PENDING, SUCCESS or FAILURE.
    A finished publish also has the counts and the pages that failed.
    """

    http_method_names = [
        'get',
    ]
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        folder_id = request.GET.get('folder_id')
        if not folder_id:
            return Response({'msg': 'No folder_id in parametrs'}, status=status.HTTP_400_BAD_REQUEST)

        task_id = cache.get(str(folder_id))
        if task_id:
            task = AsyncResult(task_id)
            if not task.ready():
                return Response({'msg': 'PENDING'}, status=status.HTTP_200_OK)
            if not task.successful():
                return Response({'msg': 'FAILURE'}, status=status.HTTP_200_OK)
            summary = task.result
        else:
            summary = cache.get(publish_result_key(folder_id))

        # Hindi conversions share these cache keys and have no summary
        if not isinstance(summary, dict):
            return Response({'msg': 'SUCCESS'}, status=status.HTTP_200_OK)

        failed = [{'id': page['id'], 'title': page['title']} for page in summary['failed']]
        return Response(
            {
                'msg': 'FAILURE' if failed else 'SUCCESS',
                'published': summary['published'],
                'skipped': summary['skipped'],
                'failed': len(failed),
                'failed_pages': failed,
            },
            status=status.HTTP_200_OK,
        )
