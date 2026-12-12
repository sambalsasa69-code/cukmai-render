#!/usr/bin/env python3
"""render_client.py — kirim proyek ke pod Cukmai Rendering, pantau, unduh hasil.

Pakai:
  python3 scripts/render_client.py --pod-url https://<podid>-8000.proxy.runpod.net \
      --project ~/workspace/cukmai-render/app/proyek/accoustic \
      --out ~/workspace/cukmai-render/app/proyek/accoustic/hasil

--project bisa berupa folder proyek (audio/, images/, config.json, ...) atau
folder _kirim/<slug>/ hasil staging aplikasi laptop. Folder _cache tidak
ikut di-zip. Hasil (mp4 + chapters) disimpan ke --out.

Keluar dengan kode 0 hanya kalau mp4 berhasil diunduh dan ukurannya > 0.
Kode 1 = gagal (pesan error dari pod ditampilkan apa adanya).
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import zipfile

POLL_SEC = 30


def _req(method, url, data=None, headers=None, timeout=120):
    # Proxy RunPod (Cloudflare) memblokir User-Agent default Python-urllib
    # (HTTP 403 error code 1010) — pakai UA browser standar.
    h = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, method=method, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _zip_project(project_dir, zip_path):
    project_dir = os.path.abspath(project_dir)
    if not os.path.isfile(os.path.join(project_dir, "config.json")):
        raise SystemExit(f"ERROR: {project_dir} tidak berisi config.json")
    if not os.path.isdir(os.path.join(project_dir, "audio")):
        raise SystemExit(f"ERROR: {project_dir} tidak berisi folder audio/")
    base = os.path.basename(project_dir.rstrip(os.sep))
    # ZIP output ditaruh di dalam folder proyek (hasil/) — folder itu + file
    # ZIP-nya sendiri HARUS dikecualikan, kalau tidak ZIP akan menelan
    # output-nya sendiri dan membengkak tanpa henti (pernah 86 GB).
    zip_path_abs = os.path.abspath(zip_path)
    zip_dir = os.path.dirname(zip_path_abs)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(project_dir):
            dirs[:] = [d for d in dirs if d != "_cache"
                       and os.path.abspath(os.path.join(root, d)) != zip_dir]
            for f in files:
                full = os.path.join(root, f)
                if os.path.abspath(full) == zip_path_abs:
                    continue
                rel = os.path.join(base, os.path.relpath(full, project_dir))
                zf.write(full, rel)
    return base


def main():
    ap = argparse.ArgumentParser(description="Kirim proyek ke pod Cukmai Rendering.")
    ap.add_argument("--pod-url", required=True, help="Service URL pod, mis. https://<id>-8000.proxy.runpod.net")
    ap.add_argument("--project", required=True, help="Folder proyek (berisi config.json + audio/)")
    ap.add_argument("--out", required=True, help="Folder tujuan hasil (mp4 + chapters)")
    ap.add_argument("--poll", type=int, default=POLL_SEC, help="Jeda polling status (detik)")
    args = ap.parse_args()
    pod_url = args.pod_url.rstrip("/")

    print("==> Cek health pod ...")
    code, body = _req("GET", pod_url + "/health", timeout=30)
    if code != 200:
        print(f"ERROR: health check gagal (HTTP {code}): {body[:300]!r}")
        return 1
    health = json.loads(body)
    print(f"    engine: {health.get('engine_import_ok')} | nvenc: "
          f"{health.get('ffmpeg', {}).get('has_nvenc_encoder')} | "
          f"gpu: {health.get('gpu', {}).get('devices')}")

    zip_path = os.path.join(args.out, "_upload.zip")
    os.makedirs(args.out, exist_ok=True)
    slug = _zip_project(args.project, zip_path)
    print(f"==> ZIP dibuat: {zip_path} ({os.path.getsize(zip_path) / 1e6:.1f} MB), slug: {slug}")

    print("==> Mengirim ke pod (bisa lama, file besar) ...")
    with open(zip_path, "rb") as f:
        data = f.read()
    code, body = _req("POST", pod_url + "/render", data=data,
                      headers={"Content-Type": "application/zip",
                               "X-Project-Slug": slug}, timeout=600)
    if code not in (200, 202):
        print(f"ERROR: /render menolak (HTTP {code}): {body[:500]!r}")
        return 1
    job_id = json.loads(body)["job_id"]
    print(f"    job: {job_id} — polling tiap {args.poll} dtk ...")

    while True:
        time.sleep(args.poll)
        code, body = _req("GET", pod_url + f"/status?id={job_id}", timeout=30)
        if code != 200:
            print(f"    status? HTTP {code}: {body[:200]!r}")
            continue
        st = json.loads(body)
        state = st.get("state")
        tail = (st.get("log_tail") or [""])[-1]
        print(f"    [{time.strftime('%H:%M:%S')}] {state} — {tail[:160]}")
        if state == "done":
            break
        if state == "failed":
            print(f"ERROR: render gagal: {st.get('error')}")
            print("Log tail:")
            print("\n".join(st.get("log_tail") or []))
            return 1

    out = st.get("output") or {}
    for key in ("mp4", "chapters"):
        fname = out.get(key)
        if not fname:
            continue
        dest = os.path.join(args.out, fname)
        print(f"==> Mengunduh {fname} ...")
        code, body = _req("GET", pod_url + f"/download?id={job_id}&file={fname}", timeout=1800)
        if code != 200:
            print(f"ERROR: unduh {fname} gagal (HTTP {code}): {body[:200]!r}")
            return 1
        with open(dest, "wb") as f:
            f.write(body)
        print(f"    tersimpan: {dest} ({os.path.getsize(dest) / 1e6:.1f} MB)")
    mp4 = os.path.join(args.out, out.get("mp4", ""))
    if not out.get("mp4") or not os.path.isfile(mp4) or os.path.getsize(mp4) == 0:
        print("ERROR: file mp4 tidak ada / kosong setelah unduh.")
        return 1
    print("SELESAI: hasil render aman di", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
