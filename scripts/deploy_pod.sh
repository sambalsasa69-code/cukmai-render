#!/usr/bin/env bash
# deploy_pod.sh — nyalakan pod RunPod "Cukmai RenderQona", tunggu siap, cek health.
#
# Pakai:
#   ./scripts/deploy_pod.sh
#   (default image: ghcr.io/sambalsasa69-code/cukmai-render:latest —
#    nama resmi yang disetujui Magrib 2026-12-12; override dengan
#    CUKMAI_IMAGE=<image:tag> bila perlu.)
#
# Env yang bisa di-set (tanpa nilai rahasia di file ini):
#   CUKMAI_IMAGE        image render (default: ghcr.io/sambalsasa69-code/cukmai-render:latest)
#   CUKMAI_GPU_TYPE_ID  default: NVIDIA RTX A5000 (ada NVENC)
#   CUKMAI_POD_NAME     default: cukmai-render
#   CUKMAI_DISK_GB      default: 50
#   CUKMAI_VOLUME_GB    default: 0 (0 = tanpa network volume; set 20+ kalau
#                       mau cache whisper + hasil bertahan antar pod)
#   CUKMAI_HF_HOME      default: /app/.cache/huggingface (di volume bila ada)
#
# Kunci API RunPod TIDAK dibaca dari file/env di sini: kunci tersimpan di
# Secure Vault sebagai connector `custom.runpod`, dan request ber-auth pergi
# lewat helper connector (lihat scripts/runpod_api.py). Skrip ini TIDAK PERNAH
# menerima, menampilkan, atau menyimpan nilai kunci. Kalau helper connector
# belum ada, skrip gagal cepat dengan pesan jelas (exit 2). State pod ditulis
# ke .pod_state.json (id + URL saja, tanpa secret) di folder ini.
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE="${CUKMAI_IMAGE:-ghcr.io/sambalsasa69-code/cukmai-render:latest}"
GPU="${CUKMAI_GPU_TYPE_ID:-NVIDIA RTX A5000}"
NAME="${CUKMAI_POD_NAME:-cukmai-renderqona}"
DISK="${CUKMAI_DISK_GB:-50}"
VOL="${CUKMAI_VOLUME_GB:-0}"

if [ -f .pod_state.json ]; then
  echo "ERROR: sudah ada .pod_state.json — pod mungkin masih jalan."
  echo "Cek dulu: cat .pod_state.json ; matikan dengan ./scripts/stop_pod.sh"
  exit 2
fi

echo "==> Membuat pod '$NAME' (GPU: $GPU, image: $IMAGE, disk: ${DISK}GB, volume: ${VOL}GB) ..."
# Gagal cepat kalau credential connector belum tersedia (sebelum apa pun dibuat).
python3 -c "import sys; sys.path.insert(0, 'scripts'); import runpod_api; runpod_api.ensure_connector()"
POD_JSON=$(python3 - "$IMAGE" "$GPU" "$NAME" "$DISK" "$VOL" <<'PYEOF'
import json, sys
sys.path.insert(0, "scripts")
from runpod_api import create_pod, service_url
pod = create_pod(sys.argv[3], sys.argv[1], sys.argv[2],
                 container_disk_gb=int(sys.argv[4]), volume_gb=int(sys.argv[5]),
                 env={"HF_HOME": "/app/.cache/huggingface"})
# REST API v2: jawaban 202 = request masuk antre (QUEUED) — belum ada pod.
# Kalau begitu, jangan tulis state; berhenti dengan pesan jelas.
if not pod.get("id") or pod.get("status") == "QUEUED":
    print("ERROR: create-pod dijawab QUEUED (202) — GPU penuh, belum ada pod. "
          "Coba lagi nanti atau pilih GPU lain; tidak ada pod yang dibuat.",
          file=sys.stderr)
    sys.exit(1)
print(json.dumps({"id": pod["id"], "service_url": service_url(pod["id"])}))
PYEOF
)
echo "$POD_JSON" > .pod_state.json
POD_ID=$(python3 -c "import json; print(json.load(open('.pod_state.json'))['id'])")
URL=$(python3 -c "import json; print(json.load(open('.pod_state.json'))['service_url'])")
echo "Pod dibuat: $POD_ID"
echo "Service URL: $URL"

echo "==> Menunggu pod RUNNING (maks 10 menit) ..."
for i in $(seq 1 60); do
  STATUS=$(python3 - "$POD_ID" <<'PYEOF'
import sys
sys.path.insert(0, "scripts")
from runpod_api import get_pod
pod = get_pod(sys.argv[1])
# REST API v2: status pod hanya ada di field "status"
# (PROVISIONING, STARTING, RUNNING, EXITED, ERROR, TERMINATED).
# Field "desiredStatus" tidak ada di v2; "FAILED" adalah status antrean
# (QueuedPodStatus), bukan status pod.
print(pod.get("status") or "?")
PYEOF
)
  echo "  [$i/60] status: $STATUS"
  case "$STATUS" in
    RUNNING) break ;;
    ERROR|EXITED|TERMINATED) echo "ERROR: pod gagal ($STATUS). Lihat konsol RunPod."; exit 1 ;;
  esac
  sleep 10
done

echo "==> Menunggu health check service (maks 10 menit) ..."
for i in $(seq 1 60); do
  if curl -fsS -m 10 "$URL/health" -o /tmp/cukmai-health.json 2>/dev/null; then
    echo "HEALTH OK:"
    python3 -c "import json; d=json.load(open('/tmp/cukmai-health.json')); print('  engine:', d.get('engine_import_ok'), '| ffmpeg:', d.get('ffmpeg',{}).get('version','?'), '| ass:', d.get('ffmpeg',{}).get('has_ass_filter'), '| nvenc:', d.get('ffmpeg',{}).get('has_nvenc_encoder'), '| gpu:', d.get('gpu',{}).get('devices'), '| model UVR:', d.get('uvr_model_present'))"
    if ! python3 -c "import json,sys; sys.exit(0 if json.load(open('/tmp/cukmai-health.json')).get('ok') else 1)"; then
      echo "ERROR: health menjawab tapi ok=false (cek: CUDA/GPU, ffmpeg, atau engine). Pod tetap jalan ($POD_ID) — cek log di konsol RunPod."
      exit 1
    fi
    echo "Pod siap. Service URL: $URL"
    echo "Web UI: https://$POD_ID-8770.proxy.runpod.net"
    exit 0
  fi
  echo "  [$i/60] health belum menjawab, tunggu 10 dtk ..."
  sleep 10
done
echo "ERROR: health check tidak menjawab dalam 10 menit. Pod tetap jalan ($POD_ID) — cek log di konsol RunPod."
exit 1
