"""Local Whisper transcription."""

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)


class LocalWhisperProvider:
    """Local Whisper transcription using faster-whisper."""

    def __init__(self, settings=None):
        settings = os.environ if settings is None else settings
        self.model_size = settings.get("WHISPER_MODEL", "base")
        self.whisper_device = settings.get("WHISPER_DEVICE", "auto").lower()
        self.whisper_compute_type = settings.get("WHISPER_COMPUTE_TYPE", "auto").lower()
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

    def prepare(self):
        self._get_model()

    def backend_description(self):
        device, compute = self._get_device_config()
        return f"{self.get_name()} on {device.upper()} ({compute})"

    def _get_model(self):
        """Lazy-load the Whisper model."""
        if self._model is None:
            from faster_whisper import WhisperModel

            device, compute_type = self._get_device_config()
            logger.info(f"Loading Whisper: model={self.model_size}, device={device}, compute_type={compute_type}")

            model_kwargs = {"device": device, "compute_type": compute_type}
            if device == "cpu":
                model_kwargs["cpu_threads"] = 4

            self._model = WhisperModel(self.model_size, **model_kwargs)
        return self._model

    def transcribe(self, audio_path: Path, progress_callback=None) -> list[dict]:
        """Transcribe using local Whisper model."""
        model = self._get_model()
        segments_out = []

        logger.info(f"Transcribing with {self.get_name()}: {audio_path.name}")
        segments, info = model.transcribe(str(audio_path), beam_size=1, best_of=1)

        for segment in segments:
            segments_out.append({"start": segment.start, "end": segment.end, "text": segment.text.strip()})

        logger.info(f"Transcription complete: {len(segments_out)} segments")
        return segments_out
