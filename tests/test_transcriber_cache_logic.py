import io
import json
import shutil
import subprocess
import wave
from contextlib import contextmanager
from unittest.mock import MagicMock, Mock

import pytest
import requests

from src.utils.transcriber import AudioTranscriber, TranscriptionInterrupted


def silent_wav(seconds):
    content = io.BytesIO()
    with wave.open(content, "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        output.writeframes(bytes(seconds * 32000))
    return content.getvalue()


def test_local_whisper_decodes_audio_chunk(tmp_path):
    from faster_whisper.audio import decode_audio

    chunk = tmp_path / "chunk.wav"
    chunk.write_bytes(silent_wav(1))
    samples = decode_audio(str(chunk))
    assert samples.shape == (16000,)
    assert not samples.any()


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
    provider = Mock(spec=["transcribe", "get_name"])
    provider.get_name.return_value = "LocalWhisper (base)"
    monkeypatch.setattr("src.utils.transcriber.LocalWhisperProvider", lambda: provider)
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
    assert not (transcriber._job_cache("book-42") / "chunk.wav").exists()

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


def test_chunk_times_reach_ffmpeg_as_plain_decimals(audio_pipeline, monkeypatch, tmp_path):
    make_transcriber, _, _, _ = audio_pipeline
    transcriber = make_transcriber()
    run = Mock()
    monkeypatch.setattr(transcriber, "_run_ffmpeg", run)
    monkeypatch.setattr(transcriber, "get_audio_duration", lambda path: 1.0)

    transcriber._prepare_chunk(tmp_path / "source", tmp_path / "output", 1e-05, 6.3e-05, Mock())

    arguments = run.call_args.args[0]
    assert arguments[:4] == ["-ss", "0.000010", "-i", str(tmp_path / "source")]
    assert arguments[4:6] == ["-t", "0.000063"]


def test_chunks_follow_decoded_length_not_estimate(audio_pipeline, monkeypatch, tmp_path):
    make_transcriber, _, provider, _ = audio_pipeline
    # Noise then a tone with no Xing header: ffprobe estimates about 9 s for 12 s of audio.
    mp3 = tmp_path / "vbr.mp3"
    encoded = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anoisesrc=d=6", "-f", "lavfi", "-i", "sine=d=6",
         "-filter_complex", "[0][1]concat=n=2:v=0:a=1", "-ar", "16000", "-ac", "1",
         "-c:a", "libmp3lame", "-q:a", "2", "-write_xing", "0", "-f", "mp3", str(mp3)],
        capture_output=True,
    )
    if encoded.returncode:
        pytest.skip("FFmpeg was built without an MP3 encoder")
    content = mp3.read_bytes()

    @contextmanager
    def download(url, **kwargs):
        yield Mock(headers={}, iter_content=Mock(return_value=[content]))

    monkeypatch.setattr("src.utils.transcriber.requests.get", download)
    monkeypatch.setattr(AudioTranscriber, "CHUNK_SECONDS", 5)
    transcriber = make_transcriber()
    heard = []
    provider.transcribe.side_effect = lambda path: heard.append(transcriber.get_audio_duration(path)) or []
    transcriber.process_audio("book-vbr", [{"stream_url": "https://example.invalid/vbr"}])
    assert sum(heard) == pytest.approx(12, abs=0.1)


def test_audio_missing_from_the_source_does_not_shift_later_times(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg is required to decode audio")
    source = tmp_path / "gap.mka"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=6", "-af", "aselect='not(between(t,2,4))'",
         "-c:a", "pcm_s16le", str(source)],
        check=True,
    )
    transcriber = AudioTranscriber(tmp_path, None, None)
    transcriber._decode_source(source, tmp_path / "decoded.wav", lambda: None)
    assert transcriber.get_audio_duration(tmp_path / "decoded.wav") == pytest.approx(6, abs=0.1)


def test_tiny_tail_joins_last_chunk_and_saved_tail_is_replanned(audio_pipeline, monkeypatch):
    make_transcriber, _, provider, _ = audio_pipeline
    content = io.BytesIO()
    with wave.open(content, "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        output.writeframes(bytes(6 * 32000 + 2))

    @contextmanager
    def download(url, **kwargs):
        yield Mock(headers={}, iter_content=Mock(return_value=[content.getvalue()]))

    monkeypatch.setattr("src.utils.transcriber.requests.get", download)
    audio = [{"stream_url": "https://example.invalid/tail"}]
    transcriber = make_transcriber()
    provider.transcribe.return_value = []
    transcriber.process_audio("book-tail", audio)
    assert provider.transcribe.call_count == 2

    path = transcriber._job_cache("book-tail") / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["parts"][0]["chunks"] = [{"duration": 3, "segments": []}, {"duration": 3, "segments": []},
                                      {"duration": 6.25e-05}]
    path.write_text(json.dumps(manifest))
    provider.reset_mock()
    transcriber.process_audio("book-tail", audio)
    assert provider.transcribe.call_count == 2


def test_low_space_during_decode_stops_owned_process(audio_pipeline, monkeypatch, tmp_path):
    make_transcriber, _, _, _ = audio_pipeline
    process = MagicMock()
    process.__enter__.return_value = process
    process.poll.return_value = None
    monkeypatch.setattr("src.utils.transcriber.subprocess.Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr("src.utils.transcriber.shutil.disk_usage", lambda _: Mock(free=1))

    with pytest.raises(TranscriptionInterrupted, match="Free up disk space"):
        make_transcriber()._run_ffmpeg(["-i", "input", str(tmp_path / "output.wav")], Mock())
    process.kill.assert_called_once()


def test_saved_chunks_are_dropped_when_backend_or_audio_changes(audio_pipeline, monkeypatch):
    make_transcriber, audio, provider, downloads = audio_pipeline
    audio = audio[1:2]
    provider.transcribe.side_effect = [[{"start": 0, "end": 1, "text": "base"}], TimeoutError()]
    with pytest.raises(TranscriptionInterrupted):
        make_transcriber().process_audio("book-42", audio)

    provider.get_name.return_value = "LocalWhisper (small)"
    provider.transcribe.side_effect = [[{"start": 0, "end": 1, "text": "nova"}], TimeoutError()]
    with pytest.raises(TranscriptionInterrupted):
        make_transcriber().process_audio("book-42", audio)
    assert provider.transcribe.call_count == 4

    replaced = silent_wav(6)[:-1] + b"\x01"

    @contextmanager
    def download(url, **kwargs):
        yield Mock(headers={}, iter_content=Mock(return_value=[replaced]))

    monkeypatch.setattr("src.utils.transcriber.requests.get", download)
    (make_transcriber()._job_cache("book-42") / "source.wav").unlink()
    provider.reset_mock()
    provider.transcribe.side_effect = None
    provider.transcribe.return_value = [{"start": 0, "end": 1, "text": "new audio"}]
    transcript = make_transcriber().process_audio("book-42", audio)
    assert [entry["text"] for entry in transcript] == ["new audio", "new audio"]


def test_replaced_source_is_not_reused_after_failed_manifest_write(audio_pipeline, monkeypatch):
    make_transcriber, audio, provider, _ = audio_pipeline
    audio = audio[1:2]
    provider.transcribe.side_effect = [[{"start": 0, "end": 1, "text": "old audio"}], TimeoutError()]
    with pytest.raises(TranscriptionInterrupted):
        make_transcriber().process_audio("book-42", audio)

    replaced = silent_wav(6)[:-1] + b"\x01"

    @contextmanager
    def download(url, **kwargs):
        yield Mock(headers={}, iter_content=Mock(return_value=[replaced]))

    monkeypatch.setattr("src.utils.transcriber.requests.get", download)
    directory = make_transcriber()._job_cache("book-42")
    (directory / "source.wav").unlink()
    write = AudioTranscriber._write_manifest

    def fail_once_source_replaced(path, manifest):
        if (directory / "source.wav").exists():
            raise OSError("disk full")
        write(path, manifest)

    monkeypatch.setattr(AudioTranscriber, "_write_manifest", staticmethod(fail_once_source_replaced))
    with pytest.raises(OSError):
        make_transcriber().process_audio("book-42", audio)

    monkeypatch.setattr(AudioTranscriber, "_write_manifest", staticmethod(write))
    provider.transcribe.side_effect = None
    provider.transcribe.return_value = [{"start": 0, "end": 1, "text": "new audio"}]
    transcript = make_transcriber().process_audio("book-42", audio)
    assert [entry["text"] for entry in transcript] == ["new audio", "new audio"]


def test_download_and_decode_failures_log_their_cause(audio_pipeline, monkeypatch, caplog):
    import requests

    make_transcriber, audio, _, _ = audio_pipeline

    def refuse(url, **kwargs):
        raise requests.ConnectionError(f"refused {url}")

    with monkeypatch.context() as patched:
        patched.setattr("src.utils.transcriber.requests.get", refuse)
        with pytest.raises(TranscriptionInterrupted, match="Could not download"):
            make_transcriber().process_audio("book-log", audio[:1])
    monkeypatch.setattr(AudioTranscriber, "_run_ffmpeg", Mock(side_effect=subprocess.CalledProcessError(1, "ffmpeg")))
    with pytest.raises(TranscriptionInterrupted, match="could not be decoded"):
        make_transcriber().process_audio("book-log", audio[:1])

    assert "ConnectionError: refused https://example.invalid/one?token=***" in caplog.text
    assert "CalledProcessError" in caplog.text


def test_discard_leaves_no_resumable_checkpoint_when_removal_fails(audio_pipeline, monkeypatch):
    make_transcriber, audio, provider, _ = audio_pipeline
    provider.transcribe.side_effect = [[], TimeoutError()]
    transcriber = make_transcriber()
    with pytest.raises(TranscriptionInterrupted):
        transcriber.process_audio("book-42", audio[1:2])
    monkeypatch.setattr("src.utils.transcriber.shutil.rmtree", Mock())

    transcriber.discard_audio_checkpoint("book-42")

    assert not (transcriber._job_cache("book-42") / "manifest.json").exists()


def test_rejected_manifest_source_is_not_reused_after_failed_write(audio_pipeline, monkeypatch):
    make_transcriber, audio, provider, downloads = audio_pipeline
    first = audio[1:2]
    provider.transcribe.side_effect = [[{"start": 0, "end": 1, "text": "first audio"}], TimeoutError()]
    with pytest.raises(TranscriptionInterrupted):
        make_transcriber().process_audio("book-42", first)

    original_get = requests.get
    moved = silent_wav(6)[:-1] + b"\x01"

    @contextmanager
    def download(url, **kwargs):
        if "moved" not in url:
            with original_get(url, **kwargs) as response:
                yield response
            return
        yield Mock(headers={}, iter_content=Mock(return_value=[moved]))

    monkeypatch.setattr("src.utils.transcriber.requests.get", download)
    directory = make_transcriber()._job_cache("book-42")
    write = AudioTranscriber._write_manifest

    def fail_once_source_replaced(path, manifest):
        if (directory / "source.wav").exists():
            raise OSError("disk full")
        write(path, manifest)

    monkeypatch.setattr(AudioTranscriber, "_write_manifest", staticmethod(fail_once_source_replaced))
    with pytest.raises(OSError):
        make_transcriber().process_audio("book-42", [{"stream_url": "https://example.invalid/moved"}])

    monkeypatch.setattr(AudioTranscriber, "_write_manifest", staticmethod(write))
    provider.transcribe.side_effect = None
    provider.transcribe.return_value = [{"start": 0, "end": 1, "text": "first again"}]
    transcript = make_transcriber().process_audio("book-42", first)
    assert [entry["text"] for entry in transcript] == ["first again", "first again"]


def test_manifest_missing_a_chunk_is_replanned(audio_pipeline):
    make_transcriber, audio, provider, _ = audio_pipeline
    audio = audio[1:2]
    provider.transcribe.return_value = []
    transcriber = make_transcriber()
    transcriber.process_audio("book-42", audio)
    path = transcriber._job_cache("book-42") / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["parts"][0]["chunks"].pop()
    path.write_text(json.dumps(manifest))

    provider.reset_mock()
    progress = []
    transcriber.process_audio("book-42", audio, progress_callback=progress.append)
    assert provider.transcribe.call_count == 2
    assert progress == [0.5, 1.0]


def test_chunk_with_null_segments_is_transcribed_again(audio_pipeline):
    make_transcriber, audio, provider, _ = audio_pipeline
    audio = audio[1:2]
    provider.transcribe.return_value = []
    transcriber = make_transcriber()
    transcriber.process_audio("book-42", audio)
    path = transcriber._job_cache("book-42") / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["parts"][0]["chunks"][0]["segments"] = None
    path.write_text(json.dumps(manifest))

    provider.reset_mock()
    transcriber.process_audio("book-42", audio)
    assert provider.transcribe.call_count == 1


def test_short_decoded_chunk_is_rejected(audio_pipeline, tmp_path):
    make_transcriber, _, _, _ = audio_pipeline
    source = tmp_path / "source.wav"
    source.write_bytes(silent_wav(2))
    with pytest.raises(TranscriptionInterrupted, match="could not be decoded"):
        make_transcriber()._prepare_chunk(source, tmp_path / "chunk.wav", 0, 3, Mock())


def test_legacy_cache_folders_are_removed(tmp_path):
    legacy = tmp_path / "audio_cache" / "abs-item-1"
    legacy.mkdir(parents=True)
    (legacy / "part_000_split_000.wav").write_bytes(b"old")
    current = tmp_path / "audio_cache" / "v2-current"
    current.mkdir()

    AudioTranscriber(tmp_path, Mock(), Mock())

    assert not legacy.exists()
    assert current.exists()
