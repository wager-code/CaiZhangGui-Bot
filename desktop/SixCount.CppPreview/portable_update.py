"""Fetch and install a signed portable release beside the running application."""

import base64
import ctypes
import hashlib
import http.client
import os
import re
import shutil
import ssl
import subprocess
import zipfile
from contextlib import closing
from pathlib import Path, PureWindowsPath
from time import monotonic, sleep
from urllib.parse import unquote_to_bytes, urlsplit
from uuid import uuid4

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from portable_release_format import PORTABLE_EXE, RUNTIME, VERSION_FILE, describe, filesystem_path, read_version, unique_json, unpack, version_key
from portable_settings import deployment_id

ENDPOINT = "/v1/updates/portable"
MAX_CATALOG = 8192
PART = 1024 * 1024
INSTALLER_FORMAT = "caizhanggui-client-installer-v1"
INSTALLER_FIELDS = {"format", "product", "version", "release", "filename", "sha256", "size"}
INSTALLER_NAMES = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\.(?:exe|msi)", re.ASCII | re.IGNORECASE)
SHA256 = re.compile(r"[0-9a-f]{64}")
CANCEL_EVENT = re.compile(r"Local\\SixCountInstaller-\{[0-9a-fA-F-]{36}\}")
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
PATH_SEGMENT = re.compile(r"(?:[A-Za-z0-9._~!$&'()*+,;=:@-]|%[0-9A-F]{2})+")


def mirror_location(value):
    """Parse an absolute HTTPS object URL without rewriting its request path."""
    if (not isinstance(value, str) or len(value) > 2048 or not value.isascii()
            or not value.startswith("https://") or re.search(r"[\x00-\x20\x7f\\?#]", value)):
        raise ValueError("invalid mirror URL")
    url = urlsplit(value)
    host, port = url.hostname, url.port
    if not host or port == 0:
        raise ValueError("invalid mirror host")
    if ":" in host:
        # urlsplit validates bracketed IPv6. Zone IDs are outside this protocol.
        if "%" in host:
            raise ValueError("invalid mirror host")
        authority = "[" + host + "]"
    else:
        if len(host) > 253 or not all(DNS_LABEL.fullmatch(label) for label in host.split(".")):
            raise ValueError("invalid mirror host")
        authority = host
    if port is not None:
        authority += ":" + str(port)
    if url.netloc.lower() != authority:
        raise ValueError("invalid mirror authority")

    parts = url.path.split("/")
    if len(parts) < 2 or parts[0] or any(part in (".", "..") or not PATH_SEGMENT.fullmatch(part)
                                         for part in parts[1:]):
        raise ValueError("invalid mirror path")
    for part in parts[1:]:
        # Retain canonical UTF-8 escapes and spaces. Reject encoded separators and aliases for ASCII path characters.
        if any(int(octet, 16) < 128 and octet != "20" for octet in re.findall(r"%([0-9A-F]{2})", part)):
            raise ValueError("invalid mirror path escape")
        if not unquote_to_bytes(part).decode("utf-8").isprintable():
            raise ValueError("invalid mirror path text")
    return host, port, url.path


def signed_bytes(body, field):
    payload = base64.b64decode(body[field], validate=True)
    signature = base64.b64decode(body["signature"], validate=True)
    if not 0 < len(payload) <= 4096 or not 0 < len(signature) <= 1024:
        raise ValueError("invalid signed document size")
    return payload, signature


def check_signature(payload, signature):
    path = Path(os.environ.get("SIXCOUNT_PORTABLE_UPDATE_PUBLIC_KEY", ""))
    if not path.is_absolute():
        return "key"
    try:
        with path.open("rb") as source:
            pem = source.read(8193)
        if len(pem) > 8192:
            return "key"
        key = serialization.load_pem_public_key(pem)
        if not isinstance(key, rsa.RSAPublicKey) or not 2048 <= key.key_size <= 8192:
            return "key"
    except (OSError, ValueError, UnsupportedAlgorithm):
        return "key"
    try:
        key.verify(signature, payload, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        return "signature"
    return None


class PortableUpdate:
    def __init__(self, desktop, data_root=None):
        self.desktop = desktop
        self.reset()
        self.root = Path(__file__).resolve().parents[2]
        self.data_root = data_root or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "SixCountRobot"

    def reset(self):
        self.release = None
        self.installer_release = None

    def _get(self, suffix, mime, read, *, missing=None, conflict=None):
        desktop = self.desktop
        connection = http.client.HTTPSConnection(desktop.host, desktop.port, context=desktop.context, timeout=12)
        try:
            connection.request("GET", desktop.base_path + ENDPOINT + suffix,
                               headers={"Authorization": "Bearer " + desktop.token, "Accept": mime})
            with connection.getresponse() as reply:
                if reply.status in (401, 403):
                    return {"status": "denied"}
                if reply.status == 404:
                    return {"status": missing or ("changed" if suffix else "unavailable")}
                if reply.status == 409 and conflict:
                    return {"status": conflict}
                if reply.status in (408, 425, 429) or reply.status >= 500:
                    return {"status": "offline"}
                if reply.status != 200 or reply.headers.get_content_type() != mime:
                    return {"status": "invalid"}
                return read(reply)
        except (OSError, http.client.HTTPException):
            return {"status": "offline"}
        finally:
            connection.close()

    def check(self):
        self.reset()
        marker = self.root / VERSION_FILE
        try:
            with marker.open("rb") as file:
                current = read_version(file.read(513))
        except (OSError, ValueError):
            return {"status": "version"}

        def verify(reply):
            try:
                raw = reply.read(MAX_CATALOG + 1)
                if len(raw) > MAX_CATALOG:
                    return {"status": "invalid"}
                catalog = unique_json(raw)
                if catalog == {"release": None}:
                    return {"status": "current", "current": current}
                if not isinstance(catalog, dict) or catalog.keys() != {"release", "signature"}:
                    return {"status": "invalid"}
                payload, signature = signed_bytes(catalog, "release")
            except (TypeError, ValueError):
                return {"status": "invalid"}
            if error := check_signature(payload, signature):
                return {"status": error}
            try:
                release = describe(payload)
            except (TypeError, ValueError):
                return {"status": "invalid"}
            target, installed = version_key(release["version"]), version_key(current)
            if target == installed:
                self.installer_release = release
                return {"status": "current", "current": current, "installer_eligible": True}
            if target < installed:
                return {"status": "current", "current": current}
            self.release = self.installer_release = release
            return {"status": "available", "current": current, "version": release["version"], "size": release["size"]}

        return self._get("", "application/json", verify)

    def _download(self, archive, release):
        digest_path = "/" + release["sha256"]

        def read_mirror(reply):
            try:
                raw = reply.read(MAX_CATALOG + 1)
                if len(raw) > MAX_CATALOG:
                    raise ValueError("oversized mirror response")
                data = unique_json(raw)
                if isinstance(data, dict) and data.keys() == {"available"} and data["available"] is False:
                    return {"status": "no_mirror"}
                if (not isinstance(data, dict) or data.keys() != {"available", "url", "sha256", "size"}
                        or data["available"] is not True or data["sha256"] != release["sha256"]
                        or type(data["size"]) is not int or data["size"] != release["size"]):
                    raise ValueError("mirror does not match the signed release")
                return {"status": "ok", "location": mirror_location(data["url"])}
            except (TypeError, ValueError):
                return {"status": "mirror_metadata"}

        choice = self._get(digest_path + ".mirror", "application/json", read_mirror, missing="no_mirror")
        if choice["status"] == "no_mirror":
            return self._get(digest_path + ".zip", "application/zip",
                             lambda reply: self._save(reply, archive, release))
        if choice["status"] == "invalid":
            return {"status": "mirror_metadata"}
        if choice["status"] != "ok":
            return choice

        return self._fetch_object(choice["location"], archive, release, ("application/zip", "application/octet-stream"))

    def _installer(self):
        release = self.installer_release
        if not release:
            return {"status": "installer_unavailable"}

        def read_installer(reply):
            try:
                raw = reply.read(MAX_CATALOG + 1)
                if len(raw) > MAX_CATALOG:
                    raise ValueError("oversized installer response")
                data = unique_json(raw)
                if isinstance(data, dict) and data.keys() == {"available"} and data["available"] is False:
                    return {"status": "installer_unavailable"}
                if (not isinstance(data, dict) or data.keys() != {"available", "url", "manifest", "signature"}
                        or data["available"] is not True):
                    raise ValueError("invalid installer response")
                payload, signature = signed_bytes(data, "manifest")
                if error := check_signature(payload, signature):
                    return {"status": error}
                manifest = unique_json(payload.decode("utf-8"))
                if (not isinstance(manifest, dict) or manifest.keys() != INSTALLER_FIELDS
                        or manifest["format"] != INSTALLER_FORMAT or manifest["product"] != "robot"
                        or manifest["version"] != release["version"] or manifest["release"] != release["sha256"]
                        or not isinstance(manifest["sha256"], str) or not SHA256.fullmatch(manifest["sha256"])
                        or type(manifest["size"]) is not int or not 0 < manifest["size"] <= 1024**3):
                    raise ValueError("installer does not match the signed release")
                name = manifest["filename"]
                if not isinstance(name, str) or not INSTALLER_NAMES.fullmatch(name) or PureWindowsPath(name).is_reserved():
                    raise ValueError("invalid installer filename")
                location = mirror_location(data["url"])
                if location[2].rsplit("/", 1)[-1] != name:
                    raise ValueError("installer name does not match the URL")
            except (TypeError, ValueError):
                return {"status": "installer_metadata"}
            return {"status": "available", "manifest": manifest, "location": location,
                    "manifest_id": hashlib.sha256(payload).hexdigest()}

        result = self._get("/" + release["sha256"] + ".installer", "application/json", read_installer,
                           missing="installer_unavailable", conflict="changed")
        return {"status": "installer_metadata"} if result["status"] == "invalid" else result

    def installer_check(self):
        result = self._installer()
        if result["status"] != "available":
            return result
        return {"status": "available", "manifest_id": result["manifest_id"],
                "filename": result["manifest"]["filename"], "size": result["manifest"]["size"]}

    def installer_download(self, directory, manifest_id, event):
        if not isinstance(event, str) or not CANCEL_EVENT.fullmatch(event):
            return {"status": "input"}
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32.dll", use_last_error=True)
        kernel.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.OpenEventW.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenEventW(0x00100000, False, event)  # SYNCHRONIZE
        if not handle:
            return {"status": "input"}

        def cancelled():
            return kernel.WaitForSingleObject(handle, 0) == 0  # WAIT_OBJECT_0

        try:
            if cancelled():
                return {"status": "cancelled"}
            selected = self._installer()  # Recheck permission and the selected manifest after the save picker.
            if cancelled():
                return {"status": "cancelled"}
            if selected["status"] != "available":
                return selected
            if selected["manifest_id"] != manifest_id:
                return {"status": "changed"}
            target = Path(directory)
            if not target.is_absolute() or not target.is_dir():
                return {"status": "storage"}
            target = target.resolve(strict=True)
            manifest = selected["manifest"]
            name = Path(manifest["filename"])
            folder = filesystem_path(target)
            temporary = folder / f".caizhanggui-{uuid4().hex}.part"
            try:
                outcome = self._fetch_object(selected["location"], temporary, manifest,
                    ("application/octet-stream", "application/x-msdownload", "application/x-msi",
                     "application/vnd.microsoft.portable-executable"), cancelled=cancelled, timeout=1800)
                if outcome["status"] != "ok":
                    return outcome
                # Windows rename without replacement preserves any similarly named download.
                for number in range(1, 1001):
                    if cancelled():
                        return {"status": "cancelled"}
                    filename = name.name if number == 1 else f"{name.stem} ({number}){name.suffix}"
                    try:
                        temporary.rename(folder / filename)
                    except FileExistsError:
                        continue
                    return {"status": "saved", "path": str(target / filename)}
                return {"status": "storage"}
            finally:
                temporary.unlink(missing_ok=True)
        except OSError:
            return {"status": "storage"}
        finally:
            kernel.CloseHandle(handle)

    @staticmethod
    def _fetch_object(location, archive, release, types, *, cancelled=None, timeout=420):
        host, port, path = location
        try:
            # Use a separate TLS connection with no desktop session headers and no redirect handling.
            if cancelled and cancelled():
                return {"status": "cancelled"}
            with closing(http.client.HTTPSConnection(host, port, context=ssl.create_default_context(),
                                                     timeout=12)) as connection:
                connection.request("GET", path, headers={"Accept": types[0]})
                with connection.getresponse() as reply:
                    if cancelled and cancelled():
                        return {"status": "cancelled"}
                    if reply.status != 200 or reply.headers.get_content_type() not in types:
                        return {"status": "mirror_download"}
                    outcome = PortableUpdate._save(reply, archive, release, cancelled=cancelled, timeout=timeout)
                    return {"status": "mirror_download"} if outcome["status"] == "offline" else outcome
        except (OSError, http.client.HTTPException):
            return {"status": "cancelled" if cancelled and cancelled() else "mirror_download"}

    def install(self):
        release, self.release = self.release, None
        if not release:
            return {"status": "changed"}
        try:
            deployment = deployment_id(self.root)
        except (OSError, ValueError):
            return {"status": "package"}
        # The program need not share the deeper account-data namespace.
        # Short paths keep Windows native Python extensions loadable on older systems.
        location = self.data_root / "portable-versions"
        if deployment and self.data_root.name == deployment and self.data_root.parent.name == "deployments":
            location = self.data_root.parents[1] / "v"
        root = filesystem_path(location)
        try:
            if any(folder.is_symlink() or folder.is_junction() for folder in (root.parent, root)):
                return {"status": "storage"}
            root.mkdir(parents=True, exist_ok=True)
            work = root / f"download-{uuid4().hex}"
            work.mkdir()
            name = f"{release['version']}-{uuid4().hex[:8]}"
            stage_name = "." + uuid4().hex[:len(name) - 1]
            program = root / stage_name
            staged = False
            try:
                archive = work / "package.zip"
                outcome = self._download(archive, release)
                if outcome["status"] != "ok":
                    return outcome
                program.mkdir()
                staged = True
                try:
                    with zipfile.ZipFile(archive) as zipped:
                        unpack(zipped, program, release["version"])
                    if deployment_id(program) != deployment or not self._runtime_works(location / stage_name):
                        return {"status": "package"}
                except (ValueError, RuntimeError, NotImplementedError, zipfile.BadZipFile):
                    return {"status": "package"}
                # Each successful install gets a fresh directory. Earlier versions remain independently launchable.
                target = root / name
                for delay in (0.1, 0.25, 0.5, 1, None):
                    try:
                        program.rename(target)
                        break
                    except OSError as error:
                        # Windows can still have a validated program file open briefly.
                        if delay is None or getattr(error, "winerror", None) not in (5, 32, 33):
                            raise
                        sleep(delay)
                staged = False
            finally:
                shutil.rmtree(work, ignore_errors=True)
                if staged:
                    shutil.rmtree(program, ignore_errors=True)
        except OSError:
            return {"status": "storage"}
        return {"status": "installed", "version": release["version"], "entry": str(location / name / PORTABLE_EXE)}

    @staticmethod
    def _runtime_works(root):
        runtime = root / RUNTIME / "python.exe"
        try:
            result = subprocess.run([str(runtime), "-I", "-B", "-c",
                "import ssl; from cryptography.hazmat.primitives.asymmetric import rsa; ssl.create_default_context()"],
                cwd=runtime.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=20)
            return result.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    @staticmethod
    def _save(reply, archive, release, *, cancelled=None, timeout=420):
        size = release["size"]
        if reply.getheader("Content-Length") != str(size) or reply.getheader("Transfer-Encoding") is not None:
            return {"status": "integrity"}
        digest = hashlib.sha256()
        received = 0
        deadline = monotonic() + timeout
        try:
            output = archive.open("xb")
        except OSError:
            return {"status": "storage"}
        with output:
            while received < size:
                if cancelled and cancelled():
                    return {"status": "cancelled"}
                if monotonic() >= deadline:
                    return {"status": "offline"}
                data = reply.read1(min(size - received, PART))
                if cancelled and cancelled():
                    return {"status": "cancelled"}
                if not data:
                    return {"status": "integrity"}
                digest.update(data)
                received += len(data)
                try:
                    output.write(data)
                except OSError:
                    return {"status": "storage"}
        return {"status": "ok" if digest.hexdigest() == release["sha256"] else "integrity"}
