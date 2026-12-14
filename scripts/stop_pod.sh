#!/usr/bin/env bash
# stop_pod.sh — matikan pod Cukmai RenderQona (berhenti menagih kredit).
#
# Membaca .pod_state.json yang ditulis deploy_pod.sh, lalu terminate pod
# lewat RunPod REST API. Hapus state file setelah berhasil.
# Jalankan ini SETELAH hasil render diunduh — file di dalam pod (tanpa
# network volume) HILANG saat pod dimatikan.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -f .pod_state.json ]; then
  echo "Tidak ada .pod_state.json — tidak ada pod yang dilacak launcher ini."
  exit 0
fi
POD_ID=$(python3 -c "import json; print(json.load(open('.pod_state.json'))['id'])")
echo "==> Mematikan pod $POD_ID ..."
python3 - "$POD_ID" <<'PYEOF'
import sys
sys.path.insert(0, "scripts")
from runpod_api import ensure_connector, terminate_pod
ensure_connector()
terminate_pod(sys.argv[1])
print("Terminate dikirim.")
PYEOF
rm -f .pod_state.json
echo "Pod dimatikan, state file dihapus. Kredit berhenti berjalan."
