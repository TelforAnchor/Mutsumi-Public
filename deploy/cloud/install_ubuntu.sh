#!/usr/bin/env bash
set -euo pipefail

cloud_configure_ufw=false
case "${1:-}" in
    "") ;;
    --configure-ufw) cloud_configure_ufw=true ;;
    *) printf '用法：bash %s [--configure-ufw]\n' "$0" >&2; exit 2 ;;
esac

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
source /etc/os-release
if [[ "$ID" != ubuntu || ( "$VERSION_ID" != 22.04 && "$VERSION_ID" != 24.04 ) ]]; then
    printf '此脚本支持 Ubuntu 22.04 和 24.04。\n' >&2
    exit 1
fi
if [[ "$EUID" != 0 ]]; then
    exec sudo bash ./install_ubuntu.sh "$@"
fi

if [[ ! -f .env.cloud ]]; then
    printf '请将 .env.cloud.example 复制为 .env.cloud，并设置独立的 ADMIN_TOKEN。\n' >&2
    exit 1
fi

cloud_env() {
    awk -v key="$1" 'index($0, key "=") == 1 {
        sub(/\r$/, "")
        print substr($0, length(key) + 2)
    }' .env.cloud
}

cloud_token=$(cloud_env ADMIN_TOKEN)
if [[ ! "$cloud_token" =~ ^[a-zA-Z0-9_-]{32,128}$ || "$cloud_token" == PLEASE_GENERATE_STRONG_TOKEN ]]; then
    printf '请用 openssl rand -hex 32 生成 ADMIN_TOKEN，并在 .env.cloud 中填写一次。\n' >&2
    exit 1
fi
if [[ "$(printf '%s' "$cloud_token" | fold -w 1 | sort -u | wc -l)" -lt 12 ]]; then
    printf 'ADMIN_TOKEN 字符重复过多，请使用随机生成的值。\n' >&2
    exit 1
fi
chmod 0600 .env.cloud
export ADMIN_TOKEN="$cloud_token"

cloud_admin_bind=$(cloud_env ADMIN_BIND)
cloud_admin_port=$(cloud_env ADMIN_PORT)
cloud_ssh_port=$(cloud_env SSH_PORT)
export ADMIN_BIND="${cloud_admin_bind:-127.0.0.1}" ADMIN_PORT="${cloud_admin_port:-8000}"
cloud_ssh_port="${cloud_ssh_port:-22}"
for cloud_port in "$ADMIN_PORT" "$cloud_ssh_port"; do
    if [[ ! "$cloud_port" =~ ^[1-9][0-9]{0,4}$ ]] || (( cloud_port > 65535 )); then
        printf 'ADMIN_PORT 和 SSH_PORT 必须为 1–65535 的端口号。\n' >&2
        exit 1
    fi
done

cloud_add_docker_repo() {
    apt-get update
    apt-get install -y ca-certificates curl
    install -d -m 0755 /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
    cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: ${UBUNTU_CODENAME:-$VERSION_CODENAME}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
    apt-get update
}

if ! command -v docker >/dev/null; then
    cloud_add_docker_repo
    apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
elif ! docker compose version >/dev/null 2>&1; then
    if dpkg-query -W -f='${Status}' docker.io 2>/dev/null | grep -q '^install ok installed$'; then
        apt-get update
        apt-get install -y docker-compose-v2
    else
        apt-get update
        if ! apt-cache show docker-compose-plugin >/dev/null 2>&1; then
            cloud_add_docker_repo
        fi
        apt-get install -y docker-compose-plugin docker-buildx-plugin
    fi
fi
if ! docker info >/dev/null 2>&1; then
    systemctl enable --now docker
fi
docker compose version

if [[ ! -d data ]]; then
    install -d -m 0700 -o 10001 -g 10001 data
fi
if [[ ! -f persona/style.md ]]; then
    install -D -m 0644 ../../app/persona/style.md persona/style.md
fi

printf '请在云防火墙放行 SSH %s/tcp 和同步 19471/tcp。\n' "$cloud_ssh_port"
if [[ "$ADMIN_BIND" == "127.0.0.1" ]]; then
    printf '管理端口 %s/tcp 仅监听本机，通过 SSH 隧道访问。\n' "$ADMIN_PORT"
else
    printf '请在云防火墙将管理端口 %s/tcp 限制为可信来源。\n' "$ADMIN_PORT"
fi
if "$cloud_configure_ufw"; then
    command -v ufw >/dev/null || { apt-get update; apt-get install -y ufw; }
    ufw allow "$cloud_ssh_port/tcp"
    ufw allow 19471/tcp
    if [[ "$ADMIN_BIND" != "127.0.0.1" ]]; then
        ufw allow "$ADMIN_PORT/tcp"
    fi
    ufw status
fi

cloud_compose=(docker compose --env-file .env.cloud -f docker-compose.yml)
"${cloud_compose[@]}" config --quiet
"${cloud_compose[@]}" up -d --build --wait --wait-timeout 120
"${cloud_compose[@]}" exec -T mutsumi python -c \
    "from urllib.request import urlopen; print(urlopen('http://127.0.0.1:8000/health', timeout=5).read().decode())"
