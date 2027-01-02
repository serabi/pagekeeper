import json
from threading import Barrier, Event

import pytest
from test_transcriber_cache_logic import audio_pipeline

from src.utils.transcriber import TranscriptionInterrupted
from src.utils.transcription_providers import _linux_capacity


def test_whisper_respects_parent_cpu_and_child_memory_limits(tmp_path):
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "meminfo").write_text("MemAvailable: 8388608 kB\n")
    (proc / "self/cgroup").write_text("0::/app/worker\n")
    root = tmp_path / "cgroup"
    worker = root / "app/worker"
    worker.mkdir(parents=True)
    (root / "cgroup.controllers").write_text("cpu memory\n")
    (worker / "cpu.max").write_text("max 100000\n")
    (worker.parent / "cpu.max").write_text("250000 100000\n")
    (worker / "memory.max").write_text(str(2 * 1024**3))
    (worker / "memory.current").write_text(str(768 * 1024**2))
    (worker / "memory.stat").write_text("inactive_file 402653184\nfile_dirty 67108864\n")
    (worker.parent / "memory.max").write_text("max\n")

    assert _linux_capacity(8, proc, root) == (2, 1600 * 1024**2)


def test_retry_keeps_later_chunk_and_restores_playback_order(audio_pipeline):
    make_transcriber, audio, provider, downloads = audio_pipeline
    transcriber = make_transcriber()
    directory = transcriber._job_cache("book")
    provider.prepare = lambda slots, on_load: slots

    def transcribe(path, *, stop):
        if path.stem == "chunk-0":
            assert stop.wait(5)
            return []
        return [{"start": 0.5, "end": 1, "text": "second"}]

    def pause_after_checkpoint(fraction):
        assert fraction == 0.5
        raise TranscriptionInterrupted("Paused")

    provider.transcribe.side_effect = transcribe
    with pytest.raises(TranscriptionInterrupted, match="Paused"):
        transcriber.process_audio("book", audio[1:2], progress_callback=pause_after_checkpoint)
    chunks = json.loads((directory / "manifest.json").read_text())["parts"][0]["chunks"]
    assert ["segments" in chunk for chunk in chunks] == [False, True]
    assert not list(directory.glob("chunks-*"))

    provider.transcribe.side_effect = [[{"start": 0.25, "end": 1, "text": "first"}]]
    progress = []
    result = make_transcriber().process_audio("book", audio[1:2], progress_callback=progress.append)
    assert [(s["text"], s["start"]) for s in result] == [("first", 0.25), ("second", 3.5)]
    assert progress == [0.5, 1.0]
    assert downloads == ["two"]


def test_cancel_signals_all_workers_before_cleaning_up(audio_pipeline):
    make_transcriber, audio, provider, _ = audio_pipeline
    transcriber = make_transcriber()
    directory = transcriber._job_cache("book")
    provider.prepare = lambda slots, on_load: slots
    running = Event()
    started = Barrier(2, action=running.set, timeout=5)
    stopped = []

    def transcribe(path, *, stop):
        started.wait()
        if stop.wait(5) and path.exists():
            stopped.append(path.name)
        return []

    def check_current():
        if running.is_set():
            raise TranscriptionInterrupted("Cancelled")

    provider.transcribe.side_effect = transcribe
    with pytest.raises(TranscriptionInterrupted, match="Cancelled"):
        transcriber.process_audio("book", audio[1:2], check_current=check_current)
    assert sorted(stopped) == ["chunk-0.wav", "chunk-1.wav"]
    assert not list(directory.glob("chunks-*"))
    chunks = json.loads((directory / "manifest.json").read_text())["parts"][0]["chunks"]
    assert all("segments" not in chunk for chunk in chunks)
