import os

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from generator.constants import CACHE_PREVIEW_TIMEOUT
from generator.models import XMLPage
from generator.permissions.page import IsNodeOrPageMaintainer
from generator.utils.images import copy_legacy_images
from generator.utils.transpiler import generate_html


class PreviewDraftPageView(APIView):
    """
    Class View to preview a draft page

    """

    http_method_names = [
        'get',
    ]
    permission_classes = (IsAuthenticated, IsNodeOrPageMaintainer)

    def get(self, request, format=None):
        """
        GET request params

        data = {
            "xml_page_pk": pk of the XMLPage object,

        }
        """

        xml_page_pk = request.query_params.get('xml_page_pk', None)

        try:
            xml_page_obj = XMLPage.objects.get(pk=int(xml_page_pk))
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)
        except ValueError as ve:
            return Response({'error': f'{ve}'}, status.HTTP_404_NOT_FOUND)
        except AttributeError as ae:
            return Response({'error': f'{ae}'}, status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, xml_page_obj)
        html_content = ''

        input_xml_path = ''
        if xml_page_obj.draft_file is not None:
            input_xml_path = xml_page_obj.draft_file.path
        elif xml_page_obj.file is not None:
            input_xml_path = xml_page_obj.file.path

        if input_xml_path == '':
            return Response({'msg': 'The page hasnt been edited yet!'}, status=status.HTTP_204_NO_CONTENT)

        cache_key = f'preview:{xml_page_obj.pk}:{os.stat(input_xml_path).st_mtime_ns}'
        html_content = cache.get(cache_key)

        if html_content is None:
            try:
                html_content = generate_html(input_xml_path, write_stdout=True)
            except Exception as e:
                return Response({'msg': str(e)}, status=status.HTTP_400_BAD_REQUEST)
            cache.set(cache_key, html_content, CACHE_PREVIEW_TIMEOUT)

        copy_legacy_images(input_xml_path, settings.PREVIEW_IMAGE_PATH)
        return HttpResponse(html_content, content_type='text/html')
