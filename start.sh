#!/usr/bin/env bash
# start.sh — entrypoint pod "Cukmai Render Pod": jalankan DUA service.
#   - render_server.py  di :8000  (layanan render, seperti sebelumnya)
#   - cukmai_app_runpod.py di :8770 (Web UI Cukmai Rendering Studio)
# UI di dalam pod harus bicara ke render service di container yang sama,
# jadi start.sh menulis /app/ui/runpod_config.json dengan
# pod_url=http://localhost:8000 saat container start — TIDAK ada pod id /
# URL publik yang di-hardcode di mana pun.
# Supervisor sederhana: satu service jalan di background, satu di
# foreground lewat `wait -n`; kalau salah satu mati, log-nya ada di
# /app/work/*.log dan service yang lain dihentikan supaya pod tidak
# jalan setengah-setengah tanpa kelihatan.
set -u
cd /app

mkdir -p /app/ui /app/work
printf '%s\n' '{"pod_url": "http://localhost:8000", "pod_name": "cukmai-render"}' \
    > /app/ui/runpod_config.json

echo "[start] render service :8000 + Web UI :8770 (pod_url=http://localhost:8000)"

python3 /app/render_server.py > /app/work/render_server.log 2>&1 &
RENDER_PID=$!

CUKMAI_UI_HOST=0.0.0.0 python3 /app/ui/cukmai_app_runpod.py > /app/work/cukmai_ui.log 2>&1 &
UI_PID=$!

# Tunggu sampai salah satu service berhenti, lalu hentikan yang lain.
wait -n "$RENDER_PID" "$UI_PID"
CODE=$?
echo "[start] salah satu service berhenti (exit $CODE) — lihat /app/work/render_server.log dan /app/work/cukmai_ui.log"
kill "$RENDER_PID" "$UI_PID" 2>/dev/null
wait 2>/dev/null
exit "$CODE"
