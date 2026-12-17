from types import SimpleNamespace

from django.core.files.base import ContentFile

from analysis.models import AnalysisRun, Transcript
from analysis.utils import get_report


def test_get_report():
    method = SimpleNamespace(queries={
        'T165': SimpleNamespace(query='mktarspform'),
        'T999': SimpleNamespace(query='mk_toelichting'),
    })

    assert get_report(SimpleNamespace(postresults={'T999': 'report'}), method) == 'report'
    assert get_report(SimpleNamespace(postresults={}), method) is None


def test_download_report(client_for, owner, owner_corpus, tarsp_method):
    transcript = Transcript.objects.create(name='transcript', corpus=owner_corpus)
    run = AnalysisRun.objects.create(transcript=transcript, method=tarsp_method)
    run.report_file.save('report.txt', ContentFile(b'report'), save=True)

    response = client_for(owner).post(
        f'/api/transcripts/{transcript.pk}/results/', {'format': 'report'}, format='json')

    assert response.status_code == 200
    assert response.content == b'report'
    run.delete()
