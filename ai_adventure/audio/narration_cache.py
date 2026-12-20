"""Per-save storage for completed Gemini narration recordings."""

from __future__ import annotations

from hashlib import sha256
import logging
from pathlib import Path
import threading
from uuid import uuid4
from zipfile import BadZipFile, ZIP_STORED, ZipFile


LOGGER = logging.getLogger(__name__)
_RECORDING_LIMIT = 10
_CACHE_LOCK = threading.Lock()


class NarrationCache:
    """Store each message's ordered WAV chunks as one atomic recording."""

    def __init__(self, save_db_path: Path, message_id: str, history_entry_id: int) -> None:
        directory = save_db_path.parent / "audio"
        # A player action and GM response can share a turn's message ID.
        key = sha256(f"{history_entry_id}:{message_id}".encode("utf-8")).hexdigest()
        self.path = directory / f"gemini_{key}.zip"

    def load(self, signature: str, chunk_count: int) -> tuple[str, list[bytes]] | None:
        try:
            with _CACHE_LOCK, ZipFile(self.path) as recording:
                if recording.read("signature") != signature.encode("ascii"):
                    return None
                model = recording.read("model").decode("utf-8")
                return model, [recording.read(f"{index}.wav") for index in range(chunk_count)]
        except FileNotFoundError:
            return None
        except (OSError, KeyError, BadZipFile, UnicodeDecodeError) as error:
            LOGGER.warning("Unable to read cached narration %s: %s", self.path.name, error)
            return None

    def store(self, signature: str, model: str, chunks: list[bytes]) -> None:
        directory = self.path.parent
        temporary = directory / f".{uuid4().hex}.tmp"
        with _CACHE_LOCK:
            try:
                directory.mkdir(parents=True, exist_ok=True)
                with ZipFile(temporary, "x", compression=ZIP_STORED) as recording:
                    recording.writestr("signature", signature)
                    recording.writestr("model", model)
                    for index, audio in enumerate(chunks):
                        recording.writestr(f"{index}.wav", audio)
                temporary.replace(self.path)
                recordings = sorted(
                    directory.glob("gemini_" + "[0-9a-f]" * 64 + ".zip"),
                    key=lambda path: (path.stat().st_mtime_ns, path.name),
                    reverse=True,
                )
                for expired in recordings[_RECORDING_LIMIT:]:
                    expired.unlink(missing_ok=True)
            except OSError as error:
                LOGGER.warning("Unable to save or prune cached narration: %s", error)
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError as error:
                    LOGGER.warning("Unable to remove temporary narration recording: %s", error)
