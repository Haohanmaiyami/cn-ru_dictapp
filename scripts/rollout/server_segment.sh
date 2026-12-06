#!/usr/bin/env bash
# Запускать НА СЕРВЕРЕ: bash /root/import-missing/segment/server_segment.sh check|deploy|rollback
#   check    — только чтение: показывает, как собирается web, чем отличается код, пробует новый код во временном контейнере.
#   deploy   — копия прежнего кода и образа -> сборка нового образа -> пересоздание ТОЛЬКО web -> проверка; при сбое автооткат.
#   rollback — вернуть прежний код и образ web вручную.
# db и caddy не пересоздаются и не перезапускаются. Базу скрипт не трогает.
set -euo pipefail
STAGE="${1:-}"
APP=/opt/dictapp
WORK=/root/import-missing/segment
BACKUPS="$APP/backups"
cd "$APP"
COMPOSE=(docker compose -f compose.prod.yml -f compose.app.yml -f compose.https.yml)
NEW="$WORK/code/src/dictapp"
OLD_TAG="dictapp-web-before-segment:old"
SAMPLE='小李，什么时候来哈尔滨？'

confirm() { read -r -p "$1 Введите ДА: " answer; [ "$answer" = "ДА" ] || { echo "Отменено."; exit 1; }; }

cfg() { "${COMPOSE[@]}" config --format json | python3 -c "$1"; }
# Контекст сборки web (папка с Dockerfile и src/)
build_context() {
  cfg 'import json,sys; d=json.load(sys.stdin); b=d["services"]["web"].get("build"); print((b if isinstance(b,str) else (b or {}).get("context","")) )'
}
image_name() {
  cfg 'import json,sys; d=json.load(sys.stdin); print(d["services"]["web"].get("image") or d["name"]+"-web")'
}
internal_check() {
  "${COMPOSE[@]}" exec -T web python - "$SAMPLE" <<'PY'
import json, sys, urllib.request
req = urllib.request.Request("http://127.0.0.1:8000/api/segment",
    data=json.dumps({"text": sys.argv[1]}).encode(), headers={"Content-Type": "application/json"})
data = json.load(urllib.request.urlopen(req, timeout=10))
tokens = data["tokens"]
assert "".join(t["text"] for t in tokens) == sys.argv[1], "tokens do not concatenate to input"
print(" | ".join(t["text"] for t in tokens))
PY
}

diff_code() {
  # какие файлы кода на сервере отличаются от загруженных (ожидаются main.py, segmenter.py, segment_api.py, resources)
  diff -rq --exclude='__pycache__' --exclude='*.pyc' "$CTX/src/dictapp" "$NEW" || true
}

do_rollback() {
  echo "== откат =="
  TS_BACKUP="$(ls -t "$BACKUPS"/src-before-segment-*.tar.gz | head -n 1)"
  [ -n "$TS_BACKUP" ] || { echo "STOP: нет копии кода"; exit 1; }
  CTX="$(build_context)"; IMG="$(image_name)"
  rm -rf "$CTX/src/dictapp" && tar -xzf "$TS_BACKUP" -C "$CTX/src"
  docker image inspect "$OLD_TAG" >/dev/null 2>&1 && docker tag "$OLD_TAG" "$IMG"
  "${COMPOSE[@]}" up -d --no-deps --no-build web
  sleep 5
  "${COMPOSE[@]}" ps
  echo "Откат выполнен (код из $TS_BACKUP, образ $OLD_TAG)."
}

case "$STAGE" in
  check)
    "${COMPOSE[@]}" ps
    df -h / | tail -n 1
    free -m
    CTX="$(build_context)"
    echo "--- контекст сборки web: '$CTX'   образ: $(image_name)"
    [ -n "$CTX" ] && [ -d "$CTX/src/dictapp" ] || { echo "STOP: web собирается не из папки с src/dictapp — пришлите вывод"; exit 1; }
    echo "--- отличия серверного кода от загруженного:"
    diff_code
    echo "--- новый код во временном контейнере (web и база не затрагиваются):"
    "${COMPOSE[@]}" run --rm --no-deps -T -v "$WORK/code:/code:ro" -e PYTHONPATH=/code/src web python - "$SAMPLE" <<'PY'
import resource, sys, time
from dictapp.segmenter import get_segmenter
t = time.time(); seg = get_segmenter(); load = time.time() - t
tokens = seg.segment(sys.argv[1])
print(" | ".join(t.text for t in tokens))
print("словарь: %.2f c, память процесса: %d МБ" % (load, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024))
PY
    echo "Ожидается: main.py, segmenter.py, segment_api.py, resources и три файла парсера (dsl_parser, inline_styles, reverse_article — это уже принятые в main правки от 4 декабря)."
    ;;
  deploy)
    CTX="$(build_context)"; IMG="$(image_name)"
    [ -n "$CTX" ] && [ -d "$CTX/src/dictapp" ] || { echo "STOP: контекст сборки не найден"; exit 1; }
    # Сервер должен быть на релизе 19a019d (22.11): эти файлы обязаны совпасть с ним, иначе выкладка не безопасна
    EXPECT="dsl_parser.py:eda2c4fb inline_styles.py:02addb43 reverse_article.py:2f6109c4 main.py:ed2ff707"
    for pair in $EXPECT; do
      f="${pair%%:*}"; want="${pair##*:}"; got="$(md5sum "$CTX/src/dictapp/$f" | cut -c1-8)"
      [ "$got" = "$want" ] || { echo "STOP: $f на сервере ($got) не совпадает с релизом 19a019d ($want) — пришлите вывод"; exit 1; }
    done
    DIFFS="$(diff_code | grep -v -E 'main\.py|segmenter\.py|segment_api\.py|dsl_parser\.py|inline_styles\.py|reverse_article\.py|resources|Only in .*__pycache__' || true)"
    [ -z "$DIFFS" ] || { echo "STOP: на сервере есть другие отличия кода:"; echo "$DIFFS"; exit 1; }
    AVAIL=$(free -m | awk '/^Mem:/{print $7}')
    [ "$AVAIL" -gt 500 ] || { echo "STOP: доступно памяти только ${AVAIL} МБ"; exit 1; }
    confirm "Пересоздать ТОЛЬКО контейнер web (несколько секунд недоступен API; db и caddy не трогаются)?"
    mkdir -p "$BACKUPS"
    TS="$(date +%Y%m%d%H%M)"
    tar -czf "$BACKUPS/src-before-segment-$TS.tar.gz" -C "$CTX/src" dictapp
    docker tag "$("${COMPOSE[@]}" images -q web | head -n 1)" "$OLD_TAG"
    echo "копии готовы: $BACKUPS/src-before-segment-$TS.tar.gz и образ $OLD_TAG"
    # новые файлы + уже принятые в main правки парсера (6ec7abe) + main.py с подключением /api/segment
    cp -a "$NEW/." "$CTX/src/dictapp/"
    "${COMPOSE[@]}" build web
    "${COMPOSE[@]}" up -d --no-deps web
    OK=0
    for i in $(seq 1 30); do
      sleep 2
      if internal_check 2>/dev/null; then OK=1; break; fi
    done
    if [ "$OK" -ne 1 ]; then echo "Проверка не прошла — автоматический откат"; do_rollback; exit 1; fi
    echo "--- снаружи (через caddy):"
    curl -sk -m 10 -X POST https://31.129.45.131/api/segment -H 'Content-Type: application/json' \
      -d "{\"text\":\"$SAMPLE\"}" | head -c 400 || echo "(внешняя проверка не ответила — проверьте с телефона)"
    echo
    echo "--- поиск (должен работать как раньше):"
    curl -sk -m 10 "https://31.129.45.131/api/search?q=%E5%A5%BD&limit=1" | head -c 300 || true
    echo
    "${COMPOSE[@]}" ps
    free -m | sed -n 1,2p
    docker stats --no-stream --format '{{.Name}} {{.MemUsage}}'
    echo "Готово. Откат при необходимости: bash $0 rollback"
    ;;
  rollback)
    confirm "Вернуть прежний код и образ web?"
    do_rollback
    ;;
  *)
    echo "Использование: bash server_segment.sh check|deploy|rollback"; exit 1;;
esac
