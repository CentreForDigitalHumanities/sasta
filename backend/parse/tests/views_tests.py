from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

PARSE_TASK_URL = '/api/parse/task/'


@pytest.fixture
def mock_parse_corpus():
    with patch('parse.views.parse_corpus') as mocked:
        mocked.delay.return_value.id = 'fake-task-id'
        yield mocked


def test_parse_task_own_corpus(client_for, owner, owner_corpus, mock_parse_corpus):
    response = client_for(owner).post(
        PARSE_TASK_URL, {'corpus_id': owner_corpus.pk}, format='json')

    assert response.status_code == 202
    assert response.data['task_id'] == 'fake-task-id'
    mock_parse_corpus.delay.assert_called_once_with(owner_corpus.pk)


def test_parse_task_other_users_corpus_denied(
        client_for, other_user, owner_corpus, mock_parse_corpus):
    response = client_for(other_user).post(
        PARSE_TASK_URL, {'corpus_id': owner_corpus.pk}, format='json')

    assert response.status_code == 404
    mock_parse_corpus.delay.assert_not_called()


def test_parse_task_superuser_allowed(
        client_for, admin_user, owner_corpus, mock_parse_corpus):
    response = client_for(admin_user).post(
        PARSE_TASK_URL, {'corpus_id': owner_corpus.pk}, format='json')

    assert response.status_code == 202
    mock_parse_corpus.delay.assert_called_once_with(owner_corpus.pk)


def test_parse_task_nonexistent_corpus(client_for, owner, mock_parse_corpus):
    response = client_for(owner).post(
        PARSE_TASK_URL, {'corpus_id': 999999}, format='json')

    assert response.status_code == 404
    mock_parse_corpus.delay.assert_not_called()


@pytest.mark.parametrize('payload', [{}, {'corpus_id': 'abc'}, {'corpus_id': None}])
def test_parse_task_invalid_corpus_id(client_for, owner, payload, mock_parse_corpus):
    response = client_for(owner).post(PARSE_TASK_URL, payload, format='json')

    assert response.status_code == 400
    mock_parse_corpus.delay.assert_not_called()


def test_parse_task_unauthenticated_denied(db, owner_corpus, mock_parse_corpus):
    response = APIClient().post(
        PARSE_TASK_URL, {'corpus_id': owner_corpus.pk}, format='json')

    assert response.status_code in (401, 403)
    mock_parse_corpus.delay.assert_not_called()
