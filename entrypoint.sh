#!/bin/sh
# Старт в облаке: если хранилище пустое (контейнер пересоздали), разворачиваем
# копию данных, встроенную в образ из репозитория при сборке.
# При заданном GITHUB_TOKEN клонируем репозиторий для бэкапов после каждого сохранения.
set -e
if [ ! -d /data/db/sessions ] || [ -z "$(ls -A /data/db/sessions 2>/dev/null)" ]; then
  echo "empty /data, restoring seed data from the image"
  mkdir -p /data
  cp -r /seed/db /data/
fi
if [ -n "${GITHUB_TOKEN:-}" ] && [ ! -d /backup/.git ]; then
  echo "cloning backup repository"
  git clone --depth 1 "https://x-access-token:${GITHUB_TOKEN}@github.com/vsfomin/fitness.git" /backup \
    || echo "backup clone failed — backups disabled until next restart"
fi
# фоновое обновление MTProxy-страницы каждые 30 минут
if [ "${PROXY_REFRESH:-1}" != "0" ]; then
  (
    while :; do
      /opt/venv/bin/python /app/proxy/refresh.py >> /data/proxy_refresh.log 2>&1
      sleep "${PROXY_REFRESH_SEC:-1800}"
    done
  ) &
fi
exec node server.js
