"""Windows first-run connection settings for a provisioned portable deployment."""

import base64
import ctypes
import json
import os
import re
import sys
from ctypes import wintypes
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from portable_release_format import DEPLOYMENT_FILE


PROGRAM = Path(__file__).resolve().parents[2]
DEFAULT_DESKTOP_URL = "https://robot.6syun.cn"
CAPTURE_PROFILE = "capture-connection.json"
PACKAGED_UPDATE_KEY = "portable-update-public-key.pub"
OPTIONS = ("replies", "text_ai")
IMAGE_KINDS = ("handwritten", "general")
CONNECTION_ENV = ("SIXCOUNT_DESKTOP_SERVER_URL", "SIXCOUNT_DESKTOP_ROBOT", "SIXCOUNT_ROBOT_SERVER_URL",
                  "SIXCOUNT_ROBOT_DEVICE_TOKEN", "SSL_CERT_FILE", "SIXCOUNT_PORTABLE_UPDATE_PUBLIC_KEY",
                  "SIXCOUNT_ROBOT_ENABLE_IMAGE_ORDERS", "SIXCOUNT_ROBOT_ENABLE_TEXT_AI", "SIXCOUNT_ROBOT_ENABLE_REPLIES",
                  "SIXCOUNT_ROBOT_IMAGE_KIND")


class SetupError(ValueError):
    pass


def read_object(path):
    with path.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("oversized connection configuration")
    record = json.loads(raw)
    if not isinstance(record, dict):
        raise ValueError("invalid connection configuration")
    return record


def deployment_id(root=PROGRAM):
    try:
        value = read_object(root / DEPLOYMENT_FILE)
    except FileNotFoundError:
        return None
    marker = value.get("deployment_id")
    if set(value) != {"deployment_id"} or not isinstance(marker, str) or not re.fullmatch("[0-9a-f]{32}", marker):
        raise SetupError("deployment")
    return marker


def state_root(marker):
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "SixCountRobot" / "deployments"
    return base / marker


def check_network(data):
    address = data.get("address", "").strip() or DEFAULT_DESKTOP_URL
    try:
        origin = urlsplit(address)
        if (not address.isascii() or len(address) > 512 or re.search(r'[\s\x00-\x1f\\?#]', address)
                or origin.scheme != "https" or not origin.hostname or origin.username is not None
                or origin.password is not None or origin.path not in ("", "/")
                or origin.port == 0):
            raise ValueError("invalid origin")
    except ValueError as error:
        raise SetupError("address") from error
    fields = {"address": "https://" + origin.netloc.lower()}
    for key in ("ca", "update_key"):
        value = data.get(key, "").strip()
        if value and (len(value) > 1024 or not Path(value).is_absolute() or not Path(value).is_file()):
            raise SetupError(key)
        fields[key] = value
    return fields


def check_fields(data):
    fields = check_network(data)
    robot = data["robot"].strip()
    if not re.fullmatch(r"[A-Za-z0-9_.:@-]{1,120}", robot):
        raise SetupError("robot")
    fields["robot"] = robot
    desktop_account = data.get("desktop_account", "").strip().casefold()
    if desktop_account and (len(desktop_account) > 64 or any(ord(char) < 32 for char in desktop_account)):
        raise SetupError("profile")
    fields["desktop_account"] = desktop_account
    image_kind = data.get("image_kind", "handwritten")
    if image_kind not in IMAGE_KINDS:
        raise SetupError("image_kind")
    fields["image_kind"] = image_kind
    for key in OPTIONS:
        value = data.get(key, False)
        if type(value) is not bool:
            raise SetupError("profile")
        fields[key] = value
    return fields


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def dpapi(payload, binding, *, decrypt=False):
    data = ctypes.create_string_buffer(payload)
    entropy = ctypes.create_string_buffer(binding)
    items = [Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
             for value, buffer in ((payload, data), (binding, entropy))]
    result = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    api = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    api.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob), ctypes.c_void_p,
                    ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    api.restype = wintypes.BOOL
    if not api(ctypes.byref(items[0]), None, ctypes.byref(items[1]), None, None, 1, ctypes.byref(result)):
        raise SetupError("credential")
    free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(result.data, 0, result.size)
        free(result.data)


def binding(marker, fields):
    identity = [marker, fields["address"], fields["robot"], fields["ca"]]
    if fields["desktop_account"]:
        identity.append(fields["desktop_account"])
    return json.dumps(identity).encode("utf-8")


def read_connection(marker, directory):
    try:
        try:
            saved = read_object(directory / CAPTURE_PROFILE)
        except FileNotFoundError:
            saved = read_object(directory / "connection.json")
        # Check the exact pinned origin before loading any of the old trust or credential fields.
        address = check_network({"address": saved["address"]})["address"]
        if address not in (DEFAULT_DESKTOP_URL, DEFAULT_DESKTOP_URL + ":443"):
            return None, ""
        fields = check_fields(saved)
        protected = base64.b64decode(saved["protected_credential"], validate=True)
        token = dpapi(protected, binding(marker, fields), decrypt=True)
        if re.fullmatch(rb"rz_[A-Za-z0-9_-]{43}", token):
            return fields, token.decode("ascii")
    except (OSError, AttributeError, KeyError, TypeError, ValueError):
        pass
    return None, ""


def write_profile(path, values):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(".connection-" + uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(values, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def save_profile(marker, directory, request):
    saved, previous = read_connection(marker, directory)
    network = {key: saved[key] for key in ("address", "ca", "update_key")} if saved else check_network({})
    values = check_fields(request | network)
    token = request.get("credential", "").strip()
    if not token:
        if (saved is None or saved["robot"] != values["robot"]
                or saved["desktop_account"] not in ("", values["desktop_account"])):
            raise SetupError("credential")
        token = previous
    if not re.fullmatch(r"rz_[A-Za-z0-9_-]{43}", token):
        raise SetupError("credential")
    protected = dpapi(token.encode("ascii"), binding(marker, values))
    values["protected_credential"] = base64.b64encode(protected).decode("ascii")
    write_profile(directory / CAPTURE_PROFILE, values)
    values.pop("protected_credential")
    return values


def worker_data_root():
    # Read the marker before worker startup. A damaged marker or profile never uses inherited connection values.
    marker = deployment_id()
    if marker is None:
        return None
    for key in CONNECTION_ENV:
        os.environ.pop(key, None)
    directory = state_root(marker)
    values, token = read_connection(marker, directory)
    values = values or check_network({})
    os.environ["SIXCOUNT_DESKTOP_SERVER_URL"] = DEFAULT_DESKTOP_URL
    if token:
        os.environ.update({"SIXCOUNT_DESKTOP_ROBOT": values["robot"],
                           "SIXCOUNT_ROBOT_SERVER_URL": DEFAULT_DESKTOP_URL, "SIXCOUNT_ROBOT_DEVICE_TOKEN": token,
                           "SIXCOUNT_ROBOT_ENABLE_IMAGE_ORDERS": "1",
                           "SIXCOUNT_ROBOT_IMAGE_KIND": values["image_kind"],
                           "SIXCOUNT_ROBOT_ENABLE_TEXT_AI": "1" if values["text_ai"] else "0",
                           "SIXCOUNT_ROBOT_ENABLE_REPLIES": "1" if values["replies"] else "0"})
    if values["ca"]:
        os.environ["SSL_CERT_FILE"] = values["ca"]
    release_key = PROGRAM / PACKAGED_UPDATE_KEY
    if release_key.is_file() or values["update_key"]:
        os.environ["SIXCOUNT_PORTABLE_UPDATE_PUBLIC_KEY"] = str(release_key) if release_key.is_file() else values["update_key"]
    return directory


def main():
    for line in sys.stdin:
        try:
            marker = deployment_id()
            if marker is None:
                raise SetupError("deployment")
            directory = state_root(marker)
            request = json.loads(line)
            if request["op"] == "read":
                values, _ = read_connection(marker, directory)
                result = {"status": "ok", "profile": values}
            elif request["op"] == "save":
                result = {"status": "ok", "profile": save_profile(marker, directory, request)}
            else:
                result = {"status": "profile"}
        except SetupError as error:
            result = {"status": str(error)}
        except (OSError, AttributeError, KeyError, TypeError, ValueError):
            result = {"status": "profile"}
        print(json.dumps(result, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
