#!/usr/bin/env bash
# Запускать НА MAC: bash scripts/rollout/mac_prepare_backfill.sh
# Тесты парсера -> каталог источника БРуКС -> загрузка каталога и кода на сервер. Базу не трогает.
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

echo "== 1/4 тесты парсера =="
"$CHOSEN" -m unittest -v tests.test_bare_number_paragraphs 2>&1 | grep -v Deprecat | tail -n 14
"$CHOSEN" -m unittest tests.test_dsl_parser tests.test_dsl_recovery tests.test_reverse_articles tests.test_backfill_articles 2>&1 | tail -n 4

echo "== 2/4 каталог источника (только БРуКС), без базы =="
mkdir -p ~/private-import && chmod 700 ~/private-import
if [ -e ~/private-import/catalog-reverse.sqlite ]; then
  mv ~/private-import/catalog-reverse.sqlite ~/private-import/catalog-reverse.sqlite.old-$(date +%Y%m%d%H%M%S)
fi
python3 scripts/backfill_articles.py catalog --reverse-only --source-dir data --output ~/private-import/catalog-reverse.sqlite
python3 scripts/backfill_articles.py inspect ~/private-import/catalog-reverse.sqlite --kind catalog

echo "== 3/4 папка на сервере =="
ssh "${SSH_OPTS[@]}" "$SERVER" 'mkdir -p /root/import-missing/backfill && rm -rf /root/import-missing/backfill/code && mkdir -p /root/import-missing/backfill/code/src /root/import-missing/backfill/code/scripts'

echo "== 4/4 загрузка файлов =="
# Код парсера без кэшей и мусора (.pyc, .DS_Store): tar по ssh
COPYFILE_DISABLE=1 tar --exclude='__pycache__' --exclude='*.pyc' --exclude='.DS_Store' -C src -cf - dictapp \
  | ssh "${SSH_OPTS[@]}" "$SERVER" 'tar -xf - -C /root/import-missing/backfill/code/src'
scp "${SSH_OPTS[@]}" scripts/backfill_articles.py scripts/backfill_legacy.py scripts/dictionary_sources.py "$SERVER":/root/import-missing/backfill/code/scripts/
scp "${SSH_OPTS[@]}" ~/private-import/catalog-reverse.sqlite "$SERVER":/root/import-missing/backfill/catalog.sqlite
scp "${SSH_OPTS[@]}" scripts/rollout/server_backfill.sh "$SERVER":/root/import-missing/backfill/
echo "Готово. На сервере: bash /root/import-missing/backfill/server_backfill.sh check"
