#!/bin/sh
# Пуш данных в GitHub после каждого сохранения (вызывается сервером с задержкой-накоплением).
# Сервер — источник правды: репозиторий приводится к текущему состоянию /data/db.
set -eu

[ -d /backup/.git ] || exit 0
[ -d /data/db ] || exit 0

lock=/tmp/.backup.lock
if ! mkdir "$lock" 2>/dev/null; then exit 0; fi
trap 'rmdir "$lock"' EXIT INT TERM

cd /backup
git config user.name "fitness-server"
git config user.email "server@localhost"
git fetch --depth 1 origin main
git reset --hard FETCH_HEAD
mkdir -p data
rm -rf data/db
cp -r /data/db data/db
git add -A data
if git diff --cached --quiet; then exit 0; fi
git commit -m "App data $(date -u '+%Y-%m-%d %H:%M UTC')"
git push origin HEAD:main
