#!/usr/bin/env bash
set -euo pipefail
if [[ $# -ne 2 ]]; then
    printf '用法\n  sudo bash suite/install.sh sixcount.json czg.6syun.com\n' >&2
    exit 2
fi
if [[ $EUID != 0 || ! -d /run/systemd/system ]]; then
    printf '请在支持 systemd 的 Ubuntu 24.04 以 sudo 运行。\n' >&2
    exit 2
fi
. /etc/os-release
if [[ "$ID" != ubuntu ]] || ! dpkg --compare-versions "$VERSION_ID" ge 24.04; then
    printf '需要 Ubuntu 24.04 或更新版本。\n' >&2
    exit 2
fi
dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
temp=$(mktemp -d)
trap 'rm -rf -- "$temp"' EXIT
python3 -B -X utf8 "$dir/configure.py" "$1" "$2" "$temp"
exec 8>/run/6syun-installer.lock
flock -n 8 || { printf '组合安装正在运行。\n' >&2; exit 2; }

if [[ ! -f /etc/6syun/config.json ]] &&
   { [[ -e /opt/caizhanggui/server/run_server.py ]] || [[ -e /opt/sixcount/baseline/tools/serve.py ]]; }; then
    printf '发现已有独立安装。此入口用于首次部署，请先备份并核对迁移方案。\n' >&2
    exit 2
fi
if ! systemctl is-active --quiet 6syun-dashboard.service && [[ -n $(ss -Hltn '( sport = :50892 )') ]]; then
    printf '管理入口 50892 已占用。\n' >&2
    exit 2
fi
bash "$dir/../finance-install.sh" --check
python3 -B -X utf8 "$dir/../sixcount/tools/install_ubuntu.py" --preflight "$1"

install -d -m 0755 /etc/6syun /opt/6syun /var/lib/6syun /var/lib/6syun/knowledge
install -m 0644 "$temp/config.json" /etc/6syun/config.json
bash "$dir/../finance-install.sh" --loopback-only
bash "$dir/../sixcount/tools/install_ubuntu.sh" "$1"

install -m 0644 "$temp/finance-nginx.conf" /etc/6syun/finance-nginx.conf
install -m 0644 "$dir/suite.py" "$dir/product.py" /opt/6syun/
install -d -m 0755 /etc/systemd/system/sixcount.service.d /etc/systemd/system/caizhanggui.service.d
cat >/etc/systemd/system/sixcount.service.d/6syun.conf <<'EOF'
[Service]
Environment=SIXCOUNT_SHARED_KNOWLEDGE_FILE=/var/lib/6syun/knowledge/active.json
EOF
cat >/etc/systemd/system/caizhanggui.service.d/6syun.conf <<'EOF'
[Service]
ExecStart=
ExecStart=/usr/bin/python3 -I -B /opt/caizhanggui/server/server_supervisor.py --data-dir /var/lib/caizhanggui --port 50890 --admin-port 50891 --trusted-loopback-proxy --sync-hk
EOF
cat >/etc/systemd/system/6syun-dashboard.service <<'EOF'
[Unit]
Description=6syun local server dashboard
After=network.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 -B -X utf8 /opt/6syun/suite.py serve
DynamicUser=yes
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl restart caizhanggui.service sixcount.service
systemctl enable --now 6syun-dashboard.service
bash "$dir/../sixcount/tools/install_ubuntu.sh" --status
for attempt in {1..15}; do
    if python3 -B -X utf8 /opt/6syun/suite.py status >"$temp/status" &&
       curl --noproxy '*' -fsS --max-time 4 http://127.0.0.1:50892/health >/dev/null; then
        cat "$temp/status"
        printf '\n管理入口 http://127.0.0.1:50892/（经 SSH 转发）\n宝塔站点配置 /etc/6syun/finance-nginx.conf\n'
        exit 0
    fi
    sleep 1
done
cat "$temp/status" >&2
exit 1
