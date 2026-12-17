# -*- coding: utf-8 -*-
import logging
from io import BytesIO, StringIO

from celery import chain, group
from django.db.models import Q
from django.http import HttpResponse
from openpyxl import load_workbook
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ParseError, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from analysis.query.run import annotate_transcript
from analysis.tasks import analyse_transcript_task
from analysis.utils import create_analysis_run
from annotations.reader import read_saf
from annotations.writers.querycounts import querycounts_to_xlsx
from annotations.writers.saf_chat import enrich_chat
from annotations.writers.saf_xlsx import SAFWriter
from convert.chat_writer import ChatWriter
from parse.parse_utils import parse_and_create
from parse.tasks import parse_transcript_task
from parse.views import CeleryTaskView

from .convert.convert import convert
from .models import (
    AnalysisRun,
    AssessmentMethod,
    Corpus,
    MethodCategory,
    Transcript,
    UploadFile,
)
from .permissions import IsAdminOrReadOnly, IsCorpusChildOwner, IsCorpusOwner
from .serializers import (
    AssessmentMethodSerializer,
    CorpusDetailsSerializer,
    CorpusListSerializer,
    MethodCategorySerializer,
    TranscriptDetailsSerializer,
    TranscriptListSerializer,
    UploadFileSerializer,
)

logger = logging.getLogger('sasta')

SPREADSHEET_MIMETYPE = (
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
)


def _xlsx_response(filename, content=None, workbook=None):
    if workbook is not None:
        response = HttpResponse(content_type=SPREADSHEET_MIMETYPE)
        workbook.save(response)
    else:
        response = HttpResponse(content, content_type=SPREADSHEET_MIMETYPE)
    response['Content-Disposition'] = f'attachment; filename={filename}'
    return response


def _text_response(filename, content):
    response = HttpResponse(content, content_type='text/plain')
    response['Content-Disposition'] = f'attachment; filename={filename}'
    return response


def _requested_method(request) -> AssessmentMethod:
    try:
        return AssessmentMethod.objects.get(pk=int(request.data.get('method')))
    except (TypeError, ValueError):
        raise ValidationError('Invalid method.')
    except AssessmentMethod.DoesNotExist:
        raise NotFound('Method not found.')


def _apply_stap_workaround(form, method):
    """Workaround for openpyxl corrupting STAP forms when copying existing xlsx files."""
    if method.category.name == 'STAP':
        new_target = BytesIO()
        wb = load_workbook(form)
        wb.save(new_target)
        new_target.seek(0)
        return new_target
    return form


class UploadFileViewSet(viewsets.ModelViewSet):
    queryset = UploadFile.objects.all()
    serializer_class = UploadFileSerializer
    permission_classes = (IsAuthenticated, IsCorpusChildOwner)

    def get_queryset(self):
        return self.queryset.filter(corpus__user=self.request.user)


class TranscriptViewSet(viewsets.ModelViewSet):
    queryset = Transcript.objects.all()
    permission_classes = (IsAuthenticated, IsCorpusChildOwner)

    def get_serializer_class(self):
        if self.action == 'list':
            return TranscriptListSerializer
        return TranscriptDetailsSerializer

    def get_queryset(self):
        if self.request.user.is_superuser:
            return self.queryset.all()
        return self.queryset.filter(corpus__user=self.request.user)

    @action(detail=True, methods=['POST'], name='Score transcript')
    def query(self, request, *args, **kwargs):
        transcript = self.get_object()
        method = _requested_method(request)

        allresults = annotate_transcript(transcript, method)
        spreadsheet = querycounts_to_xlsx(allresults, method)

        return _xlsx_response('matches_output.xlsx', workbook=spreadsheet)

    @action(detail=True, methods=['POST'], name='Annotate')
    def annotate(self, request, *args, **kwargs):
        # Retrieve objects
        transcript = self.get_object()
        method = _requested_method(request)

        # Perform the actual querying
        allresults = annotate_transcript(transcript, method)

        # Always create an XLSX file for AnalysisRun purposes
        writer = SAFWriter(method.to_sastadev(), allresults)
        spreadsheet = writer.workbook
        create_analysis_run(transcript, method, spreadsheet)

        # Adapt output to requested format
        output_format = request.data.get('format', 'xlsx')

        if output_format == 'xlsx':
            return _xlsx_response('saf_output.xlsx', workbook=spreadsheet)

        if output_format == 'cha':
            enriched_chat = enrich_chat(transcript, allresults, method)
            chat_buffer = StringIO()
            ChatWriter(enriched_chat).write(chat_buffer)
            return _text_response('annotated.cha', chat_buffer.getvalue())

        return Response(
            f'Unsupported format: {output_format}',
            status=status.HTTP_400_BAD_REQUEST,
        )

    @action(detail=True, methods=['POST'], name='Annotate (async)')
    def analyse_async(self, request, *args, **kwargs):
        # Retrieve objects
        transcript = self.get_object()
        transcript_id = transcript.pk
        method = _requested_method(request)

        latest_run = transcript.latest_run
        if (
            latest_run
            and latest_run.is_manual_correction
            and latest_run.annotation_file
        ):
            existing_annotations = latest_run.annotation_file.path
        else:
            existing_annotations = None

        # create an AnalysisRun without annotations file to attach the task id to
        run = AnalysisRun.objects.create(
            transcript=transcript, method=method, is_manual_correction=False
        )

        # create the async task
        task = analyse_transcript_task.s(
            transcript_id, method.pk, run.pk, existing_annotations
        ).delay()
        run.task_id = task.id
        run.save(update_fields=['task_id'])

        # return task_id
        return Response(task.id)

    @action(
        detail=True,
        methods=['GET'],
        name='Download latest annotation',
        url_path='annotations/latest',
    )
    def latest_annotations(self, request, *args, **kwargs):
        obj = self.get_object()
        try:
            run = AnalysisRun.objects.filter(
                transcript=obj, annotation_file__isnull=False
            ).latest()
        except AnalysisRun.DoesNotExist:
            return Response(
                'No downloadable annotations file is available yet.',
                status=status.HTTP_404_NOT_FOUND,
            )

        filename = run.annotation_file.name.split('/')[-1]
        return _xlsx_response(filename, content=run.annotation_file)

    @action(
        detail=True,
        methods=['GET'],
        name='Reset annotations',
        url_path='annotations/reset',
    )
    def reset_annotations(self, request, *args, **kwargs):
        obj = self.get_object()
        all_runs = AnalysisRun.objects.filter(transcript=obj)
        all_runs.delete()
        return Response('Success', status.HTTP_200_OK)

    @action(
        detail=True,
        methods=['POST'],
        name='Upload annotations',
        url_path='annotations/upload',
    )
    def upload_annotations(self, request, *args, **kwargs):
        obj = self.get_object()
        try:
            latest_run = AnalysisRun.objects.filter(transcript=obj).latest()
        except AnalysisRun.DoesNotExist:
            return Response(
                {'detail': 'No previous annotations found for this transcript. Run regular annotating at least once before providing corrected input.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            sastadev_method = latest_run.method.to_sastadev()
        except Exception as e:
            logger.exception(e)
            return Response(
                {'detail': f'The method used for the existing annotations ({latest_run.method.name}) is not compatible with this version of SASTA. Annotate the transcript again and base your corrections on the new annotation file.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        uploaded_file = request.FILES.get('content')
        if uploaded_file is None:
            return Response('No file provided.', status.HTTP_400_BAD_REQUEST)
        file = uploaded_file.file

        new_run = create_analysis_run(obj, latest_run.method, file, is_manual=True)

        try:
            read_saf(new_run.annotation_file.path, sastadev_method)
            # create the async task to analyse the new annotations and update the AnalysisRun
        except Exception as e:
            new_run.delete()
            logger.exception(e)
            return Response(str(e), status.HTTP_400_BAD_REQUEST)

        return Response('Corrections uploaded', status.HTTP_200_OK)

    @action(detail=True, methods=['POST'], name='Generate form')
    def generateform(self, request, *args, **kwargs):
        # Retrieve objects
        transcript = self.get_object()
        method = _requested_method(request)

        # Find the form function for this method
        form_func = method.category.get_form_function()
        if not form_func:
            raise ParseError(detail='No form definition for this method.')

        allresults = annotate_transcript(transcript, method)

        form = form_func(allresults, None, in_memory=True)
        form.seek(0)
        content = _apply_stap_workaround(form, method)
        filename = f'{transcript.name}_{method.category.name}_form.xlsx'

        return _xlsx_response(filename, content=content)

    @action(detail=True, methods=['GET'], name='convert')
    def convert(self, request, *args, **kwargs):
        transcript = self.get_object()
        if transcript.status == Transcript.CONVERTED:
            return Response(self.get_serializer(transcript).data)
        result = convert(transcript)
        if result:
            return Response(self.get_serializer(result).data)
        return Response(None, status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['GET'], name='parse')
    def parse(self, request, *args, **kwargs):
        transcript = self.get_object()
        if transcript.status in (Transcript.CONVERTED, Transcript.PARSING_FAILED):
            result = parse_and_create(transcript)
            if result:
                return Response(self.get_serializer(result).data)
        if transcript.status == Transcript.PARSED:
            return Response(self.get_serializer(transcript).data)

        return Response(None, status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['GET'], name='parse_async')
    def parse_async(self, request, *args, **kwargs):
        transcript = self.get_object()
        if not transcript.parseable():
            return Response('Transcript not parseable', status.HTTP_400_BAD_REQUEST)

        task = parse_transcript_task.s(transcript.id).delay()
        if not task:
            return Response('Failed to create task', status.HTTP_400_BAD_REQUEST)
        return Response(task.id)

    @action(
        detail=True,
        methods=['POST'],
        name='results',
        url_name='results',
        url_path='results',
    )
    def get_results(self, request, *args, **kwargs):
        """Use existing AnalysisRun to get results for a transcript and method, without re-running sastacore"""
        transcript = self.get_object()
        try:
            run = AnalysisRun.objects.filter(transcript=transcript).latest()
        except AnalysisRun.DoesNotExist:
            return Response(
                'No analysis results are available yet.',
                status=status.HTTP_404_NOT_FOUND,
            )
        method = run.method

        output_format = request.data.get('format', 'xlsx')

        if output_format == 'xlsx':
            if not run.annotation_file:
                return Response(
                    'Analysis results are not available yet for format: xlsx.',
                    status=status.HTTP_400_BAD_REQUEST,
                )
            filename = run.annotation_file.name.split('/')[-1]
            return _xlsx_response(filename, content=run.annotation_file)

        if output_format == 'cha':
            if not run.annotated_chat_file:
                return Response(
                    'Analysis results are not available yet for format: cha.',
                    status=status.HTTP_400_BAD_REQUEST,
                )
            filename = f'{transcript.name}_{method.category.name}_annotated.cha'
            return _text_response(filename, run.annotated_chat_file)

        if output_format == 'form':
            if not run.form_file:
                return Response(
                    'Analysis results are not available yet for format: form.',
                    status=status.HTTP_400_BAD_REQUEST,
                )
            filename = f'{transcript.name}_{method.category.name}_form.xlsx'
            return _xlsx_response(filename, content=run.form_file)

        if output_format == 'report':
            if not run.report_file:
                return Response(
                    'Analysis results are not available yet for format: report.',
                    status=status.HTTP_400_BAD_REQUEST,
                )
            filename = f'{transcript.name}_{method.category.name}_toelichting.txt'
            return _text_response(filename, run.report_file)

        return Response(
            f'Unsupported format: {output_format}',
            status=status.HTTP_400_BAD_REQUEST,
        )


class CorpusViewSet(viewsets.ModelViewSet):
    queryset = Corpus.objects.all()
    permission_classes = (IsAuthenticated, IsCorpusOwner)

    def get_serializer_class(self):
        if self.action == 'list':
            return CorpusListSerializer
        return CorpusDetailsSerializer

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    def get_queryset(self):
        if self.request.user.is_superuser:
            return self.queryset.all()
        return self.queryset.filter(user=self.request.user)

    @action(detail=True, methods=['GET'], name='convert_all')
    def convert_all(self, request, *args, **kwargs):
        corpus = self.get_object()
        transcripts = Transcript.objects.filter(
            Q(corpus=corpus),
            Q(status=Transcript.CREATED) | Q(status=Transcript.CONVERSION_FAILED),
        )

        for t in transcripts:
            res = convert(t)
            if not res:
                return Response('Failed', status.HTTP_400_BAD_REQUEST)
        return Response(self.get_serializer(corpus).data)

    @action(detail=True, methods=['GET'], name='parse_all')
    def parse_all(self, request, *args, **kwargs):
        corpus = self.get_object()
        transcripts = Transcript.objects.filter(
            Q(corpus=corpus),
            Q(status=Transcript.CONVERTED) | Q(status=Transcript.PARSING_FAILED),
        )
        for t in transcripts:
            res = parse_and_create(t)
            if not res:
                return Response('Failed', status.HTTP_400_BAD_REQUEST)
        return Response(self.get_serializer(corpus).data)

    @action(detail=True, methods=['GET'], name='parse_all_async')
    def parse_all_async(self, request, *args, **kwargs):
        corpus = self.get_object()
        method = corpus.default_method
        if not method:
            return Response(
                'No default method set for this corpus', status.HTTP_400_BAD_REQUEST
            )

        transcripts = Transcript.objects.filter(
            Q(corpus=corpus),
            Q(status=Transcript.CONVERTED) | Q(status=Transcript.PARSING_FAILED),
        )

        if not transcripts.exists():
            return Response('No transcripts to process', status.HTTP_400_BAD_REQUEST)

        chains = []
        for t in transcripts:
            run = AnalysisRun.objects.create(
                transcript=t, method=method, is_manual_correction=False
            )
            chains.append(
                chain(
                    parse_transcript_task.s(t.id),
                    analyse_transcript_task.si(t.id, method.pk, run.pk),
                )
            )

        task = group(*chains).delay()

        if not task:
            return Response('Failed to create task', status.HTTP_400_BAD_REQUEST)
        return Response(task.id)

    @action(detail=True, methods=['POST'], name='download')
    def download(self, request, *args, **kwargs):
        corpus = self.get_object()
        stream = corpus.download_as_zip()
        response = HttpResponse(
            stream.getvalue(), content_type='application/x-zip-compressed'
        )
        response['Content-Disposition'] = f'attachment; filename={corpus.name}.zip'

        return response

    @action(detail=True, methods=['POST'], name='setdefaultmethod')
    def defaultmethod(self, request, *args, **kwargs):
        corpus = self.get_object()
        if request.data.get('method') == 'null':
            method = None
        else:
            method = _requested_method(request)
        corpus.default_method = method
        corpus.save()
        return Response('Succes')


class AssessmentMethodViewSet(viewsets.ModelViewSet):
    queryset = AssessmentMethod.objects.all()
    serializer_class = AssessmentMethodSerializer
    permission_classes = (IsAuthenticated, IsAdminOrReadOnly)


class MethodCategoryViewSet(viewsets.ModelViewSet):
    queryset = MethodCategory.objects.all()
    serializer_class = MethodCategorySerializer
    permission_classes = (IsAuthenticated, IsAdminOrReadOnly)


class AnalysisTaskView(CeleryTaskView):
    """View for starting analysis tasks
    For now, only implements parent functionality of CeleryTaskView,
    but can be extended with analysis-specific functionality if needed"""

    pass
