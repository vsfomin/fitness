#!/bin/sh
# Старт в облаке: если хранилище пустое (контейнер пересоздали), разворачиваем
# копию данных, встроенную в образ из репозитория при сборке.
set -e
if [ ! -d /data/db/sessions ] || [ -z "$(ls -A /data/db/sessions 2>/dev/null)" ]; then
  echo "empty /data, restoring seed data from the image"
  mkdir -p /data
  cp -r /seed/db /data/
fi
exec node server.js
