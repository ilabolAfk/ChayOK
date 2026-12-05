#!/bin/bash
# Обновление ЧайОК из репозитория с бэкапом и откатом при сбое.
#
# Перед обновлением сохраняются настройки и текущий коммит. Если после
# перезапуска приложение не отвечает — файлы и коммит возвращаются назад.
#
# Тест отката: CHAYOK_TEST_FAIL=1 ./update.sh
set -u

APP_DIR="${CHAYOK_APP_DIR:-/home/pi/ChayOK}"
REPO="${CHAYOK_REPO:-https://github.com/ilabolAfk/ChayOK.git}"
BRANCH="${CHAYOK_BRANCH:-main}"
HEALTH_URL="http://127.0.0.1:8000/api/status"
STAMP="$(date +%Y%m%d_%H%M%S)"
BACKUP="/home/pi/chayok_backup_$STAMP"
SETTINGS="config.json custom_commands.json reminders.json alarm.json volume.json"

cd "$APP_DIR" || exit 1

echo "== Обновление ЧайОК из $REPO ($BRANCH) =="
mkdir -p "$BACKUP"
for name in $SETTINGS; do
    if [ -f "$name" ]; then
        cp -a "$name" "$BACKUP/"
    fi
done

BEFORE=""
if [ -d .git ]; then
    BEFORE="$(git rev-parse HEAD 2>/dev/null || true)"
fi
echo "$BEFORE" > "$BACKUP/commit_before"
if [ -n "$BEFORE" ]; then
    echo "$BEFORE" > /tmp/chayok_last_good
fi
echo "-- бэкап: $BACKUP (коммит ${BEFORE:-нет})"

rollback() {
    echo "!! сбой обновления — откатываюсь"
    cd "$APP_DIR" || exit 1
    if [ -n "$BEFORE" ]; then
        git reset --hard "$BEFORE" >/dev/null 2>&1
    fi
    for name in $SETTINGS; do
        if [ -f "$BACKUP/$name" ]; then
            cp -a "$BACKUP/$name" "$APP_DIR/$name"
        fi
    done
    touch /tmp/chayok_reload
    sleep 6
    echo "== Откат выполнен, версия ${BEFORE:-неизвестна}"
    exit 1
}

if [ "${CHAYOK_TEST_FAIL:-0}" = "1" ]; then
    echo "-- тестовый сбой для проверки отката"
    rollback
fi

if [ ! -d .git ]; then
    echo "-- локального репозитория нет, инициализирую"
    git init -q || exit 1
    git remote add origin "$REPO" 2>/dev/null || git remote set-url origin "$REPO"
fi

if ! git fetch --tags origin "$BRANCH"; then
    echo "Не удалось скачать обновление (сеть?)"
    exit 1
fi

if ! git checkout -f -B "$BRANCH" "origin/$BRANCH"; then
    echo "Не удалось переключиться на $BRANCH"
    exit 1
fi

VERSION="$(git describe --tags --always 2>/dev/null || echo unknown)"
echo "-- версия: $VERSION"

if [ -x venv/bin/pip ] && [ -f requirements.txt ]; then
    echo "-- зависимости"
    venv/bin/pip install -q -r requirements.txt || echo "pip: зависимости обновить не удалось"
fi

if ! python3 -m py_compile main.py; then
    echo "!! main.py не компилируется"
    rollback
fi

echo "-- перезапуск приложения"
touch /tmp/chayok_reload

healthy=0
for _ in $(seq 1 45); do
    code="$(curl -s -o /dev/null -m 2 -w '%{http_code}' "$HEALTH_URL" || true)"
    if [ "$code" = "200" ] || [ "$code" = "401" ]; then
        healthy=1
        break
    fi
    sleep 1
done

if [ "$healthy" != "1" ]; then
    echo "!! приложение не отвечает после обновления"
    rollback
fi

echo "== Готово: $VERSION"
echo "   откат вручную: git reset --hard $(cat /tmp/chayok_last_good 2>/dev/null || echo "$BEFORE")"
