#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 1 ]] || [[ "$1" == '--help' ]]; then
    printf '用法\n  sudo bash tools/install_ubuntu.sh deploy.json\n  sudo bash tools/install_ubuntu.sh --status\n'
    [[ $# == 1 ]]
    exit
fi
if ((EUID != 0)); then
    printf '请用 sudo 或管理员账号运行。\n' >&2
    exit 2
fi
if [[ ! -r /etc/os-release || ! -d /run/systemd/system ]]; then
    printf '需要以 systemd 启动的 Ubuntu 24.04 或更新版本。\n' >&2
    exit 2
fi
. /etc/os-release
if [[ "$ID" != ubuntu ]] || ! dpkg --compare-versions "$VERSION_ID" ge 24.04; then
    printf '需要 Ubuntu 24.04 或更新版本。\n' >&2
    exit 2
fi

tool_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
if [[ "$1" == '--status' ]]; then
    exec /usr/bin/python3 -B -X utf8 "$tool_dir/install_ubuntu.py" --status
fi
if [[ ! -f "$1" ]]; then
    printf '找不到部署配置，请先复制 tools/deploy.ubuntu.example.json 并填写。\n' >&2
    exit 2
fi
exec 9>/run/sixcount-installer.lock
if ! flock -n 9; then
    printf '另一个六叔安装正在运行。\n' >&2
    exit 2
fi

apt_updated=0
install_dependencies() {
    local missing=() name
    for name in "$@"; do
        if [[ "$(dpkg-query -W -f='${db:Status-Status}' "$name" 2>/dev/null)" != installed ]]; then
            missing+=("$name")
        fi
    done
    if ((${#missing[@]})); then
        export DEBIAN_FRONTEND=noninteractive
        if ((apt_updated == 0)); then
            apt-get -o APT::Update::Error-Mode=any update
            apt_updated=1
        fi
        apt-get install -y --no-install-recommends "${missing[@]}"
    fi
}

install_dependencies python3
/usr/bin/python3 -B -X utf8 "$tool_dir/install_ubuntu.py" --preflight "$1"
install_dependencies ca-certificates python3-venv python3-cryptography python3-pil fonts-noto-cjk tesseract-ocr tesseract-ocr-chi-sim
exec /usr/bin/python3 -B -X utf8 "$tool_dir/install_ubuntu.py" "$1"
