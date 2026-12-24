#!/bin/bash
# mDNS-имя chayok.local для веб-панели и SSH.
# Ставит avahi-daemon и прописывает host-name=chayok в /etc/avahi/avahi-daemon.conf.
set -euo pipefail

CONF=/etc/avahi/avahi-daemon.conf

if ! command -v avahi-daemon >/dev/null 2>&1; then
    echo "Ставлю avahi-daemon и libnss-mdns…"
    sudo apt-get update -qq
    sudo apt-get install -y avahi-daemon libnss-mdns
fi

STAMP="$(date +%Y%m%d_%H%M%S)"
if [ -f "$CONF" ]; then
    sudo cp "$CONF" "/etc/avahi/avahi-daemon.conf.bak_$STAMP"
    if grep -q '^host-name=' "$CONF"; then
        sudo sed -i 's/^host-name=.*/host-name=chayok/' "$CONF"
    elif grep -q '^#\?host-name=' "$CONF"; then
        sudo sed -i 's/^#\?host-name=.*/host-name=chayok/' "$CONF"
    else
        sudo sed -i '/^\[server\]/a host-name=chayok' "$CONF"
    fi
else
    printf '[server]\nhost-name=chayok\ndomain-name=local\nuse-ipv4=yes\nuse-ipv6=yes\n' | sudo tee "$CONF" >/dev/null
fi

sudo systemctl enable avahi-daemon >/dev/null 2>&1 || true
sudo systemctl restart avahi-daemon
sleep 2

echo "Проверка:"
if command -v avahi-resolve >/dev/null 2>&1; then
    avahi-resolve -n chayok.local || true
fi
getent hosts chayok.local || echo "Имя пока не резолвится — подождите пару секунд или проверьте с телефона."
echo "Готово: http://chayok.local:8000/"
