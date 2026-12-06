#!/usr/bin/env bash
# Запускать НА MAC: bash scripts/rollout/mac_prepare_segment.sh
# Тесты разбора на слова -> загрузка кода и скрипта на сервер. Сервер и базу не меняет.
set -euo pipefail
SERVER="${SERVER:-root@31.129.45.131}"
KEY="${KEY:-$HOME/.ssh/dictapp_selectel_ed25519}"
SSH_OPTS=(-i "$KEY" -o IdentitiesOnly=yes -o ConnectTimeout=15)
cd "$(dirname "$0")/../.."
CHOSEN=""
for candidate in "${PY:-}" "$HOME/venvs/mvp4/bin/python" .venv/bin/python .venv-glm/bin/python python3; do
  if [ -n "$candidate" ] && "$candidate" -c "import pypinyin, httpx" >/dev/null 2>&1; then CHOSEN="$candidate"; break; fi
done
[ -n "$CHOSEN" ] || { echo "STOP: не найден Python с pypinyin и httpx"; exit 1; }
echo "Python: $CHOSEN"

[ -s src/dictapp/resources/segment_vocab.tsv.gz ] || { echo "STOP: нет src/dictapp/resources/segment_vocab.tsv.gz"; exit 1; }

echo "== 1/3 тесты =="
"$CHOSEN" -m unittest tests.test_segmenter tests.test_segment_api 2>&1 | tail -n 6

echo "== 2/3 папка на сервере =="
ssh "${SSH_OPTS[@]}" "$SERVER" 'mkdir -p /root/import-missing/segment && rm -rf /root/import-missing/segment/code && mkdir -p /root/import-missing/segment/code/src'

echo "== 3/3 загрузка файлов =="
COPYFILE_DISABLE=1 tar --exclude='__pycache__' --exclude='*.pyc' --exclude='.DS_Store' -C src -cf - dictapp \
  | ssh "${SSH_OPTS[@]}" "$SERVER" 'tar -xf - -C /root/import-missing/segment/code/src'
scp "${SSH_OPTS[@]}" scripts/rollout/server_segment.sh "$SERVER":/root/import-missing/segment/
echo "Готово. Дальше на сервере: bash /root/import-missing/segment/server_segment.sh check"
echo "Подключение: ssh -i $KEY -o IdentitiesOnly=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=8 $SERVER"
