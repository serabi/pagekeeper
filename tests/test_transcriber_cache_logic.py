import io
import shutil
import wave
from contextlib import contextmanager
from unittest.mock import MagicMock, Mock

import pytest

from src.utils.transcriber import AudioTranscriber, TranscriptionInterrupted


def silent_wav(seconds):
    content = io.BytesIO()
    with wave.open(content, "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        output.writeframes(bytes(seconds * 32000))
    return content.getvalue()


@pytest.fixture
def audio_pipeline(tmp_path, monkeypatch):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg is required for audio checkpoint fixtures")
    durations = {"one": 2, "two": 6, "three": 2}
    audio = [{"stream_url": f"https://example.invalid/{part}?token=fixture"} for part in durations]
    downloads = []

    @contextmanager
    def download(url, **kwargs):
        part = url.split("/")[-1].split("?")[0]
        downloads.append(part)
        content = silent_wav(durations[part])
        yield Mock(headers={"Content-Length": str(len(content))}, iter_content=Mock(return_value=[content]))

    monkeypatch.setattr("src.utils.transcriber.requests.get", download)
    monkeypatch.setattr(AudioTranscriber, "CHUNK_SECONDS", 3)
    provider = Mock(spec=["transcribe"])
    monkeypatch.setattr("src.utils.transcriber.get_transcription_provider", lambda: provider)
    return lambda: AudioTranscriber(tmp_path, Mock(), Mock()), audio, provider, downloads


def test_interrupted_mixed_parts_resume_in_order_and_keep_transcript(audio_pipeline):
    make_transcriber, audio, provider, downloads = audio_pipeline
    transcriber = make_transcriber()
    progress = []
    provider.transcribe.side_effect = [[], TimeoutError()]
    with pytest.raises(TranscriptionInterrupted, match="Retry from part 2 of 3, chunk 1 of 2"):
        transcriber.process_audio("book-42", audio, progress_callback=progress.append)
    assert progress == [pytest.approx(1 / 3)]
    assert downloads == ["one", "two"]
    assert not list(transcriber._job_cache("book-42").glob("*.wav"))

    provider.reset_mock()
    provider.transcribe.side_effect = [
        [{"start": 0.5, "end": 1, "text": text}] for text in ("middle one", "middle two", "last")
    ]
    restarted = make_transcriber()
    transcript = restarted.process_audio("book-42", audio)
    assert [entry["start"] for entry in transcript] == [2.5, 5.5, 8.5]
    assert [entry["text"] for entry in transcript] == ["middle one", "middle two", "last"]
    assert provider.transcribe.call_count == 3
    assert downloads == ["one", "two", "three"]

    provider.reset_mock()
    assert make_transcriber().process_audio("book-42", audio) == transcript
    provider.transcribe.assert_not_called()
    assert downloads == ["one", "two", "three"]
    restarted.discard_audio_checkpoint("book-42")
    assert not restarted._job_cache("book-42").exists()


def test_low_space_stops_before_download(audio_pipeline, monkeypatch):
    make_transcriber, audio, provider, downloads = audio_pipeline
    monkeypatch.setattr("src.utils.transcriber.shutil.disk_usage", lambda _: Mock(free=1))
    with pytest.raises(TranscriptionInterrupted, match="Free up disk space"):
        make_transcriber().process_audio("book-42", audio)
    assert not downloads
    provider.transcribe.assert_not_called()


def test_cancel_during_decode_stops_owned_process(audio_pipeline, monkeypatch, tmp_path):
    make_transcriber, _, _, _ = audio_pipeline
    process = MagicMock()
    process.__enter__.return_value = process
    process.poll.return_value = None
    monkeypatch.setattr("src.utils.transcriber.subprocess.Popen", lambda *args, **kwargs: process)

    with pytest.raises(TranscriptionInterrupted, match="Cancelled"):
        make_transcriber()._prepare_chunk(tmp_path / "source", tmp_path / "output", 0, 1,
                                          Mock(side_effect=TranscriptionInterrupted("Cancelled")))
    process.kill.assert_called_once()
