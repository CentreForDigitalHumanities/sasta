import pytest
from analysis.models import AssessmentMethod, AssessmentQuery, MethodCategory
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile


@pytest.fixture
def staff_user(db, django_user_model):
    return django_user_model.objects.create_user(
        username='staff', password='staff-password', is_staff=True)


def _method_url(method):
    return f'/api/assessment_methods/{method.pk}/'


def _category_url(category):
    return f'/api/method_categories/{category.pk}/'


def test_regular_user_can_list_methods_and_categories(
        client_for, owner, tarsp_method):
    client = client_for(owner)

    assert client.get('/api/assessment_methods/').status_code == 200
    assert client.get(_method_url(tarsp_method)).status_code == 200
    assert client.get('/api/method_categories/').status_code == 200


def test_regular_user_cannot_create_method(client_for, owner, tarsp_category):
    response = client_for(owner).post(
        '/api/assessment_methods/',
        {'name': 'evil', 'content': SimpleUploadedFile('evil.xlsx', b'evil')},
        format='multipart')

    assert response.status_code == 403
    assert not AssessmentMethod.objects.filter(name='evil').exists()


def test_regular_user_cannot_update_method(client_for, owner, tarsp_method):
    query_count = tarsp_method.queries.count()
    response = client_for(owner).patch(
        _method_url(tarsp_method),
        {'content': SimpleUploadedFile('evil.xlsx', b'evil')},
        format='multipart')

    assert response.status_code == 403
    tarsp_method.refresh_from_db()
    assert 'evil' not in tarsp_method.content.name
    assert tarsp_method.queries.count() == query_count


def test_regular_user_cannot_delete_method(client_for, owner, tarsp_method):
    response = client_for(owner).delete(_method_url(tarsp_method))

    assert response.status_code == 403
    assert AssessmentMethod.objects.filter(pk=tarsp_method.pk).exists()


def test_regular_user_cannot_modify_category(client_for, owner, tarsp_category):
    client = client_for(owner)

    assert client.patch(
        _category_url(tarsp_category), {'name': 'evil'}, format='json'
    ).status_code == 403
    assert client.delete(_category_url(tarsp_category)).status_code == 403
    assert client.post(
        '/api/method_categories/', {'name': 'evil'}, format='json'
    ).status_code == 403
    tarsp_category.refresh_from_db()
    assert tarsp_category.name == 'TARSP'
    assert not MethodCategory.objects.filter(name='evil').exists()


def test_permission_denied_before_object_lookup(client_for, owner):
    response = client_for(owner).delete('/api/assessment_methods/999999/')

    assert response.status_code == 403


def test_staff_user_can_delete_method(client_for, staff_user, tarsp_method):
    response = client_for(staff_user).delete(_method_url(tarsp_method))

    assert response.status_code == 204
    assert not AssessmentMethod.objects.filter(pk=tarsp_method.pk).exists()


def test_invalid_tam_keeps_existing_queries(tarsp_method):
    AssessmentQuery.objects.create(
        method=tarsp_method, query_id='T999', original=True)

    tarsp_method.content.save('broken.xlsx', ContentFile(b'not a workbook'))

    assert AssessmentQuery.objects.filter(
        method=tarsp_method, query_id='T999').exists()
