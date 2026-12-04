#!/usr/bin/env bash
# Запускать НА MAC из любой папки: bash scripts/rollout/mac_prepare.sh
# Тесты -> экспорт файла со статьями -> загрузка на сервер. Базу не трогает.
set -euo pipefail
SERVER="${SERVER:-root@31.129.45.131}"
KEY="${KEY:-$HOME/.ssh/dictapp_selectel_ed25519}"
SSH_OPTS=(-i "$KEY" -o IdentitiesOnly=yes -o ConnectTimeout=15)
cd "$(dirname "$0")/../.."
CHOSEN=""
for candidate in "${PY:-}" .venv/bin/python .venv-glm/bin/python python3; do
  if [ -n "$candidate" ] && "$candidate" -c "import sys" >/dev/null 2>&1; then CHOSEN="$candidate"; break; fi
done
[ -n "$CHOSEN" ] || { echo "STOP: не найден рабочий Python"; exit 1; }
echo "Python: $CHOSEN"

echo "== 1/4 тесты =="
"$CHOSEN" -m unittest tests.test_import_missing_reverse 2>&1 | tail -n 8

echo "== 2/4 экспорт =="
mkdir -p ~/private-import && chmod 700 ~/private-import
if [ -e ~/private-import/items.sqlite ]; then
  mv ~/private-import/items.sqlite ~/private-import/items.sqlite.old-$(date +%Y%m%d%H%M%S)
fi
python3 scripts/import_missing_reverse.py export --source-dir data --output ~/private-import/items.sqlite

echo "== 3/4 папка на сервере =="
ssh "${SSH_OPTS[@]}" "$SERVER" 'mkdir -p /root/import-missing/backfill/code/src && rm -rf /root/import-missing/backfill/code/src/dictapp'

echo "== 4/4 загрузка файлов =="
scp "${SSH_OPTS[@]}" ~/private-import/items.sqlite scripts/import_missing_reverse.py scripts/rollout/server_import.sh "$SERVER":/root/import-missing/
# Актуальный код парсера: server_import.sh подставляет его вместо кода из образа web (только внутри временного контейнера)
COPYFILE_DISABLE=1 tar --exclude='__pycache__' --exclude='*.pyc' --exclude='.DS_Store' -C src -cf - dictapp \
  | ssh "${SSH_OPTS[@]}" "$SERVER" 'tar -xf - -C /root/import-missing/backfill/code/src'
echo "Готово. Дальше на сервере (из любой папки): bash /root/import-missing/server_import.sh check"
echo "Подключение: ssh -i $KEY -o IdentitiesOnly=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=8 $SERVER"
