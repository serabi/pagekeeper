"""Local Whisper transcription."""

import logging
import os
from concurrent.futures import CancelledError
from pathlib import Path
from threading import Event

logger = logging.getLogger(__name__)


def _linux_capacity(cpus, proc=Path("/proc"), root=Path("/sys/fs/cgroup")):
    """Apply the tightest visible cgroup v2 limits, including parent slices."""
    if not (root / "cgroup.controllers").is_file():
        raise ValueError("Unknown cgroup version")
    meminfo = (proc / "meminfo").read_text().splitlines()
    available = next(int(line.split()[1]) * 1024 for line in meminfo if line.startswith("MemAvailable:"))
    groups = (proc / "self/cgroup").read_text().splitlines()
    relative = next(line[3:] for line in groups if line.startswith("0::/"))
    group = root / Path(relative).relative_to("/")
    if ".." in group.parts or not group.is_dir():
        raise ValueError("Unknown cgroup")
    while True:
        if (group / "cpu.max").exists():
            quota, period = (group / "cpu.max").read_text().split()
            if quota != "max":
                cpus = min(cpus, int(quota) // int(period))
        if (group / "memory.max").exists():
            maximum = (group / "memory.max").read_text().strip()
            if maximum != "max":
                used = int((group / "memory.current").read_text())
                # A long decoded WAV can fill the reclaimable file cache.
                stats = dict(line.split() for line in (group / "memory.stat").read_text().splitlines())
                inactive = int(stats.get("inactive_file", 0))
                dirty = int(stats.get("file_dirty", 0)) + int(stats.get("file_writeback", 0))
                used -= min(used, max(0, inactive - dirty))
                available = min(available, int(maximum) - used)
        if group == root:
            return cpus, available
        group = group.parent


def _cpu_workers(chunks, limit):
    """Leave room for the app and Whisper's per-chunk audio features."""
    if chunks < 2 or limit not in ("auto", "2", "4"):
        return 1
    cpus = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    try:
        if hasattr(os, "sched_getaffinity"):
            cpus = min(cpus, len(os.sched_getaffinity(0)))
        cpus, available = _linux_capacity(cpus)
    except (OSError, ValueError, StopIteration, IndexError, ZeroDivisionError):
        if limit == "auto":
            return 1
        # Explicit opt-in on systems without Linux resource accounting.
        available = float("inf")
    capacity = min(chunks, cpus, 2 if limit == "2" else 4)
    if capacity >= 4 and available >= 2 * 1024**3:
        return 4
    if capacity >= 2 and available >= 1536 * 1024**2:
        return 2
    return 1


class LocalWhisperProvider:
    """Local Whisper transcription using faster-whisper."""

    def __init__(self, settings=None):
        settings = os.environ if settings is None else settings
        self.model_size = settings.get("WHISPER_MODEL", "base")
        self.whisper_device = settings.get("WHISPER_DEVICE", "auto").lower()
        self.whisper_compute_type = settings.get("WHISPER_COMPUTE_TYPE", "auto").lower()
        self.worker_limit = settings.get("WHISPER_CPU_WORKERS", "auto").strip().lower()
        self._workers = 1
        self._model = None

    def get_name(self) -> str:
        return f"LocalWhisper ({self.model_size})"

    def _get_device_config(self) -> tuple[str, str]:
        """Determine device and compute type with auto-detection."""
        device = self.whisper_device
        compute_type = self.whisper_compute_type

        if device == "auto":
            try:
                import ctranslate2

                device = "cuda" if ctranslate2.get_cuda_device_count() else "cpu"
            except (ImportError, RuntimeError):
                device = "cpu"

        if compute_type == "auto":
            compute_type = "float16" if device == "cuda" else "int8"

        return device, compute_type

    def prepare(self, chunks=1, on_load=None):
        workers = 1
        if self.model_size == "tiny" and self._get_device_config() == ("cpu", "int8"):
            workers = _cpu_workers(chunks, self.worker_limit)
        if workers != self._workers:
            self._model = None
            self._workers = workers
        if self._model is None and on_load:
            on_load()
        self._get_model()
        return workers

    def backend_description(self):
        device, compute = self._get_device_config()
        return f"{self.get_name()} on {device.upper()} ({compute})"

    def _get_model(self):
        """Lazy-load the Whisper model."""
        if self._model is None:
            from faster_whisper import WhisperModel

            device, compute_type = self._get_device_config()
            logger.info(
                "Loading Whisper: model=%s, device=%s, compute_type=%s, workers=%s",
                self.model_size,
                device,
                compute_type,
                self._workers,
            )

            model_kwargs = {"device": device, "compute_type": compute_type}
            if device == "cpu":
                model_kwargs.update(cpu_threads=4 // self._workers, num_workers=self._workers)

            self._model = WhisperModel(self.model_size, **model_kwargs)
        return self._model

    def transcribe(self, audio_path: Path, progress_callback=None, *, stop: Event | None = None) -> list[dict]:
        """Transcribe using local Whisper model."""
        model = self._get_model()
        segments_out = []

        logger.info(f"Transcribing with {self.get_name()}: {audio_path.name}")
        segments, info = model.transcribe(str(audio_path), beam_size=1, best_of=1)

        for segment in segments:
            if stop is not None and stop.is_set():
                raise CancelledError()
            segments_out.append({"start": segment.start, "end": segment.end, "text": segment.text.strip()})

        logger.info(f"Transcription complete: {len(segments_out)} segments")
        return segments_out
