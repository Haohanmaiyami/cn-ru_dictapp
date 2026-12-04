#!/usr/bin/env bash
# Запускать НА СЕРВЕРЕ (из любой папки):
#   bash /root/import-missing/server_import.sh check|backup|plan|renew|canary|full|rollback
# Работающие контейнеры web/db/caddy не перезапускаются: скрипт идёт во временном контейнере.
set -euo pipefail
STAGE="${1:-}"
APP=/opt/dictapp
WORK=/root/import-missing
BACKUPS="$APP/backups"
CANARY="проверить,купить,написать,прочитать,сделать,сказать,увидеть,узнать"
cd "$APP"
COMPOSE=(docker compose -f compose.prod.yml -f compose.app.yml -f compose.https.yml)

# Все команды в контейнере web: те же переменные DB_* из app.env, что у работающего приложения.
# Новый код парсера (загружен mac_prepare_backfill.sh) нужен для проверки статей:
# образ web содержит прежний парсер. Работающий контейнер web не меняется.
NEWCODE="$WORK/backfill/code/src"
[ -f "$NEWCODE/dictapp/dsl_parser.py" ] && grep -q lenient "$NEWCODE/dictapp/dsl_parser.py" \
  || { echo "STOP: нет загруженного нового парсера в $NEWCODE (запустите mac_prepare_backfill.sh)"; exit 1; }
webrun() {
  "${COMPOSE[@]}" run --rm --no-deps -T \
    -v "$WORK:/work" \
    -v "$NEWCODE:/app/src:ro" \
    -v "$WORK/import_missing_reverse.py:/app/scripts/import_missing_reverse.py:ro" \
    web "$@"
}
tool() { webrun python scripts/import_missing_reverse.py "$@"; }
dbname() { webrun sh -c 'printf %s "$DB_NAME"'; }
confirm() { read -r -p "$1 Введите ДА: " answer; [ "$answer" = "ДА" ] || { echo "Отменено."; exit 1; }; }
need_backup() {
  find "$BACKUPS" -maxdepth 1 -name 'dict-before-import-*.dump' -size +1M -mmin -720 | grep -q . \
    || { echo "STOP: нет свежей (до 12 часов) резервной копии: сначала stage backup"; exit 1; }
}

case "$STAGE" in
  check)
    "${COMPOSE[@]}" ps
    df -h /
    free -m
    echo "--- база приложения: $(dbname)"
    "${COMPOSE[@]}" exec -T db sh -c 'psql -U "${POSTGRES_USER:-postgres}" -d postgres -tAc "select datname, pg_size_pretty(pg_database_size(datname)) from pg_database where not datistemplate"'
    echo "--- файлы образа (нужны backfill_articles.py и dictionary_sources.py):"
    webrun ls scripts
    echo "--- рабочая папка:"
    ls -la "$WORK"
    ls -la "$BACKUPS" | tail -5
    ;;
  backup)
    DB="$(dbname)"
    SIZE=$("${COMPOSE[@]}" exec -T db sh -c "psql -U \"\${POSTGRES_USER:-postgres}\" -d \"$DB\" -tAc 'select pg_database_size(current_database())'")
    AVAIL=$(df --output=avail -B1 "$BACKUPS" | tail -1)
    echo "размер базы: $SIZE байт, свободно: $AVAIL байт"
    [ "$AVAIL" -gt $((SIZE * 2 + 1073741824)) ] || { echo "STOP: мало места для резервной копии"; exit 1; }
    OUT="$BACKUPS/dict-before-import-$(date +%Y%m%d%H%M).dump"
    "${COMPOSE[@]}" exec -T db sh -c "pg_dump -U \"\${POSTGRES_USER:-postgres}\" -Fc \"$DB\"" > "$OUT"
    chmod 600 "$OUT"
    ls -la "$OUT"
    [ "$(stat -c %s "$OUT")" -gt 1048576 ] || { echo "STOP: копия подозрительно мала"; exit 1; }
    "${COMPOSE[@]}" exec -T db pg_restore --list < "$OUT" | head -5
    echo "Резервная копия готова: $OUT"
    ;;
  plan)
    chmod 700 "$WORK"
    [ -e "$WORK/plan.sqlite" ] && { echo "STOP: plan.sqlite уже есть; для нового плана переименуйте старый"; exit 1; }
    tool plan --items /work/items.sqlite --output /work/plan.sqlite
    tool inspect /work/plan.sqlite --kind plan
    echo "Ожидается: new ≈ 8804, already_present 0, canary_heads_in_plan — все 8 слов."
    ;;
  renew)
    # Новый файл статей и новый план: старые план и журнал откладываются с датой, не удаляются.
    chmod 700 "$WORK"
    STAMP=$(date +%Y%m%d%H%M%S)
    for f in plan.sqlite journal.sqlite; do
      [ -e "$WORK/$f" ] && mv "$WORK/$f" "$WORK/$f.old-$STAMP"
    done
    tool plan --items /work/items.sqlite --output /work/plan.sqlite
    tool inspect /work/plan.sqlite --kind plan
    echo "Ожидается: already_present = 8 (проверочные слова), new ≈ 8812, без ошибок. Иначе не продолжайте."
    ;;
  canary)
    need_backup
    confirm "Добавить в базу 8 проверочных слов ($CANARY)?"
    tool apply --plan /work/plan.sqlite --journal /work/journal.sqlite --confirm-database "$(dbname)" --only "$CANARY"
    echo "Проверьте: https://31.129.45.131/api/search?q=проверить&limit=5 и поиск в приложении."
    ;;
  full)
    need_backup
    confirm "Добавить ВСЕ недостающие статьи?"
    tool apply --plan /work/plan.sqlite --journal /work/journal.sqlite --confirm-database "$(dbname)"
    tool inspect /work/journal.sqlite --kind journal
    ;;
  rollback)
    confirm "ОТКАТ: удалить добавленные этим скриптом неизменённые статьи?"
    tool rollback --plan /work/plan.sqlite --journal /work/journal.sqlite --confirm-database "$(dbname)"
    ;;
  *)
    echo "Использование: bash server_import.sh check|backup|plan|renew|canary|full|rollback"; exit 1;;
esac
