#!/usr/bin/env bash
# Запускать НА СЕРВЕРЕ: bash /root/import-missing/backfill/server_backfill.sh check|backup|plan|apply|rollback
# Дополняет СУЩЕСТВУЮЩИЕ строки БРуКС, у которых нет статьи (только поля raw_dsl и article, пустые -> заполненные).
# Код парсера берётся из загруженной папки code/, работающий контейнер web не меняется и не перезапускается.
set -euo pipefail
STAGE="${1:-}"
APP=/opt/dictapp
WORK=/root/import-missing/backfill
BACKUPS="$APP/backups"
cd "$APP"
COMPOSE=(docker compose -f compose.prod.yml -f compose.app.yml -f compose.https.yml)

webrun() {
  "${COMPOSE[@]}" run --rm --no-deps -T \
    -v "$WORK:/work" -v "$WORK/code:/code:ro" -e PYTHONPATH=/code/src:/code/scripts \
    web "$@"
}
tool() { webrun python /code/scripts/backfill_articles.py "$@"; }
dbname() { webrun sh -c 'printf %s "$DB_NAME"'; }
confirm() { read -r -p "$1 Введите ДА: " answer; [ "$answer" = "ДА" ] || { echo "Отменено."; exit 1; }; }
need_backup() {
  find "$BACKUPS" -maxdepth 1 -name 'dict-before-backfill-*.dump' -size +1M -mmin -720 | grep -q . \
    || { echo "STOP: нет свежей (до 12 часов) копии: сначала stage backup"; exit 1; }
}

case "$STAGE" in
  check)
    "${COMPOSE[@]}" ps
    df -h /
    echo "--- база: $(dbname)"
    echo "--- какой парсер загружен (должен быть lenient):"
    grep -c "lenient" "$WORK/code/src/dictapp/dsl_parser.py"
    tool inspect /work/catalog.sqlite --kind catalog
    ls -la "$WORK" "$BACKUPS" | tail -n 12
    ;;
  backup)
    DB="$(dbname)"
    SIZE=$("${COMPOSE[@]}" exec -T db sh -c "psql -U \"\${POSTGRES_USER:-postgres}\" -d \"$DB\" -tAc 'select pg_database_size(current_database())'")
    AVAIL=$(df --output=avail -B1 "$BACKUPS" | tail -1)
    echo "размер базы: $SIZE байт, свободно: $AVAIL байт"
    [ "$AVAIL" -gt $((SIZE * 2 + 1073741824)) ] || { echo "STOP: мало места для резервной копии"; exit 1; }
    OUT="$BACKUPS/dict-before-backfill-$(date +%Y%m%d%H%M).dump"
    "${COMPOSE[@]}" exec -T db sh -c "pg_dump -U \"\${POSTGRES_USER:-postgres}\" -Fc \"$DB\"" > "$OUT"
    chmod 600 "$OUT"
    ls -la "$OUT"
    [ "$(stat -c %s "$OUT")" -gt 1048576 ] || { echo "STOP: копия подозрительно мала"; exit 1; }
    "${COMPOSE[@]}" exec -T db pg_restore --list < "$OUT" | head -n 5
    echo "Резервная копия готова: $OUT"
    ;;
  plan)
    chmod 700 "$WORK"
    [ -e "$WORK/plan.sqlite" ] && { echo "STOP: plan.sqlite уже есть; для нового плана переименуйте старый"; exit 1; }
    echo "Читается вся таблица (только чтение), это займёт несколько минут."
    tool plan --catalog /work/catalog.sqlite --output /work/plan.sqlite
    tool inspect /work/plan.sqlite --kind plan
    echo "Ожидается: ready ≈ 278, populated_conflict 0. Если иначе — не продолжайте, пришлите вывод."
    ;;
  apply)
    need_backup
    confirm "Дополнить строки БРуКС без статьи (меняются только пустые raw_dsl и article)?"
    tool apply --catalog /work/catalog.sqlite --plan /work/plan.sqlite --journal /work/journal.sqlite --confirm-database "$(dbname)"
    tool inspect /work/journal.sqlite --kind journal
    ;;
  rollback)
    confirm "ОТКАТ: вернуть raw_dsl и article в прежнее (пустое) состояние?"
    tool rollback --catalog /work/catalog.sqlite --plan /work/plan.sqlite --journal /work/journal.sqlite --confirm-database "$(dbname)"
    ;;
  *)
    echo "Использование: bash server_backfill.sh check|backup|plan|apply|rollback"; exit 1;;
esac
