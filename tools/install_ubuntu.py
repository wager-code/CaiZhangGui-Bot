"""Install or check the independent SixCount service on Ubuntu."""

import argparse
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SOURCE / "src"), str(SOURCE)]

CONFIG = Path("/etc/sixcount")
PROGRAM = Path("/opt/sixcount")
DATA = Path("/srv/sixcount-data")
RUNTIME = Path("/var/lib/sixcount")
UNIT = Path("/etc/systemd/system/sixcount.service")
BASELINE = PROGRAM / "baseline"
PYTHON = PROGRAM / "venv/bin/python"
LEDGER = DATA / "sixcount.sqlite3"
RELEASES = RUNTIME / "releases"
PLAN = CONFIG / "install.json"
TLS = CONFIG / "backend"
BACKEND_NAME = "sixcount-backend.internal"
FONT = Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")
PORTS = {"dashboard": 8765, "portal": 8766, "worker": 8770}
REGIONS = ("Macau", "OldMacau", "HK")
ID = re.compile(r"[A-Za-z0-9_.-]{1,120}\Z")
DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


def domain(value):
    if isinstance(value, str) and value.isascii():
        name = value.strip().lower()
        labels = name.split(".")
        if (len(labels) >= 2 and len(name) <= 253 and not labels[-1].isdigit()
                and all(DOMAIN_LABEL.fullmatch(part) for part in labels)):
            return name
    raise ValueError("域名须填写完整主机名，省略协议、端口和路径")


def wechat_id(value, field, *, optional=False):
    if optional and value == "":
        return ""
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError(f"{field}格式无效")
    return value


def read_plan(path):
    if path.stat().st_size > 64 * 1024:
        raise ValueError("部署配置过大")
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    fields = {"ledger_domain", "worker_domain", "robot_account", "groups", "desktop_username", "release_public_key", "ports"}
    if not isinstance(raw, dict) or raw.keys() - fields:
        raise ValueError("部署配置包含不支持的字段")
    ledger, worker = domain(raw.get("ledger_domain")), domain(raw.get("worker_domain"))
    if ledger == worker:
        raise ValueError("查账和连接接口须使用不同的域名")
    robot = wechat_id(raw.get("robot_account"), "机器人微信标识")
    username = wechat_id(raw.get("desktop_username", "sixcount-client"), "客户端用户名")
    if len(username) > 64:
        raise ValueError("客户端用户名最多 64 位")
    groups = raw.get("groups")
    if not isinstance(groups, list) or not 1 <= len(groups) <= 100:
        raise ValueError("请配置 1 至 100 个群绑定")
    accepted, names, addresses = [], set(), set()
    for row in groups:
        if not isinstance(row, dict) or row.keys() - {"name", "wechat_id", "region", "query_user", "rate_agent"}:
            raise ValueError("群绑定包含不支持的字段")
        name = row.get("name")
        identifier = row.get("wechat_id")
        region = row.get("region", "Macau")
        if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 100 or not name.isprintable()
                or not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,110}@chatroom", identifier)
                or region not in REGIONS):
            raise ValueError("群名称、微信群 ID 或地区格式无效")
        name = name.strip()
        if name in names or identifier in addresses:
            raise ValueError("群名称和微信群 ID 必须各自唯一")
        names.add(name)
        addresses.add(identifier)
        accepted.append({"name": name, "wechat_id": identifier, "region": region,
                         "query_user": wechat_id(row.get("query_user", ""), "查询人", optional=True),
                         "rate_agent": wechat_id(row.get("rate_agent", ""), "费率代理", optional=True)})
    chosen = raw.get("ports", {})
    if not isinstance(chosen, dict) or chosen.keys() - PORTS.keys():
        raise ValueError("本机端口配置无效")
    ports = PORTS | chosen
    if any(type(port) is not int or not 1024 <= port <= 65535 for port in ports.values()) or len(set(ports.values())) != 3:
        raise ValueError("三个本机端口须在 1024 至 65535 范围内且互不重复")
    key = raw.get("release_public_key")
    if key is not None:
        if not isinstance(key, str) or not key.strip():
            raise ValueError("发布公钥须填写 PEM 文件路径或 null")
        key = (path.resolve().parent / key).resolve(strict=True)
        if not key.is_file() or key.stat().st_size > 16384:
            raise ValueError("发布公钥文件无效")
    return {"ledger_domain": ledger, "worker_domain": worker, "robot_account": robot,
            "desktop_username": username, "groups": accepted, "ports": ports}, key


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_once(path, data, *, mode=0o600, group=0):
    if path.is_symlink():
        raise ValueError(f"不能使用符号链接 {path}")
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError(f"现有文件与安装配置不同，请检查 {path}")
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".sixcount-", delete=False) as temp:
        source = Path(temp.name)
        try:
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
            os.fchown(temp.fileno(), 0, group)
            os.fchmod(temp.fileno(), mode)
            os.link(source, path)
        finally:
            source.unlink(missing_ok=True)


def directory(path, *, user=0, group=0, mode=0o750):
    if path.is_symlink():
        raise ValueError(f"不能使用符号链接 {path}")
    path.mkdir(parents=True, exist_ok=True)
    os.chown(path, user, group)
    path.chmod(mode)


def preflight(plan):
    import pwd

    if PLAN.is_file() and not PLAN.is_symlink():
        if read_json(PLAN) != plan:
            raise ValueError("现有六叔安装使用另一份配置，本命令保留原安装和账本")
        return
    for path in (CONFIG, PROGRAM, DATA, RUNTIME, UNIT, Path("/usr/lib/systemd/system/sixcount.service")):
        if os.path.lexists(path):
            raise ValueError(f"发现未受安装器管理的现有路径 {path}，请先核对原部署")
    try:
        pwd.getpwnam("sixcount")
    except KeyError:
        pass
    else:
        raise ValueError("本机已有 sixcount 用户，请先核对原部署")
    for service, port in plan["ports"].items():
        with socket.socket() as test:
            try:
                test.bind(("127.0.0.1", port))
            except OSError as error:
                raise ValueError(f"本机 {service} 端口 {port} 已占用") from error


def certificate(group):
    import ipaddress
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    if TLS.is_dir() and not TLS.is_symlink():
        return
    ca = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    today = datetime.now(timezone.utc)
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "SixCount private backend CA")])

    def signed(subject, key, authority):
        builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(today - timedelta(hours=1))
                   .not_valid_after(today + timedelta(days=3650))
                   .add_extension(x509.BasicConstraints(ca=authority, path_length=0 if authority else None), critical=True)
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.public_key()), critical=False)
                   .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=not authority,
                       data_encipherment=False, key_agreement=False, key_cert_sign=authority, crl_sign=authority,
                       encipher_only=False, decipher_only=False), critical=True))
        if not authority:
            builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(BACKEND_NAME),
                x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))]), critical=False)
            builder = builder.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        return builder.sign(ca, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)

    with tempfile.TemporaryDirectory(dir=CONFIG, prefix="backend-") as temp:
        output = Path(temp) / "tls"
        directory(output, group=group)
        write_once(output / "ca.pem", signed(issuer, ca, True), mode=0o644, group=group)
        write_once(output / "cert.pem", signed(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, BACKEND_NAME)]), leaf, False),
                   mode=0o644, group=group)
        write_once(output / "key.pem", leaf.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                         serialization.NoEncryption()), mode=0o640, group=group)
        output.rename(TLS)


def bootstrap_ledger(plan, identity):
    from sixcount_ledger import Ledger
    from tools.desktop_accounts import provision

    ledger = Ledger(LEDGER)
    bindings = []
    for group in plan["groups"]:
        with ledger.connect() as db:
            prior = db.execute("SELECT id FROM chat WHERE wechat_id=? AND kind='group'", (group["wechat_id"],)).fetchone()
        number = prior["id"] if prior else ledger.save_chat(group["name"], "group", group["region"], enabled=True,
            wechat_id=group["wechat_id"], reply=True, operator_id=group["query_user"], rate_editor_id=group["rate_agent"])
        bindings.append(number)
    with ledger.connect() as db:
        exists = db.execute("SELECT 1 FROM desktop_account WHERE username=?", (identity["username"],)).fetchone()
    if not exists:
        provision(ledger, identity["username"], identity["password"], plan["robot_account"], bindings)
    return bindings


def nginx_configs(ports):
    verification = f"""proxy_ssl_server_name on;
proxy_ssl_name {BACKEND_NAME};
proxy_ssl_trusted_certificate {TLS}/ca.pem;
proxy_ssl_verify on;
"""
    portal = verification + f"""location / {{
    proxy_pass https://127.0.0.1:{ports['portal']};
    proxy_set_header Host $http_host;
    proxy_set_header Origin $http_origin;
}}
"""
    paths = ("^~ /v1/account/", "^~ /v1/desktop/", "= /v1/status", "= /v1/updates/windows", "^~ /v1/updates/windows/")
    worker = verification + "\n".join(f"location {path} {{ proxy_pass https://127.0.0.1:{ports['worker']}; }}" for path in paths)
    return portal, worker + "\nlocation / { return 404; }\n"


def systemd_unit():
    return f"""[Unit]
Description=SixCount server and release supervisor
After=network.target

[Service]
Type=simple
User=sixcount
Group=sixcount
EnvironmentFile={CONFIG}/service.env
WorkingDirectory={BASELINE}
ExecStart={PYTHON} -B -X utf8 {BASELINE}/tools/release_service.py --root {RELEASES} --config {CONFIG}/server.json
Restart=on-failure
RestartSec=4
TimeoutStopSec=35
KillMode=control-group
UMask=0077
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths={DATA} {RUNTIME}

[Install]
WantedBy=multi-user.target
"""


def install(plan, key):
    import pwd
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from tools.online_release import SERVER_ENTRIES

    signing = key.read_bytes() if key else None
    if signing is not None:
        public = serialization.load_pem_public_key(signing)
        if not isinstance(public, rsa.RSAPublicKey) or public.key_size < 2048:
            raise ValueError("请使用至少 2048 位 RSA 发布公钥")
    if not CONFIG.exists():
        with tempfile.TemporaryDirectory(dir=CONFIG.parent, prefix="sixcount-config-") as temp:
            prepared = Path(temp) / "config"
            directory(prepared, mode=0o700)
            write_once(prepared / PLAN.name, json_bytes(plan))
            prepared.rename(CONFIG)
    try:
        owner = pwd.getpwnam("sixcount")
    except KeyError:
        subprocess.run(["useradd", "--system", "--user-group", "--no-create-home", "--home-dir", "/nonexistent",
                        "--shell", "/usr/sbin/nologin", "sixcount"], check=True)
        owner = pwd.getpwnam("sixcount")
    uid, gid = owner.pw_uid, owner.pw_gid
    directory(CONFIG, group=gid)
    for path in (DATA, RUNTIME, RELEASES):
        directory(path, user=uid, group=gid, mode=0o700)
    directory(PROGRAM, mode=0o755)
    if not BASELINE.exists():
        with tempfile.TemporaryDirectory(dir=PROGRAM, prefix="baseline-") as temp:
            staged = Path(temp) / "program"
            staged.mkdir()
            excluded = shutil.ignore_patterns("__pycache__", "*.pyc", "*.db*", "*.sqlite*", "*.key", "*.pem", "*.pfx", ".env*", "local")
            for entry in SERVER_ENTRIES:
                shutil.copytree(SOURCE / entry, staged / entry, ignore=excluded, symlinks=True)
            if any(path.is_symlink() for path in staged.rglob("*")):
                raise ValueError("程序包不能包含符号链接")
            staged.rename(BASELINE)
    if not PYTHON.is_file() or not (PROGRAM / "venv/pyvenv.cfg").is_file():
        subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", str(PROGRAM / "venv")], check=True)
    subprocess.run([str(PYTHON), "-c", "import cryptography; from PIL import ImageFont; import sys; ImageFont.truetype(sys.argv[1], 14)",
                    str(FONT)], check=True)
    certificate(gid)
    if signing is not None:
        write_once(CONFIG / "release-public.pem", signing, mode=0o640, group=gid)
    account_file = CONFIG / "desktop-credentials.json"
    if not account_file.exists():
        write_once(account_file, json_bytes({"username": plan["desktop_username"], "password": secrets.token_urlsafe(24)}))
    token_file = CONFIG / "service.env"
    if not token_file.exists():
        write_once(token_file, (f"SIXCOUNT_WORKER_TOKEN={secrets.token_urlsafe(32)}\nSIXCOUNT_REPORT_FONT={FONT}\n"
                               f"SIXCOUNT_RELEASE_PUBLIC_KEY={CONFIG}/release-public.pem\n").encode())
    server_config = CONFIG / "server.json"
    if not server_config.exists():
        groups = bootstrap_ledger(plan, read_json(account_file))
        os.chown(LEDGER, uid, gid)
        LEDGER.chmod(0o600)
        write_once(server_config, json_bytes({"db": str(LEDGER), "host": plan["ledger_domain"],
            "account": plan["robot_account"], "chats": groups, "cert": str(TLS / "cert.pem"), "key": str(TLS / "key.pem"),
            "baseline_version": "1.0.0", "public_port": 443, **{name + "_port": port for name, port in plan["ports"].items()}}),
            mode=0o640, group=gid)
    portal, worker = nginx_configs(plan["ports"])
    write_once(CONFIG / "baota-ledger.conf", portal.encode(), mode=0o644, group=gid)
    write_once(CONFIG / "baota-worker.conf", worker.encode(), mode=0o644, group=gid)
    write_once(CONFIG / "wechat-adapter.json", json_bytes({"server": f"https://{plan['worker_domain']}", "account": plan["robot_account"]}))
    write_once(UNIT, systemd_unit().encode(), mode=0o644)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "--now", "sixcount.service"], check=True)


def health():
    from contextlib import closing
    import sqlite3
    from tools.worker_client import WorkerClient

    server = read_json(CONFIG / "server.json")
    tls = ssl.create_default_context(cafile=str(TLS / "ca.pem"))
    env = dict(line.split("=", 1) for line in (CONFIG / "service.env").read_text().splitlines())
    deadline = time.monotonic() + 35
    while True:
        try:
            if subprocess.run(["systemctl", "is-active", "--quiet", "sixcount.service"]).returncode:
                raise RuntimeError("systemd 服务未运行")
            with closing(http.client.HTTPConnection("127.0.0.1", server["dashboard_port"], timeout=2)) as admin:
                admin.request("GET", "/api/releases")
                response = admin.getresponse()
                if response.status != 200 or json.load(response).get("enabled") is not True:
                    raise RuntimeError("管理工作台检查失败")
            with closing(http.client.HTTPSConnection("127.0.0.1", server["portal_port"], context=tls, timeout=2)) as portal:
                portal.request("GET", "/api/profile", headers={"Host": server["host"]})
                response = portal.getresponse()
                if response.status != 200 or json.load(response) != {"profile": None}:
                    raise RuntimeError("客户查账接口检查失败")
            with closing(sqlite3.connect(LEDGER.as_uri() + "?mode=ro", uri=True)) as db:
                bindings = dict(db.execute("SELECT id,wechat_id FROM chat WHERE enabled=1 AND kind='group'"))
            scope = {number: bindings[number] for number in server["chats"]}
            WorkerClient(f"https://127.0.0.1:{server['worker_port']}", env["SIXCOUNT_WORKER_TOKEN"], context=tls,
                         account=server["account"]).ping(bindings=scope)
            break
        except (KeyError, OSError, RuntimeError, ValueError, http.client.HTTPException, sqlite3.Error) as error:
            if time.monotonic() >= deadline:
                raise ValueError(f"安装或状态检查未通过（{error}），请查看 journalctl -u sixcount.service 和 {RELEASES}/logs") from error
            time.sleep(.5)
    print(f"本机检查通过 · 工作台 {server['dashboard_port']} · 查账 {server['portal_port']} · 微信接口 {server['worker_port']}")
    print(f"宝塔站点配置 {CONFIG}/baota-ledger.conf 和 {CONFIG}/baota-worker.conf")
    print(f"Windows 配置 {CONFIG}/wechat-adapter.json · 首次账号信息 {CONFIG}/desktop-credentials.json")
    if not (CONFIG / "release-public.pem").is_file():
        print("在线发布待配置可信公钥。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", nargs="?", type=Path)
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    try:
        if args.status:
            health()
            return
        if args.config is None:
            parser.error("请指定部署配置")
        plan, key = read_plan(args.config)
        preflight(plan)
        if not args.preflight:
            install(plan, key)
            health()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"六叔部署失败 · {error}\n")


if __name__ == "__main__":
    main()
