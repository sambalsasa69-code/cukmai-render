#!/usr/bin/env python3
"""runpod_api.py — pembungkus tipis RunPod REST API (stdlib saja).

KUNCI API TIDAK PERNAH ADA DI SINI — bukan di file, env, argumen, log,
atau nilai yang dikembalikan fungsi mana pun.

Kunci API RunPod Magrib tersimpan di Secure Vault sebagai connector
`custom.runpod` (connected 2026-12-12). Semua request ber-auth pergi lewat
helper connector:

    ~/workspace/custom-connectors/custom.runpod/bin/runpod.py

Helper itulah yang memegang credential (surrogate dari
dynamic_credentials.py); Muse menukar surrogate dengan credential asli
hanya pada request yang disetujui ke host terdaftar (api.runpod.io,
REST API v2 — API v1 di rest.runpod.io pensiun 15 Nov 2026).
Skrip ini TIDAK PERNAH menerima, mencetak, atau menyimpan nilai kunci.

Interface helper (sudah ada, lihat scripts/CONNECTOR_CONTRACT.md):
    python3 <helper> list-pods
    python3 <helper> get-pod <pod-id>
    python3 <helper> create-pod <body.json>
    python3 <helper> terminate-pod <pod-id>
    python3 <helper> get-balance

Kalau helper belum ada (connector doc masih dibuat), setiap pemanggilan
gagal cepat dengan pesan jelas (exit 2) — tanpa request jaringan, tanpa
menyentuh .pod_state.json, tanpa meminta kunci dengan cara lain.

GPU default: NVIDIA RTX A5000 (ada NVENC). JANGAN A100/H100 (tidak ada NVENC).
Catatan (REST API v2): GPU diminta sebagai {"id": <nama tipe>, "count": 1}
di body create-pod. Kalau API menolak dengan 422 / "invalid gpu type",
lihat daftar tipe di konsol RunPod (atau GET /v2/catalog/gpus) dan set
env CUKMAI_GPU_TYPE_ID ke nilai yang benar.
"""
import json
import os
import subprocess
import sys
import tempfile

HELPER = os.path.expanduser(
    "~/workspace/custom-connectors/custom.runpod/bin/runpod.py")


def helper_available():
    """True kalau helper connector custom.runpod sudah ada di disk."""
    return os.path.isfile(HELPER)


def ensure_connector():
    """Gagal cepat (exit 2) dengan pesan jelas kalau helper connector
    belum tersedia. Dipanggil di awal deploy/stop sebelum apa pun."""
    if not helper_available():
        print("ERROR: credential RunPod belum tersedia.\n"
              "  Kunci API RunPod tersimpan di Secure Vault sebagai connector\n"
              "  `custom.runpod` — JANGAN tulis kunci ke file env, file config,\n"
              "  chat, atau log.\n"
              "  Yang belum ada: helper connector\n"
              f"    {HELPER}\n"
              "  Kalau helper belum dibuat, tunggu connector doc custom.runpod\n"
              "  selesai, lalu jalankan lagi. Jangan isi kunci dengan cara lain.",
              file=sys.stderr)
        sys.exit(2)


def _call_helper(argv):
    """Jalankan satu perintah helper, kembalikan JSON stdout-nya.
    Helper exit bukan 0 -> RuntimeError dengan detail stderr (dibatasi)."""
    ensure_connector()
    cmd = [sys.executable, HELPER] + argv
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip()[:1000]
        raise RuntimeError(
            f"helper runpod {' '.join(argv[:2])} gagal "
            f"(exit {r.returncode}): {detail}")
    if not r.stdout.strip():
        return {}
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(
            f"helper runpod {' '.join(argv[:2])}: respons bukan JSON: "
            f"{r.stdout[:300]!r}")


def list_pods():
    return _call_helper(["list-pods"])


def get_balance():
    """Bacaan tanpa efek samping — bukti credential bekerja.

    (Dulu bernama get_user / perintah helper `get-user`; perintah itu
    TIDAK ADA di helper v2 yang nyata — diganti `get-balance`,
    GET /v2/billing/balance, yang memang ada di helper.)
    """
    return _call_helper(["get-balance"])


def create_pod(name, image, gpu_type_id, container_disk_gb=50,
               volume_gb=0, ports=("8000/http", "8770/http"), env=None):
    # Port 8000 = render service; 8770 = Web UI Cukmai Rendering Studio
    # (jalan di dalam pod sejak 2026-12-13, supaya Magrib bisa membuka UI
    # lewat https://<podid>-8770.proxy.runpod.net).
    # Body REST API v2 (skema CreatePodRequest di
    # https://api.runpod.io/v2/openapi.json): field v1 (imageName,
    # gpuTypeIds, containerDiskInGb, volumeInGb, volumeMountPath) DITOLAK
    # API v2 dengan 422, jadi jangan dipakai lagi.
    if isinstance(ports, str):
        ports = [ports]
    body = {
        "name": name,
        "image": image,
        "gpu": {"id": gpu_type_id, "count": 1},
        "disk": container_disk_gb,
        "ports": list(ports),
        "env": env or {},
    }
    if volume_gb:
        if volume_gb < 10:
            raise ValueError("volume_gb minimal 10 (PersistentMount v2)")
        # PersistentMount v2: {"size": GB (min 10), "path": ...}.
        # Path /app/work = WORK_ROOT layanan render di pod.
        body["mounts"] = {"persistent": {"size": volume_gb,
                                         "path": "/app/work"}}
    # Helper membaca body dari file JSON (bukan argumen) — file ini tidak
    # berisi secret apa pun (nama, image, GPU, env HF_HOME), dan dihapus
    # lagi setelah dipakai.
    fd, path = tempfile.mkstemp(prefix="cukmai-pod-body-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(body, f)
        return _call_helper(["create-pod", path])
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def get_pod(pod_id):
    return _call_helper(["get-pod", pod_id])


def terminate_pod(pod_id):
    return _call_helper(["terminate-pod", pod_id])


def service_url(pod_id, port=8000):
    # RunPod memberi proxy publik per port: <podid>-<port>.proxy.runpod.net
    return f"https://{pod_id}-{port}.proxy.runpod.net"


if __name__ == "__main__":
    print("Modul ini dipakai oleh deploy_pod.sh / stop_pod.sh, "
          "bukan dijalankan langsung.", file=sys.stderr)
    sys.exit(1)
