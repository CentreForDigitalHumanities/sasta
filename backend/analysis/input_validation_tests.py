import pytest
from analysis.models import AnalysisRun, Transcript


@pytest.fixture
def owner_transcript(owner_corpus):
    return Transcript.objects.create(name='owner_transcript', corpus=owner_corpus)


@pytest.fixture
def owner_client(client_for, owner):
    return client_for(owner)


METHOD_ACTIONS = ['query', 'annotate', 'analyse_async', 'generateform']


@pytest.mark.parametrize('action', METHOD_ACTIONS)
@pytest.mark.parametrize('payload,expected_status', [
    ({}, 400),
    ({'method': 'abc'}, 400),
    ({'method': 999999}, 404),
])
def test_transcript_actions_reject_bad_method(
        owner_client, owner_transcript, action, payload, expected_status):
    response = owner_client.post(
        f'/api/transcripts/{owner_transcript.pk}/{action}/', payload, format='json')

    assert response.status_code == expected_status
    assert not AnalysisRun.objects.exists()


def test_results_without_runs(owner_client, owner_transcript):
    response = owner_client.post(
        f'/api/transcripts/{owner_transcript.pk}/results/', {}, format='json')

    assert response.status_code == 404


def test_upload_annotations_without_file(
        owner_client, owner_transcript, tarsp_method):
    AnalysisRun.objects.create(transcript=owner_transcript, method=tarsp_method)

    response = owner_client.post(
        f'/api/transcripts/{owner_transcript.pk}/annotations/upload/',
        {}, format='multipart')

    assert response.status_code == 400


@pytest.mark.parametrize('payload,expected_status', [
    ({'method': 'abc'}, 400),
    ({'method': 999999}, 404),
    ({'method': 'null'}, 200),
])
def test_set_default_method_validation(
        owner_client, owner_corpus, payload, expected_status):
    response = owner_client.post(
        f'/api/corpora/{owner_corpus.pk}/defaultmethod/', payload, format='json')

    assert response.status_code == expected_status


def test_set_default_method(owner_client, owner_corpus, tarsp_method):
    response = owner_client.post(
        f'/api/corpora/{owner_corpus.pk}/defaultmethod/',
        {'method': str(tarsp_method.pk)}, format='multipart')

    assert response.status_code == 200
    owner_corpus.refresh_from_db()
    assert owner_corpus.default_method == tarsp_method


def test_info_from_invalid_confirm_key(client, db):
    response = client.get('/rest-auth/infofromkey/bogus/')

    assert response.status_code == 404
