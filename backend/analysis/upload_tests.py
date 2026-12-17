import io
import os
import zipfile

import pytest
from analysis.models import Transcript, UploadFile
from analysis.utils import is_within_directory
from django.core.files.uploadedfile import SimpleUploadedFile

ZIP_CONTENT = b'*CHI:\thallo .\n'
SECRET = b'TOP-SECRET'


@pytest.fixture
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / 'media')
    return tmp_path / 'media'


@pytest.fixture
def outside_file(tmp_path):
    path = tmp_path / 'outside' / 'secret.txt'
    path.parent.mkdir()
    path.write_bytes(SECRET)
    return path


def _upload_zip(corpus, entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return UploadFile.objects.create(
        name='upload.zip', corpus=corpus, status='pending',
        content=SimpleUploadedFile('upload.zip', buffer.getvalue()))


def _traversal_name(outside_file):
    # target dir is MEDIA_ROOT/files/<corpus uuid>/extracted
    return '../../../../outside/' + outside_file.name


@pytest.fixture(params=['absolute', 'traversal'])
def malicious_name(request, outside_file):
    if request.param == 'absolute':
        return str(outside_file)
    return _traversal_name(outside_file)


def test_zip_entry_cannot_read_outside_media(
        owner_corpus, media_root, outside_file, malicious_name):
    _upload_zip(owner_corpus, {malicious_name: ZIP_CONTENT})

    transcript = Transcript.objects.get(corpus=owner_corpus)
    assert transcript.content.read() == ZIP_CONTENT
    assert is_within_directory(transcript.extracted_filename, media_root)
    assert outside_file.read_bytes() == SECRET


def test_transcript_delete_cannot_remove_outside_media(
        owner_corpus, media_root, outside_file, malicious_name):
    _upload_zip(owner_corpus, {malicious_name: ZIP_CONTENT})

    Transcript.objects.get(corpus=owner_corpus).delete()

    assert outside_file.exists()


def test_transcript_delete_ignores_stored_outside_path(
        owner_corpus, media_root, outside_file):
    transcript = Transcript.objects.create(
        name='legacy', corpus=owner_corpus,
        extracted_filename=str(outside_file))

    transcript.delete()

    assert outside_file.exists()


def test_transcript_delete_removes_extracted_file(owner_corpus, media_root):
    _upload_zip(owner_corpus, {'sample.cha': ZIP_CONTENT})
    transcript = Transcript.objects.get(corpus=owner_corpus)
    extracted_file = transcript.extracted_filename
    assert os.path.exists(extracted_file)

    transcript.delete()

    assert not os.path.exists(extracted_file)


def test_zip_with_directories_creates_transcripts(owner_corpus, media_root):
    _upload_zip(owner_corpus, {
        'nested/': b'',
        'nested/first.cha': ZIP_CONTENT,
        'second.cha': ZIP_CONTENT,
    })

    transcripts = Transcript.objects.filter(corpus=owner_corpus)
    assert transcripts.count() == 2
    assert all(t.content.read() == ZIP_CONTENT for t in transcripts)
