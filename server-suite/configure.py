"""Prepare the private service map and the BaoTa proxy snippet."""

import argparse
import json
from pathlib import Path
import re


def configure(sixcount, finance_domain, destination):
    with sixcount.open(encoding="utf-8-sig") as stream:
        six = json.load(stream)
    domains = [six["ledger_domain"], six["worker_domain"], finance_domain]
    for domain in domains:
        if (not isinstance(domain, str) or len(domain) > 253 or not re.fullmatch(
                r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?", domain)):
            raise ValueError("请为两个产品提供小写域名")
    if len(set(domains)) != len(domains):
        raise ValueError("三个公开地址须使用不同子域名")
    if six.get("ports", {}) not in ({}, {"dashboard": 8765, "portal": 8766, "worker": 8770}):
        raise ValueError("组合安装包使用六叔默认内部端口")
    config = {
        "registry": "/var/lib/6syun/knowledge",
        "sixcount": {"program": "/opt/sixcount/baseline", "state": "/var/lib/sixcount/releases/releases.sqlite3",
                     "user": "sixcount", "admin_port": 8765, "python": "/opt/sixcount/venv/bin/python"},
        "finance": {"program": "/opt/caizhanggui", "state": "/var/lib/caizhanggui/server.db",
                    "user": "caizhanggui", "admin_port": 50891, "api_port": 50890},
    }
    (destination / "config.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    (destination / "finance-nginx.conf").write_text(f"""# Add this to the HTTPS site for {finance_domain}.
location / {{
    proxy_pass http://127.0.0.1:50890;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-CZG-Client-IP $remote_addr;
}}
""", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sixcount", type=Path)
    parser.add_argument("finance_domain")
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    configure(args.sixcount, args.finance_domain, args.destination)
