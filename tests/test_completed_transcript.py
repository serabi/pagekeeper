import hashlib
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from src.utils.transcriber import AudioTranscriber, TranscriptionInterrupted
from src.utils.transcription_providers import LocalWhisperProvider


def test_realign_reuses_only_verified_audio_after_restart(tmp_path):
    transcriber = AudioTranscriber(tmp_path, None, None)
    directory = transcriber._job_cache("book-1")
    directory.mkdir()
    audio = tmp_path / "part.mp3"
    audio.write_bytes(b"original audio")
    segment = {"start": 1.0, "end": 2.0, "text": "A saved passage"}
    part = {
        "sha256": hashlib.sha256(audio.read_bytes()).hexdigest(),
        "duration": 3.0,
        "chunks": [{"duration": 3.0, "segments": [segment]}],
    }
    transcriber._write_manifest(directory / "manifest.json", {
        "backend": LocalWhisperProvider().get_name(),
        "chunk_seconds": transcriber.CHUNK_SECONDS,
        "timeline": transcriber.TIMELINE,
        "parts": [part],
    })
    transcriber.remember_transcript("book-1")
    transcriber.discard_audio_checkpoint("book-1")

    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            files = [{"stream_url": f"http://127.0.0.1:{server.server_port}/part.mp3"}]
            restarted = AudioTranscriber(tmp_path, None, None)
            assert restarted.process_audio("book-1", files) == [segment]
            restarted.discard_audio_checkpoint("book-1")
            audio.write_bytes(b"changed audio")
            with pytest.raises(TranscriptionInterrupted, match="could not be decoded"):
                restarted.process_audio("book-1", files)
        finally:
            server.shutdown()
            thread.join()
