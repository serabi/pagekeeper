import pytest

pytestmark = pytest.mark.docker

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Add src to path
sys.path.append(str(Path(__file__).parent.parent / "src"))

from utils.transcription_providers import LocalWhisperProvider


class TestLocalWhisperProvider(unittest.TestCase):
    @patch.dict(os.environ, {}, clear=True)
    def test_default_init(self):
        """Test default initialization with no env vars."""
        provider = LocalWhisperProvider()
        self.assertEqual(provider.model_size, "base")
        self.assertEqual(provider.whisper_device, "auto")
        self.assertEqual(provider.whisper_compute_type, "auto")
        self.assertIn("LocalWhisper", provider.get_name())

    @patch("utils.transcription_providers.logger")
    def test_get_device_config_auto_cpu(self, mock_logger):
        """Test auto detection when CUDA is NOT available."""
        provider = LocalWhisperProvider()

        with patch.dict(sys.modules, {"ctranslate2": MagicMock()}):
            sys.modules["ctranslate2"].get_cuda_device_count.return_value = 0

            device, compute_type = provider._get_device_config()

            self.assertEqual(device, "cpu")
            self.assertEqual(compute_type, "int8")  # Default for CPU in auto mode

    @patch("utils.transcription_providers.logger")
    def test_get_device_config_auto_gpu(self, mock_logger):
        """Test auto detection when CUDA IS available."""
        provider = LocalWhisperProvider()

        runtime = MagicMock()
        runtime.get_cuda_device_count.return_value = 1

        with patch.dict(sys.modules, {"ctranslate2": runtime}):
            device, compute_type = provider._get_device_config()

            self.assertEqual(device, "cuda")
            self.assertEqual(compute_type, "float16")  # Default for GPU in auto mode

    @patch("utils.transcription_providers.logger")
    def test_explicit_config(self, mock_logger):
        """Test that explicit environment variables override auto detection."""
        with patch.dict(os.environ, {"WHISPER_DEVICE": "cpu", "WHISPER_COMPUTE_TYPE": "int8"}):
            provider = LocalWhisperProvider()
            device, compute_type = provider._get_device_config()

            self.assertEqual(device, "cpu")
            self.assertEqual(compute_type, "int8")

    @patch("faster_whisper.WhisperModel")
    @patch("utils.transcription_providers.logger")
    @patch.dict(os.environ, {"WHISPER_MODEL": "base", "WHISPER_DEVICE": "auto"}, clear=True)
    def test_model_initialization_gpu(self, mock_logger, mock_whisper_model):
        """Test that WhisperModel is initialized with correct GPU params."""
        provider = LocalWhisperProvider()

        # Force GPU config via mock
        with patch.object(provider, "_get_device_config", return_value=("cuda", "float16")):
            provider._get_model()

            mock_whisper_model.assert_called_once_with("base", device="cuda", compute_type="float16")
