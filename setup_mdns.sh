#!/bin/bash
# mDNS-имя chayok.local.
# 1) Сразу переименовывает Avahi через DBus (без root, действует до перезагрузки).
# 2) Прописывает host-name=chayok в /etc/avahi/avahi-daemon.conf, чтобы имя
#    сохранилось после перезагрузки (нужен sudo: запустите «sudo bash setup_mdns.sh»).
set -u

NAME=chayok

if command -v dbus-send >/dev/null 2>&1; then
    dbus-send --system --dest=org.freedesktop.Avahi --type=method_call --print-reply \
        / org.freedesktop.Avahi.Server.SetHostName string:"$NAME" >/dev/null 2>&1 \
        && echo "Avahi: имя $NAME.local включено"
fi

CONF=/etc/avahi/avahi-daemon.conf
if [ -f "$CONF" ] && grep -q "^host-name=$NAME\$" "$CONF"; then
    echo "Конфиг Avahi уже настроен на $NAME — имя сохранится после перезагрузки."
    exit 0
fi

if ! sudo -n true 2>/dev/null; then
    echo "Сейчас имя работает до перезагрузки. Чтобы закрепить его, выполните:"
    echo "  sudo bash $0"
    exit 0
fi

if ! command -v avahi-daemon >/dev/null 2>&1 && ! [ -x /usr/sbin/avahi-daemon ]; then
    sudo apt-get update -qq
    sudo apt-get install -y avahi-daemon libnss-mdns
fi

STAMP="$(date +%Y%m%d_%H%M%S)"
if [ -f "$CONF" ]; then
    sudo cp "$CONF" "/etc/avahi/avahi-daemon.conf.bak_$STAMP"
    if grep -q '^host-name=' "$CONF"; then
        sudo sed -i "s/^host-name=.*/host-name=$NAME/" "$CONF"
    elif grep -q '^#\?host-name=' "$CONF"; then
        sudo sed -i "s/^#\?host-name=.*/host-name=$NAME/" "$CONF"
    else
        sudo sed -i "/^\[server\]/a host-name=$NAME" "$CONF"
    fi
else
    printf '[server]\nhost-name=%s\ndomain-name=local\nuse-ipv4=yes\nuse-ipv6=yes\n' \
        "$NAME" | sudo tee "$CONF" >/dev/null
fi

sudo systemctl enable avahi-daemon >/dev/null 2>&1 || true
sudo systemctl restart avahi-daemon
sleep 2
echo "Готово: имя $NAME.local закреплено, http://$NAME.local:8000/"
