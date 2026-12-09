#!/usr/bin/env bash
# 在全新 Huawei Cloud EulerOS 3 主机上准备运行环境。
set -euo pipefail
if command -v docker >/dev/null; then
    docker compose version
else
    dnf install -y gnupg2
    key=$(mktemp)
    trap 'rm -f "$key"' EXIT
    curl --fail --location https://mirrors.huaweicloud.com/docker-ce/linux/centos/gpg -o "$key"
    fingerprint=$(gpg --show-keys --with-colons "$key" | awk -F: '$1 == "fpr" {print $10; exit}')
    test "$fingerprint" = 060A61C51B558A7F742B77AAC52FEB6B621E9F35
    rpm --import "$key"
    cat > /etc/yum.repos.d/self-study-docker.repo <<'REPO'
[self-study-docker]
name=Docker CE Huawei mirror
baseurl=https://mirrors.huaweicloud.com/docker-ce/linux/centos/9/x86_64/stable
enabled=1
gpgcheck=1
gpgkey=https://mirrors.huaweicloud.com/docker-ce/linux/centos/gpg
REPO
    dnf install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin docker-buildx-plugin
fi
dnf install -y nginx
install -d -m 700 /opt/self-study-room
systemctl enable --now docker
docker version
docker compose version
# Nginx 的站点配置在确认现有配置后单独安装，避免覆盖已有站点。
