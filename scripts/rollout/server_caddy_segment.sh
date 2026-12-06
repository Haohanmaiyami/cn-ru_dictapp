#!/usr/bin/env bash
# Запускать НА СЕРВЕРЕ: bash /root/import-missing/segment/server_caddy_segment.sh
# Добавляет в Caddyfile разрешение для POST /api/segment (остальные пути остаются закрыты).
# Контейнер caddy НЕ перезапускается: конфиг проверяется и применяется мягкой перезагрузкой (caddy reload).
set -euo pipefail
APP=/opt/dictapp
BACKUPS="$APP/backups"
cd "$APP"
COMPOSE=(docker compose -f compose.prod.yml -f compose.app.yml -f compose.https.yml)
SAMPLE='小李，什么时候来哈尔滨？'

# Какой конфиг использует caddy (путь внутри контейнера) и какой файл на хосте ему соответствует
"${COMPOSE[@]}" config --format json > /tmp/dictapp-compose.json
CONF_IN="$(python3 -c '
import json
c=json.load(open("/tmp/dictapp-compose.json"))["services"]["caddy"]
cmd=c.get("command") or []
if isinstance(cmd,str): cmd=cmd.split()
print(cmd[cmd.index("--config")+1] if "--config" in cmd else "/etc/caddy/Caddyfile")')"
CADDYFILE="$(python3 -c '
import json,sys,os
conf=sys.argv[1]
c=json.load(open("/tmp/dictapp-compose.json"))["services"]["caddy"]
best=None
for v in c.get("volumes",[]):
    t=v.get("target","").rstrip("/")
    if conf==t: cand=v["source"]
    elif conf.startswith(t+"/"): cand=os.path.join(v["source"], conf[len(t)+1:])
    else: continue
    if best is None or len(t)>best[0]: best=(len(t),cand)
print(best[1] if best else "")' "$CONF_IN")"
echo "Конфиг внутри контейнера: $CONF_IN"
if [ -z "$CADDYFILE" ] || [ ! -f "$CADDYFILE" ]; then
  echo "STOP: не найден файл на хосте. Монтирования caddy:"
  python3 -c 'import json;print(json.dumps(json.load(open("/tmp/dictapp-compose.json"))["services"]["caddy"].get("volumes"),indent=1,ensure_ascii=False))'
  exit 1
fi
# файл на хосте должен совпадать с тем, что видит контейнер
"${COMPOSE[@]}" exec -T caddy cat "$CONF_IN" | cmp -s - "$CADDYFILE" \
  || { echo "STOP: файл $CADDYFILE не совпадает с конфигом внутри контейнера"; exit 1; }
echo "Caddyfile: $CADDYFILE"
if grep -q '/api/segment' "$CADDYFILE"; then echo "Уже добавлено."; exit 0; fi
grep -q 'respond "Not found" 404' "$CADDYFILE" || { echo "STOP: непривычный Caddyfile"; exit 1; }

read -r -p "Открыть POST /api/segment в Caddy (мягкая перезагрузка, без рестарта)? Введите ДА: " a
[ "$a" = "ДА" ] || { echo "Отменено."; exit 1; }

BAK="$BACKUPS/Caddyfile-before-segment-$(date +%Y%m%d%H%M)"
cp -a "$CADDYFILE" "$BAK"
echo "Копия: $BAK"

restore() {
  cat "$BAK" > "$CADDYFILE"   # на месте, чтобы не сломать монтирование файла
  "${COMPOSE[@]}" exec -T caddy caddy reload --config $CONF_IN --adapter caddyfile || true
  echo "Конфиг возвращён."
}

python3 - "$CADDYFILE" <<'PY'
import sys
p = sys.argv[1]
s = open(p, encoding="utf-8").read()
block = '''    @segment_api {
        method POST
        path /api/segment
    }

    handle @segment_api {
        request_body {
            max_size 8KB
        }
        reverse_proxy web:8000
    }

'''
marker = '    handle {\n        respond "Not found" 404'
assert s.count(marker) == 1, "marker"
open(p, "w", encoding="utf-8").write(s.replace(marker, block + marker))   # запись на месте (тот же inode)
PY

if ! "${COMPOSE[@]}" exec -T caddy caddy validate --config $CONF_IN --adapter caddyfile; then
  echo "Конфиг не прошёл проверку."; restore; exit 1
fi
"${COMPOSE[@]}" exec -T caddy caddy reload --config $CONF_IN --adapter caddyfile
sleep 2

echo "--- POST /api/segment снаружи:"
OUT="$(curl -sk -m 10 -X POST https://31.129.45.131/api/segment -H 'Content-Type: application/json' -d "{\"text\":\"$SAMPLE\"}" || true)"
echo "$OUT" | head -c 300; echo
echo "$OUT" | grep -q '"tokens"' || { echo "Не сработало — откат"; restore; exit 1; }
echo "--- чужие пути по-прежнему закрыты:"
curl -sk -m 10 -o /dev/null -w 'GET /api/segment -> %{http_code}\n' https://31.129.45.131/api/segment
curl -sk -m 10 -o /dev/null -w 'POST /api/admin -> %{http_code}\n' -X POST https://31.129.45.131/api/admin
curl -sk -m 10 "https://31.129.45.131/api/search?q=%E5%A5%BD&limit=1" | head -c 100; echo
"${COMPOSE[@]}" ps
echo "Готово. Откат: cat $BAK > $CADDYFILE && docker compose -f compose.prod.yml -f compose.app.yml -f compose.https.yml exec -T caddy caddy reload --config $CONF_IN --adapter caddyfile"
