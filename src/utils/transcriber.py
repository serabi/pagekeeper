"""
Audio Transcriber for PageKeeper

UPDATED VERSION with:
- WAV normalization fix for ctranslate2/faster-whisper codec compatibility
- LRU transcript cache
- Long file splitting
- Configurable fuzzy match threshold
- Context gathering for text matching
- Dependency Injection for SmilExtractor
"""

import gzip
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import time
import zlib
from collections import OrderedDict, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from urllib.parse import urlsplit

import requests

from src.utils.logging_utils import sanitize_exception, sanitize_log_data, time_execution
from src.utils.polisher import Polisher
from src.utils.transcription_providers import LocalWhisperProvider

# We keep the import for type hinting, but we don't instantiate it directly anymore

logger = logging.getLogger(__name__)


class TranscriptionInterrupted(RuntimeError):
    pass


class AudioTranscriber:
    def __init__(self, data_dir, smil_extractor, polisher: Polisher):
        self.data_dir = data_dir
        self.cache_root = data_dir / "audio_cache"
        self.cache_root.mkdir(parents=True, exist_ok=True)
        # Folders from the pre-v2 layout are never read again.
        for legacy in self.cache_root.iterdir():
            if legacy.is_dir() and not legacy.name.startswith("v2-"):
                shutil.rmtree(legacy, ignore_errors=True)

        self._transcript_cache = OrderedDict()
        self._cache_capacity = 3

        # Unified threshold logic
        self.match_threshold = int(
            os.environ.get("TRANSCRIPT_MATCH_THRESHOLD", os.environ.get("FUZZY_MATCH_THRESHOLD", 80))
        )

        self.smil_extractor = smil_extractor
        self.polisher = polisher

    def validate_smil(self, smil_segments: list, ebook_text: str) -> tuple[bool, float]:
        """
        Robustly validate SMIL alignment using text similarity.

        1. Overlap Check: Basic sanity check.
        2. Content Match: Normalize both texts and calculate similarity ratio.
           This allows SMIL to be slightly off but still accepted if it largely matches.

        Returns:
            (is_valid, score) - score is overlap_ratio (if failed overlap) or match_percentage (if passed overlap)
        """
        if not smil_segments or len(smil_segments) < 2:
            return True, 1.0

        # 1. Overlap Check (Basic) - Allow up to 15% overlap noise
        overlap_count = 0
        for i in range(1, len(smil_segments)):
            if smil_segments[i]["start"] < smil_segments[i - 1]["end"]:
                overlap_count += 1

        overlap_ratio = overlap_count / len(smil_segments)
        if overlap_ratio > 0.15:  # 15% threshold
            logger.warning(f"SMIL contains explicit overlaps ({overlap_ratio:.1%}) — Might be invalid")
            # Don't fail just on overlap if text match is perfect (e.g. concurrent audio layers in SMIL)
            # But usually high overlap means bad SMIL.

        # 2. Content Validation (The "Swift Rejects" Fix)
        # We need to see if the SMIL text actually plausibly exists in the ebook text.
        # This prevents accepting "Page 1", "Page 2" type SMILs that don't match audio content.

        # Construct full SMIL text
        smil_text_raw = " ".join([s["text"] for s in smil_segments])
        smil_norm = self.polisher.normalize(smil_text_raw)

        # Normalize a chunk of ebook text (first 50k chars to save time, or fully if small)
        # Ideally, we used the full extracted text passed in.
        ebook_norm = self.polisher.normalize(ebook_text[: max(len(ebook_text), len(smil_text_raw) * 2)])

        if not smil_norm:
            return False, 0.0

        # Using simple token overlap ratio for speed
        # Levenshtein on huge strings is slow.
        smil_tokens = set(smil_norm.split())
        ebook_tokens = set(ebook_norm.split())

        common = smil_tokens.intersection(ebook_tokens)
        if not smil_tokens:
            return False, 0.0

        match_ratio = len(common) / len(smil_tokens)

        # Acceptance Criteria:
        # Must have significant text overlap (proving it aligns to THIS book)
        # Threshold is configurable via SMIL_VALIDATION_THRESHOLD (default 60%)
        smil_threshold = float(os.getenv("SMIL_VALIDATION_THRESHOLD", "60")) / 100.0
        logger.info(
            f"   SMIL Validation: Overlap={overlap_ratio:.1%}, Token Match={match_ratio:.1%} (threshold={smil_threshold:.0%})"
        )
        if match_ratio < smil_threshold:
            return False, match_ratio

        return True, match_ratio

    def transcribe_from_smil(
        self, abs_id: str, epub_path: Path, abs_chapters: list, full_book_text: str = None, progress_callback=None
    ) -> list | None:
        """
        Attempts to extract a transcript directly from the EPUB's SMIL overlay data.
        Returns RAW SEGMENTS (list of dicts) if successful, None otherwise.
        """
        if progress_callback:
            progress_callback(0.0)

        if not self.smil_extractor.has_media_overlays(str(epub_path)):
            return None

        logger.info(f"Fast-Path: Extracting transcript from SMIL for {abs_id}...")

        try:
            transcript = self.smil_extractor.extract_transcript(str(epub_path), abs_chapters)
            if not transcript:
                return None

            # [FAILSAFE] Check Duration / Coverage
            # If the SMIL transcript is significantly shorter than the audiobook, reject it.
            if abs_chapters and len(abs_chapters) > 0:
                expected_duration = float(abs_chapters[-1].get("end", 0))
                if expected_duration > 0:
                    transcript_duration = transcript[-1]["end"]
                    coverage = transcript_duration / expected_duration

                    # Reject if coverage is less than 85%
                    if coverage < 0.85:
                        logger.warning(
                            f"SMIL REJECTED: Coverage too low ({coverage:.1%}). Expected {expected_duration:.0f}s, got {transcript_duration:.0f}s — Falling back to transcriber"
                        )
                        return None

            # Validate transcript against BOOK TEXT
            # We require full_book_text for this validation.
            if full_book_text:
                is_valid, score = self.validate_smil(transcript, full_book_text)

                if not is_valid:
                    logger.warning(f"SMIL validation failed: Match score {score:.1%} too low")
                    logger.info(f"Falling back to Whisper transcription for {abs_id}")
                    return None
                else:
                    logger.info(f"SMIL Validated (Match: {score:.1%})")
            else:
                logger.warning("Skipping detailed SMIL validation (no ebook text provided)")

            logger.info(f"SMIL Extraction complete: {len(transcript)} segments")
            return transcript  # Return raw data!
        except Exception as e:
            logger.error(f"Failed to extract SMIL transcript: {e}")
            return None

    def _get_cached_transcript(self, path):
        """Load transcript with LRU caching."""
        path_str = str(path)
        if path_str in self._transcript_cache:
            self._transcript_cache.move_to_end(path_str)
            return self._transcript_cache[path_str]

        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            self._transcript_cache[path_str] = data
            self._transcript_cache.move_to_end(path_str)
            if len(self._transcript_cache) > self._cache_capacity:
                self._transcript_cache.popitem(last=False)
            return data
        except Exception as e:
            logger.error(f"Error loading transcript '{path}': {e}")
            return None

    def _clean_text(self, text):
        """Aggressive text cleaner to boost fuzzy match scores."""
        if not text:
            return ""
        return re.sub(r"\s+", " ", text).strip()

    def get_audio_duration(self, file_path):
        """Get duration of audio file using ffprobe."""
        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(file_path),
        ]
        try:
            result = subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=30)
            return float(result.stdout.strip())
        except (ValueError, subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as e:
            logger.error(f"Could not determine duration for '{file_path}': {e}")
            return 0.0

    CHUNK_SECONDS = 5 * 60
    TIMELINE = 2  # Raise when decoding changes times, so saved work with the old times starts over.
    MIN_FREE_BYTES = 32 * 1024 * 1024
    TRANSCRIPT_CACHE_BYTES = 256 * 1024 * 1024

    def _job_cache(self, cache_key):
        return self.cache_root / ("v2-" + hashlib.sha256(str(cache_key).encode()).hexdigest())

    def _transcript_path(self, cache_key):
        return self._job_cache(cache_key).with_suffix(".json.gz")

    def has_saved_transcript(self, cache_key):
        return self._transcript_path(cache_key).is_file()

    def forget_transcript(self, cache_key):
        self._transcript_path(cache_key).unlink(missing_ok=True)

    def remember_transcript(self, cache_key):
        """Keep the published job's timings and text, never its audio."""
        manifest = self._job_cache(cache_key) / "manifest.json"
        target = self._transcript_path(cache_key)
        staging = manifest.with_suffix(".gz")
        try:
            if not manifest.is_file():
                return
            self._ensure_space(self.cache_root, manifest.stat().st_size)
            with manifest.open("rb") as source, gzip.open(staging, "wb", compresslevel=1) as output:
                shutil.copyfileobj(source, output)
            staging.replace(target)
            total = 0
            for entry in sorted(self.cache_root.glob("v2-*.json.gz"), key=lambda f: f.stat().st_mtime_ns, reverse=True):
                total += entry.stat().st_size
                if total > self.TRANSCRIPT_CACHE_BYTES:
                    entry.unlink()
        except (OSError, TranscriptionInterrupted) as exc:
            logger.warning("Could not cache completed transcript: %s", sanitize_exception(exc))

    def _completed_parts(self, cache_key, backend):
        try:
            with gzip.open(self._transcript_path(cache_key), "rt") as source:
                saved = json.load(source)
            if (saved["backend"] != backend or saved["timeline"] != self.TIMELINE
                    or saved["chunk_seconds"] != self.CHUNK_SECONDS):
                return {}
            return {
                part["sha256"]: part for part in saved["parts"]
                if [chunk["duration"] for chunk in part["chunks"]] == self._plan(part["duration"])
                and all(isinstance(chunk["segments"], list) for chunk in part["chunks"])
            }
        except (OSError, EOFError, zlib.error, ValueError, KeyError, TypeError, OverflowError):
            return {}

    def discard_audio_checkpoint(self, cache_key):
        directory = self._job_cache(cache_key)
        # Without the manifest nothing left behind can be resumed; failing to remove it is surfaced.
        (directory / "manifest.json").unlink(missing_ok=True)
        shutil.rmtree(directory, ignore_errors=True)

    @staticmethod
    def _write_manifest(path, manifest):
        staging = path.with_suffix(".tmp")
        with staging.open("w") as handle:
            json.dump(manifest, handle)
            handle.flush()
            os.fsync(handle.fileno())
        staging.replace(path)

    def _ensure_space(self, path, required=0):
        if shutil.disk_usage(path).free < self.MIN_FREE_BYTES + required:
            raise TranscriptionInterrupted("Free up disk space on the PageKeeper server, then retry.")

    def _download_part(self, audio, destination, check_current):
        staging = destination.with_suffix(".tmp")
        self._ensure_space(destination.parent)
        try:
            with requests.get(audio["stream_url"], headers=audio.get("headers"), stream=True, timeout=300) as response:
                response.raise_for_status()
                size = response.headers.get("Content-Length", "")
                self._ensure_space(destination.parent, int(size) if str(size).isdigit() else 0)
                with staging.open("wb") as handle:
                    for chunk in response.iter_content(chunk_size=1 << 20):
                        check_current()
                        self._ensure_space(destination.parent, len(chunk))
                        handle.write(chunk)
            if not staging.stat().st_size:
                raise TranscriptionInterrupted("The audio source returned an empty file. Check the source and retry.")
            staging.replace(destination)
        finally:
            staging.unlink(missing_ok=True)

    PCM = ["-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le"]

    def _run_ffmpeg(self, arguments, check_current, timeout=300):
        command = ["ffmpeg", "-nostdin", "-y", "-loglevel", "error", *arguments]
        deadline = time.monotonic() + timeout
        with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
            try:
                while process.poll() is None:
                    check_current()
                    # A small compressed file can decode to far more audio than its size suggests.
                    self._ensure_space(Path(arguments[-1]).parent)
                    if time.monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(command, timeout)
                    try:
                        process.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        continue
                if process.returncode:
                    raise subprocess.CalledProcessError(process.returncode, command)
            finally:
                if process.poll() is None:
                    process.kill()
        check_current()

    def _decode_source(self, source, output, check_current):
        # FFmpeg skips frames it cannot decode (common in xHE-AAC). Fill them with silence so times stay true,
        # after converting to small mono audio because a long gap is held in memory.
        keep_time = "aformat=sample_fmts=s16:sample_rates=16000:channel_layouts=mono,aresample=async=1"
        self._run_ffmpeg(
            ["-i", str(source), "-af", keep_time, *self.PCM, "-rf64", "auto", str(output)], check_current, timeout=3600
        )

    def _plan(self, duration):
        # The last chunk takes any sub-second remainder; FFmpeg rejects a near-empty cut.
        count = max(1, math.ceil((duration - 1) / self.CHUNK_SECONDS))
        return [self.CHUNK_SECONDS] * (count - 1) + [duration - self.CHUNK_SECONDS * (count - 1)]

    def _prepare_chunk(self, source, output, start, duration, check_current):
        self._ensure_space(source.parent, math.ceil(duration * 32000))
        self._run_ffmpeg(
            ["-ss", f"{start:.6f}", "-i", str(source), "-t", f"{duration:.6f}", *self.PCM, str(output)], check_current
        )
        # A short chunk would leave a hole and shift every later timestamp.
        if self.get_audio_duration(output) < duration - 0.05:
            raise TranscriptionInterrupted("An audio chunk could not be decoded. Check the source and retry.")

    @contextmanager
    def _chunk_errors(self, label):
        try:
            yield
        except TranscriptionInterrupted:
            raise
        except Exception as exc:
            logger.warning("Transcription interrupted at %s (%s)", label, sanitize_exception(exc))
            raise TranscriptionInterrupted(f"Transcription interrupted. Retry from {label}.") from None

    def _transcribe_chunks(self, provider, source, chunks, part_label, report, check_current):
        """Only Whisper runs off-thread. The caller owns progress and durable writes."""
        missing = deque(i for i, chunk in enumerate(chunks) if not isinstance(chunk.get("segments"), list))
        if not missing:
            return

        def label(i):
            return part_label if len(chunks) == 1 else f"{part_label}, chunk {i + 1} of {len(chunks)}"

        def loading():
            report("Loading transcription backend (the local model may download on first use)")

        check_current()
        with self._chunk_errors(label(missing[0])):
            free = shutil.disk_usage(source.parent).free - self.MIN_FREE_BYTES
            wav_bytes = math.ceil(max(chunks[i]["duration"] for i in missing) * 32000) + 4096
            slots = max(1, min(len(missing), free // wav_bytes))
            # Splitting the decoder threads slows down one full chunk with a short tail.
            if len(missing) == 2 and chunks[missing[-1]]["duration"] < self.CHUNK_SECONDS / 2:
                slots = 1
            prepare = getattr(provider, "prepare", None)
            workers = prepare(slots, on_load=loading) if prepare else 1

        def cut(i):
            check_current()
            output = Path(scratch) / f"chunk-{i}.wav"
            with self._chunk_errors(label(i)):
                self._prepare_chunk(source, output, i * self.CHUNK_SECONDS, chunks[i]["duration"], check_current)
            return output

        def transcribe(output, **options):
            segments = provider.transcribe(output, **options)
            if not isinstance(segments, list):
                raise ValueError("Invalid transcription response")
            return [{"start": float(s["start"]), "end": float(s["end"]), "text": s["text"]} for s in segments]

        with TemporaryDirectory(dir=source.parent, prefix="chunks-") as scratch:
            if workers == 1:
                for i in missing:
                    report(f"Preparing {label(i)}")
                    output = cut(i)
                    report(f"Transcribing {label(i)}")
                    with self._chunk_errors(label(i)):
                        result = transcribe(output)
                    output.unlink(missing_ok=True)
                    yield i, result
                return

            report(f"Transcribing {part_label}")
            pending = {}
            stop = Event()
            with ThreadPoolExecutor(workers) as pool:
                try:
                    while missing or pending:
                        while missing and len(pending) < workers:
                            i = missing.popleft()
                            output = cut(i)
                            with self._chunk_errors(label(i)):
                                pending[pool.submit(transcribe, output, stop=stop)] = (i, output)

                        done, _ = wait(pending, timeout=0.5, return_when=FIRST_COMPLETED)
                        check_current()
                        # Save successes before surfacing a sibling failure from the same batch.
                        for future in sorted(done, key=lambda f: f.exception() is not None):
                            i, output = pending.pop(future)
                            output.unlink(missing_ok=True)
                            with self._chunk_errors(label(i)):
                                result = future.result()
                            yield i, result
                finally:
                    stop.set()

    @time_execution
    def process_audio(self, abs_id, audio_urls, full_book_text=None, progress_callback=None,
                      phase_callback=None, check_current=None, commit_guard=nullcontext) -> list:
        """Checkpoint each successful chunk and hold the transcript until alignment commits."""
        def report(phase, fraction=None):
            if phase_callback:
                phase_callback(phase, fraction)

        check_current = check_current or (lambda: None)
        directory = self._job_cache(abs_id)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "manifest.json"
        # Signed URLs can change between attempts. Keep only hashes of their stable paths.
        identities = []
        for audio in audio_urls:
            url = urlsplit(audio["stream_url"])
            identities.append(hashlib.sha256(f"{url.netloc}{url.path}".encode()).hexdigest())
        provider = LocalWhisperProvider()
        backend = provider.get_name()
        manifest = {"parts": [{"identity": identity} for identity in identities],
                    "chunk_seconds": self.CHUNK_SECONDS, "backend": backend, "timeline": self.TIMELINE}
        try:
            saved = json.loads(path.read_text())
            if (saved["chunk_seconds"] == self.CHUNK_SECONDS and saved["backend"] == backend
                    and saved["timeline"] == self.TIMELINE
                    and (not identities or [part["identity"] for part in saved["parts"]] == identities)):
                for part in saved["parts"]:
                    # Replan anything this version would not have planned, such as a stuck tiny tail.
                    if "chunks" in part and ([chunk["duration"] for chunk in part["chunks"]]
                                             != self._plan(part.get("duration", 0))):
                        del part["chunks"]
                manifest = saved
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if not audio_urls:
            # An offline source can still retry alignment from a fully transcribed checkpoint.
            if not manifest["parts"] or not all(
                part.get("chunks") and all(isinstance(chunk.get("segments"), list) for chunk in part["chunks"]) for part in manifest["parts"]
            ):
                raise TranscriptionInterrupted("No audio parts are available. Check the audio source and retry.")
            audio_urls = [None] * len(manifest["parts"])
        download = directory / "source.audio"
        source = directory / "source.wav"
        if not any("chunks" in part for part in manifest["parts"]):
            # A legacy or changed manifest cannot prove that any old file belongs to this input.
            download.unlink(missing_ok=True)
            source.unlink(missing_ok=True)
        completed = self._completed_parts(abs_id, backend)
        cumulative = 0.0
        transcript = []
        # A hard stop can leave scratch audio behind. Only manifest entries are reusable.
        for scratch in directory.glob("chunks-*"):
            shutil.rmtree(scratch, ignore_errors=True)
        for index, (part, audio) in enumerate(zip(manifest["parts"], audio_urls, strict=True)):
            check_current()
            chunks = part.get("chunks")
            if chunks is None or any(not isinstance(chunk.get("segments"), list) for chunk in chunks):
                if manifest.get("source_part") != index or not source.exists():
                    report(f"Preparing audio part {index + 1} of {len(audio_urls)}")
                    # Forget any source the saved manifest names before replacing it, even a rejected one.
                    manifest.pop("source_part", None)
                    with commit_guard():
                        self._write_manifest(path, manifest)
                    try:
                        self._download_part(audio, download, check_current)
                    except requests.RequestException as exc:
                        logger.warning("Audio part %s download failed (%s)", index + 1, sanitize_exception(exc))
                        raise TranscriptionInterrupted(
                            f"Could not download audio part {index + 1} of {len(audio_urls)}. Check the source and retry."
                        ) from None
                    with download.open("rb") as handle:
                        digest = hashlib.file_digest(handle, "sha256").hexdigest()
                    cached = completed.get(digest)
                    if cached is not None:
                        download.unlink(missing_ok=True)
                        report(f"Reusing transcript for part {index + 1} of {len(audio_urls)}")
                        chunks = cached["chunks"]
                        part.update(sha256=digest, duration=cached["duration"], chunks=chunks)
                    else:
                        # Compressed sources can misreport their length and seek inexactly, so decode once.
                        staging = directory / "decoding.wav"
                        try:
                            self._decode_source(download, staging, check_current)
                            staging.replace(source)
                        except (OSError, subprocess.SubprocessError) as exc:
                            logger.warning("Audio part %s decode failed (%s)", index + 1, sanitize_exception(exc))
                            raise TranscriptionInterrupted(
                                f"Audio part {index + 1} could not be decoded. Check the source and retry."
                            ) from None
                        finally:
                            download.unlink(missing_ok=True)
                            staging.unlink(missing_ok=True)
                        manifest["source_part"] = index
                        if part.get("sha256") != digest:
                            # The file at this location changed, so its saved chunks describe other audio.
                            part["sha256"] = digest
                            part.pop("chunks", None)
                            chunks = None
                if chunks is None:
                    duration = self.get_audio_duration(source)
                    if not math.isfinite(duration) or duration <= 0:
                        source.unlink(missing_ok=True)
                        raise TranscriptionInterrupted(f"Audio part {index + 1} could not be decoded. Check the source and retry.")
                    part["duration"] = duration
                    chunks = part["chunks"] = [{"duration": planned} for planned in self._plan(duration)]
                with commit_guard():
                    self._write_manifest(path, manifest)
            part_label = f"part {index + 1} of {len(audio_urls)}"
            finished = sum(isinstance(chunk.get("segments"), list) for chunk in chunks)
            if finished and progress_callback:
                progress_callback((index + finished / len(chunks)) / len(audio_urls))
            with closing(self._transcribe_chunks(provider, source, chunks, part_label, report, check_current)) as results:
                for chunk_index, segments in results:
                    with commit_guard():
                        chunks[chunk_index]["segments"] = segments
                        self._write_manifest(path, manifest)
                    finished += 1
                    if progress_callback:
                        progress_callback((index + finished / len(chunks)) / len(audio_urls))

            offset = 0.0
            for chunk in chunks:
                check_current()
                transcript.extend(
                    {"start": segment["start"] + cumulative + offset,
                     "end": segment["end"] + cumulative + offset, "text": segment["text"]}
                    for segment in chunk["segments"]
                )
                offset += chunk["duration"]
            cumulative += offset
            if manifest.get("source_part") == index:
                source.unlink(missing_ok=True)
        return transcript

    def _is_low_quality_text(self, text: str, min_word_count: int = 3) -> bool:
        """
        Check if transcript segment text is low-quality for sync purposes.

        Low quality includes:
        - Very short segments (< min_word_count words)
        - Audio markers like [Music], [Applause], etc.
        - Empty or whitespace-only text
        - Single-word utterances (often "um", "uh", chapter numbers)

        Returns:
            True if the text is considered low quality
        """
        if not text:
            return True

        cleaned = text.strip()
        if not cleaned:
            return True

        # Check for common audio markers (case-insensitive)
        markers = [
            "[music]",
            "[applause]",
            "[laughter]",
            "[silence]",
            "[sound]",
            "[inaudible]",
            "[noise]",
            "[background]",
            "♪",
            "🎵",
        ]
        lower_text = cleaned.lower()
        for marker in markers:
            if marker in lower_text:
                return True

        # Check word count
        words = cleaned.split()
        if len(words) < min_word_count:
            return True

        return False

    def get_text_at_time(self, transcript_path, timestamp):
        """
        Get text context around a specific timestamp.
        Returns ~800 characters of context for better matching.

        Uses look-ahead/look-behind when the exact timestamp falls on
        low-quality content (pauses, music, short utterances).
        """
        try:
            data = self._get_cached_transcript(transcript_path)
            if not data:
                return None

            # Find segment containing timestamp
            target_idx = -1
            for i, seg in enumerate(data):
                if seg["start"] <= timestamp <= seg["end"]:
                    target_idx = i
                    break

            # Fallback: find closest segment
            if target_idx == -1:
                closest_dist = float("inf")
                for i, seg in enumerate(data):
                    dist = min(abs(timestamp - seg["start"]), abs(timestamp - seg["end"]))
                    if dist < closest_dist:
                        closest_dist = dist
                        target_idx = i

            if target_idx == -1:
                return None

            # Look-ahead/look-behind: If current segment has low-quality text,
            # search nearby segments for better content
            original_idx = target_idx
            if self._is_low_quality_text(data[target_idx]["text"]):
                # Prefer forward (look-ahead) slightly, but also check behind
                # Offsets in segments: try +1, +2, -1, +3, -2, +4, -3, etc.
                offsets = [1, 2, -1, 3, -2, 4, -3, 5]
                for offset in offsets:
                    alt_idx = target_idx + offset
                    if 0 <= alt_idx < len(data):
                        if not self._is_low_quality_text(data[alt_idx]["text"]):
                            logger.debug(
                                f"Look-ahead: Skipped low-quality segment at {data[original_idx]['start']:.1f}s, using segment at {data[alt_idx]['start']:.1f}s instead"
                            )
                            target_idx = alt_idx
                            break

            # Gather surrounding context (~800 chars)
            segments_indices = [target_idx]
            current_len = len(data[target_idx]["text"])
            left, right = target_idx - 1, target_idx + 1
            TARGET_LEN = 800

            while current_len < TARGET_LEN:
                added = False
                if left >= 0:
                    segments_indices.insert(0, left)
                    current_len += len(data[left]["text"])
                    left -= 1
                    added = True
                if current_len >= TARGET_LEN:
                    break
                if right < len(data):
                    segments_indices.append(right)
                    current_len += len(data[right]["text"])
                    right += 1
                    added = True
                if not added:
                    break

            raw_text = " ".join([data[i]["text"] for i in segments_indices])
            return self._clean_text(raw_text)

        except Exception as e:
            logger.error(f"Error reading transcript '{transcript_path}': {e}")
        return None

    def get_previous_segment_text(self, transcript_path, timestamp):
        """
        Get the text of the segment immediately preceding the one at timestamp.
        """
        try:
            data = self._get_cached_transcript(transcript_path)
            if not data:
                return None

            # Find segment containing timestamp
            target_idx = -1
            for i, seg in enumerate(data):
                if seg["start"] <= timestamp <= seg["end"]:
                    target_idx = i
                    break

            # If explicit match not found, find closest
            if target_idx == -1:
                closest_dist = float("inf")
                for i, seg in enumerate(data):
                    dist = min(abs(timestamp - seg["start"]), abs(timestamp - seg["end"]))
                    if dist < closest_dist:
                        closest_dist = dist
                        target_idx = i

            if target_idx > 0:
                prev_text = data[target_idx - 1]["text"]
                return self._clean_text(prev_text)

            return None

        except Exception as e:
            logger.error(f"Error getting previous segment '{transcript_path}': {e}")
            return None

    @time_execution
    def find_time_for_text(
        self, transcript_path, search_text, hint_percentage=None, char_offset=None, book_title=None
    ) -> float | None:
        """
        Find timestamp for given text using windowed fuzzy matching or pre-computed alignment map.
        """
        from rapidfuzz import fuzz

        title_prefix = f"[{sanitize_log_data(book_title)}] " if book_title else ""

        try:
            # NOTE: Alignment map lookups are now handled by AlignmentService (database-backed).
            # The synchronization layer (ABSSyncClient) should use alignment_service.find_time_for_position()
            # for precise char_offset to timestamp conversion.
            # This method now only handles fallback fuzzy text matching for legacy paths.

            # Fuzzy text matching (fallback when alignment map not available)
            data = self._get_cached_transcript(transcript_path)
            if not data:
                return None

            clean_search = self._clean_text(search_text)

            # Build windows for searching
            windows = []
            window_size = 12

            for i in range(0, len(data), window_size // 2):
                window_segments = data[i : min(i + window_size, len(data))]
                window_text = " ".join([seg["text"] for seg in window_segments])
                windows.append(
                    {
                        "start": data[i]["start"],
                        "end": window_segments[-1]["end"],
                        "text": self._clean_text(window_text),
                        "index": i,
                    }
                )

            if not windows:
                return None

            best_match = None
            best_score = 0

            # First: search near hint if provided
            if hint_percentage is not None:
                total_duration = data[-1]["end"]
                hint_start = max(0, hint_percentage - 0.15) * total_duration
                hint_end = min(1.0, hint_percentage + 0.15) * total_duration
                nearby_windows = [w for w in windows if w["start"] >= hint_start and w["start"] <= hint_end]

                for window in nearby_windows:
                    score = fuzz.token_set_ratio(clean_search, window["text"])
                    if score > best_score:
                        best_score = score
                        best_match = window

                if best_score >= self.match_threshold:
                    logger.info(
                        f"{title_prefix}Match found at {best_match['start']:.1f}s | Confidence: {best_score}% - '{sanitize_log_data(clean_search)}'"
                    )
                    return best_match["start"]

            # Second: search all windows
            for window in windows:
                score = fuzz.token_set_ratio(clean_search, window["text"])
                if score > best_score:
                    best_score = score
                    best_match = window

            if best_match and best_score >= self.match_threshold:
                logger.info(
                    f"{title_prefix}Match found at {best_match['start']:.1f}s | Confidence: {best_score}% - '{sanitize_log_data(clean_search)}'"
                )
                return best_match["start"]
            else:
                logger.warning(f"{title_prefix}No good match found (best: {best_score}% < {self.match_threshold}%)")
                return None

        except Exception as e:
            logger.error(f"{title_prefix}Error searching transcript '{transcript_path}': {e}")
        return None
