"""Read scoped group images from the cache or the SDK and OCR them on Windows."""

import sys
from pathlib import Path
from queue import Empty
from tempfile import TemporaryDirectory
from time import time

from wechatbot_api import FrameworkError
from wechatauto.media import MediaDownloader

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from engine import RuleError
from tools.media_import import IMAGE_FORMATS, MAX_ATTACHMENT_BYTES, recognize_image
from robot_outbox import MAX_ORIGINAL_IMAGE_BYTES


def read_cached_order_image(db, room, row, work):
    return _read_cache(db, room, row, work, _read_for_ocr)


def _read_for_ocr(path):
    return _transcribe(path, IMAGE_FORMATS.get(path.suffix.lower()))


def _original_bytes(data):
    return data if 0 < len(data) <= MAX_ORIGINAL_IMAGE_BYTES and data.startswith(
        (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) else None


class OriginalImageDownloader(MediaDownloader):
    def _write_decrypted(self, data, stem, save_dir):
        # Do not let the SDK transcode non-PNG/JPEG cache formats in original-image mode.
        if _original_bytes(data) is not None:
            return super()._write_decrypted(data, stem, save_dir)
        return None


def read_original_order_image(db, room, row, work):
    def read(path):
        if 0 < path.stat().st_size <= MAX_ORIGINAL_IMAGE_BYTES:
            return _original_bytes(path.read_bytes())
        return None

    return _read_cache(db, room, row, work, read, downloader=OriginalImageDownloader, tier="original")


def _read_cache(db, room, row, work, read, *, downloader=None, tier="full"):
    local_id, shard = row.get("local_id"), row.get("shard")
    if type(local_id) is not int or local_id <= 0 or not isinstance(shard, str) or not shard:
        return None
    try:
        with TemporaryDirectory(prefix="order-image-", dir=work) as folder:
            download = (downloader or MediaDownloader)(db, save_dir=folder, image_key_scan_timeout=2.0)
            media = download.download_image(room, local_id, tier=tier, shard=shard)
            if not media:
                return None
            path = Path(media).resolve()
            if path.is_relative_to(Path(folder).resolve()):
                return read(path)
    except (ImportError, OSError, RuleError, RuntimeError, TimeoutError, ValueError):
        pass
    return None


def _transcribe(path, image_format):
    if image_format not in IMAGE_FORMATS.values() or not 0 < path.stat().st_size <= MAX_ATTACHMENT_BYTES:
        return None
    transcript = recognize_image(path, image_format).strip()
    return transcript if len(transcript) <= 20000 else None


class NativeOrderImages:
    """Keep session-bound media references until the local database confirms the message ID."""

    def __init__(self):
        self.messages = {}
        self.requests = {}
        self.ready = {}

    def clear(self):
        for event in self.ready.values():
            event.media.release()
        self.messages.clear()
        self.requests.clear()
        self.ready.clear()

    def collect(self, subscription, account, rooms):
        cutoff = time() - 55
        self.messages = {key: event for key, event in self.messages.items()
                         if key[0] in rooms and event.observed_at >= cutoff}
        self.requests = {key: event for key, event in self.requests.items()
                         if key[0] in rooms and event.observed_at >= cutoff}
        for key in list(self.ready):
            if key not in self.requests:
                self.ready.pop(key).media.release()
        for _ in range(128):
            try:
                event = subscription.get(timeout=0)
            except (Empty, StopIteration):
                return
            key = event.chat_id, event.native_message_id
            if event.account_id == account and key[0] in rooms and key[1]:
                if (event.kind == "message" and event.content_type == "image" and event.sender_id != account
                        and event.content.get("media_state") == "pending" and len(self.messages) < 128):
                    self.messages.setdefault(key, event)
                expected = self.requests.get(key)
                if (event.kind == "media_update" and expected is not None and event.media is not None
                        and event.content.get("message_event_id") == expected.event_id and key not in self.ready):
                    self.ready[key] = event
                    continue
            if event.media is not None:
                event.media.release()

    def request(self, session, key, sender, admit, *, original=False):
        event = self.messages.get(key)
        if (event is None or event.sender_id not in (None, sender)
                or (original and event.content.get("image_quality") != "original") or not admit()):
            return
        self.messages.pop(key)
        self.requests[key] = event
        try:
            session.request_media(event, timeout=3)
        except (FrameworkError, OSError, RuntimeError):
            pass

    def consume(self, key, *, original=False):
        event = self.ready.pop(key, None)
        if event is None:
            return None
        source = self.requests.pop(key, None)
        try:
            if original:
                if (source is not None and source.content.get("image_quality") == "original"
                        and 0 < event.media.path.stat().st_size <= MAX_ORIGINAL_IMAGE_BYTES):
                    return _original_bytes(event.media.read())
                return None
            return _transcribe(event.media.path, event.content["media_metadata"]["format"])
        except (FrameworkError, KeyError, TypeError, ImportError, OSError, RuleError, RuntimeError, TimeoutError, ValueError):
            return None
        finally:
            event.media.release()
