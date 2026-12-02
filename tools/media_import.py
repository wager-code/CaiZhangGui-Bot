"""Recognize user-provided attachments locally and return a review suggestion."""

import asyncio
import base64
import hashlib
import json
import os
import struct
import subprocess
import sys
import wave
from io import BytesIO
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory

from engine import RuleError


MAX_ATTACHMENT_BYTES = 12 * 1024 * 1024
MAX_ATTACHMENT_REQUEST = (MAX_ATTACHMENT_BYTES * 4 // 3) + 4000
IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".bmp": "BMP", ".webp": "WEBP"}
AUDIO_FORMATS = {".wav": "wav", ".mp3": "mp3", ".m4a": "mov", ".ogg": "ogg", ".opus": "ogg",
                 ".flac": "flac", ".silk": "silk", ".aud": "silk", ".amr": "amr"}
SILK_HEADER = b"#!SILK_V3"
MAX_AUDIO_SECONDS = 180
MODEL_NAME = "vosk-model-small-cn-0.22"


def _check_silk(contents):
    offset = len(SILK_HEADER) + int(contents.startswith(b"\x02"))
    packets = 0
    while offset < len(contents):
        if len(contents) - offset < 2:
            raise RuleError("SILK 语音帧长度缺失")
        size, = struct.unpack_from("<h", contents, offset)
        offset += 2
        if size == -1 and offset == len(contents):
            break
        if size < 0 or offset + size > len(contents):
            raise RuleError("SILK 语音帧不完整")
        packets += 1
        if packets > MAX_AUDIO_SECONDS * 50:
            raise RuleError("语音须有内容且不超过 3 分钟")
        offset += size
    if not packets:
        raise RuleError("SILK 语音没有音频帧")


def decode_attachment(kind, name, encoded):
    if (not isinstance(name, str) or not name or len(name) > 240 or name != PureWindowsPath(name).name
            or any(ord(char) < 32 or char in '<>:"/\\|?*' for char in name)):
        raise RuleError("请选择有效的附件文件名")
    extension = Path(name).suffix.lower()
    formats = {"image": IMAGE_FORMATS, "voice": AUDIO_FORMATS}.get(kind, {})
    if extension not in formats:
        raise RuleError("文件格式不支持，请选择图片或常见音频导出文件")
    if not isinstance(encoded, str) or not 1 <= len(encoded) <= MAX_ATTACHMENT_BYTES * 4 // 3:
        raise RuleError("附件为空或超过 12 MB")
    try:
        contents = base64.b64decode(encoded, validate=True)
    except ValueError as error:
        raise RuleError("附件数据格式无效") from error
    if not 1 <= len(contents) <= MAX_ATTACHMENT_BYTES:
        raise RuleError("附件为空或超过 12 MB")
    file_format = formats[extension]
    if file_format in ("silk", "amr"):
        if contents.startswith((SILK_HEADER, b"\x02" + SILK_HEADER)):
            _check_silk(contents)
            file_format = "silk"
        elif file_format != "amr" or not contents.startswith((b"#!AMR\n", b"#!AMR-WB\n")):
            raise RuleError("微信语音文件头不完整或格式不符")
    return extension, file_format, contents


async def _image_text(pixels, width, height):
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine

    language = next((value for value in OcrEngine.available_recognizer_languages
                     if value.language_tag.lower() == "zh-hans-cn"), None)
    engine = OcrEngine.try_create_from_language(language) if language else None
    if engine is None:
        raise RuntimeError("Windows 中文简体 OCR 不可用")
    with SoftwareBitmap.create_copy_from_buffer(pixels, BitmapPixelFormat.GRAY8, width, height) as bitmap:
        result = await asyncio.wait_for(engine.recognize_async(bitmap), timeout=15)
    return "\n".join(line.text for line in result.lines)


def _linux_image_text(image):
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    command = os.getenv("SIXCOUNT_TESSERACT") or "tesseract"
    try:
        result = subprocess.run([command, "stdin", "stdout", "-l", "chi_sim"], input=buffer.getvalue(),
                                capture_output=True, check=True, timeout=15)
    except subprocess.SubprocessError as error:
        raise RuntimeError("Linux 简体中文 OCR 未完成") from error
    return result.stdout.decode("utf-8").strip()


def recognize_image(path, image_format):
    from PIL import Image, ImageOps

    try:
        with Image.open(path, formats=[image_format]) as image:
            if image.width * image.height > 20_000_000 or getattr(image, "n_frames", 1) != 1:
                raise RuleError("图片须为单帧且不超过 2000 万像素")
            clean = ImageOps.exif_transpose(image).convert("L")
            clean.thumbnail((2500, 2500))
    except (OSError, Image.DecompressionBombError) as error:
        raise RuleError("图片损坏或文件内容与格式不符") from error
    if sys.platform == "linux":
        return _linux_image_text(clean)
    return asyncio.run(_image_text(clean.tobytes(), clean.width, clean.height))


def _model_path():
    explicit = os.getenv("SIXCOUNT_VOSK_MODEL")
    if explicit:
        return Path(explicit).expanduser()
    home = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
    return home / "local" / "media-models" / MODEL_NAME


def _decode_silk(path):
    if getattr(sys, "frozen", False):
        directory = Path(sys._MEIPASS) / "silk-codec"
    else:
        directory = Path(__file__).resolve().parents[1] / "local" / "silk-codec"
    explicit = os.getenv("SIXCOUNT_SILK_CODEC")
    name = "silk.exe" if sys.platform == "win32" else "silk"
    codec = Path(explicit).expanduser().resolve() if explicit else directory / name
    if not codec.is_file():
        raise RuntimeError("本机未安装 SILK 解码组件")
    output = path.with_name("silk-decoded.wav")
    try:
        subprocess.run([str(codec), "decode", str(path), "-o", str(output)], check=True, timeout=20,
                       capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as error:
        raise RuntimeError("本机 SILK 解码组件无法启动") from error
    except subprocess.SubprocessError as error:
        raise RuleError("SILK 语音无法解码") from error
    try:
        with wave.open(str(output), "rb") as audio:
            if not 1 <= audio.getnframes() <= MAX_AUDIO_SECONDS * audio.getframerate():
                raise RuleError("语音须有内容且不超过 3 分钟")
    except (OSError, EOFError, wave.Error) as error:
        raise RuleError("SILK 语音无法解码") from error
    return output


def recognize_voice(path, audio_format):
    from imageio_ffmpeg import get_ffmpeg_exe

    model_path = _model_path()
    if not (model_path / "am" / "final.mdl").is_file():
        raise RuntimeError("中文语音识别模型未安装")
    if audio_format == "silk":
        path, audio_format = _decode_silk(path), "wav"
    prepared = path.with_name("prepared.wav")
    try:
        subprocess.run([get_ffmpeg_exe(), "-nostdin", "-n", "-v", "error", "-xerror", "-protocol_whitelist", "file,pipe",
                        "-f", audio_format, "-i", str(path), "-vn", "-t", str(MAX_AUDIO_SECONDS + 1),
                        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(prepared)],
                       check=True, timeout=20, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (subprocess.SubprocessError, OSError) as error:
        raise RuleError("语音无法解码或格式与文件内容不符") from error
    with wave.open(str(prepared), "rb") as audio:
        if not 1 <= audio.getnframes() <= MAX_AUDIO_SECONDS * 16000:
            raise RuleError("语音须有内容且不超过 3 分钟")
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command.extend(["-B", "-X", "utf8", str(Path(__file__).resolve().with_name("start_sixcount.py"))])
    # Vosk on Windows opens the model with narrow paths. A separate working
    # directory lets it load relative files inside a Unicode installation path.
    try:
        result = subprocess.run([*command, "--transcribe-attachment", str(prepared)], cwd=model_path,
                                check=True, timeout=60, capture_output=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.SubprocessError as error:
        raise RuntimeError("本地语音识别未完成") from error
    return result.stdout.decode("utf-8")


def transcribe_pcm(path):
    from vosk import KaldiRecognizer, Model, SetLogLevel

    SetLogLevel(-1)
    model = Model(".")
    with wave.open(str(path), "rb") as audio:
        transcriber = KaldiRecognizer(model, 16000)
        parts = []
        while chunk := audio.readframes(4000):
            if transcriber.AcceptWaveform(chunk):
                parts.append(json.loads(transcriber.Result()).get("text", ""))
        parts.append(json.loads(transcriber.FinalResult()).get("text", ""))
    output = "\n".join(part for part in parts if part)
    sys.stdout.buffer.write(output.encode("utf-8"))


def recognize_attachment(kind, filename, encoded):
    extension, file_format, contents = decode_attachment(kind, filename, encoded)
    reader, recognize = {
        "image": ("Tesseract 中文 OCR" if sys.platform == "linux" else "Windows 中文 OCR", recognize_image),
        "voice": ("Vosk 中文语音识别", recognize_voice),
    }[kind]
    with TemporaryDirectory(prefix="sixcount-attachment-") as directory:
        path = Path(directory) / ("source" + extension)
        path.write_bytes(contents)
        try:
            transcript = recognize(path, file_format)[:20000]
            reason = "识别文本待人工核对" if transcript.strip() else "未识别出文字，请对照原附件录入"
        except RuleError:
            raise
        except (ImportError, RuntimeError, OSError):
            reader, transcript = None, ""
            reason = "当前设备的本地识别服务不可用，请对照原附件录入"
    return {"filename": filename, "sha256": hashlib.sha256(contents).hexdigest(),
            "reader": reader, "transcript": transcript, "reason": reason}
