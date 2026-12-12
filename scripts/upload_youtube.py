#!/usr/bin/env python3
"""upload_youtube.py — upload hasil render Cukmai ke channel aero tune.
PERSIAPAN SAJA. Skrip ini TIDAK PERNAH dijalankan otomatis dan TIDAK PERNAH
meng-upload tanpa persetujuan eksplisit Magrib per video.

Aturan keras (ditegakkan skrip, bukan janji):
  1. WAJIB ada --approve-file: file JSON persetujuan yang ditulis Magrib/
     parent untuk SATU video ini, berisi:
       {"approved_by": "Magrib", "video_slug": "<slug proyek>",
        "action": "upload" | "upload+publish",
        "approved_at": "2026-12-12T15:00:00+07:00"}
     Tanpa file ini, atau approved_by bukan "Magrib", atau video_slug tidak
     cocok dengan nama file video, atau approved_at lebih dari 7 hari lalu:
     skrip MENOLAK dan keluar (kode 2) sebelum menyentuh YouTube.
  2. Upload selalu sebagai PRIVATE dulu (strategi Jeane Studio v5).
     Publish ke Public HANYA kalau --publish DAN action persetujuan adalah
     "upload+publish".
  3. Kredensial dipakai dari instalasi Jeane Studio v5 yang sudah ada di VM:
       ~/workspace/tools/music-factory/data/credentials/youtube_token.json
     (refresh_token Magrib, sudah terverifikasi) dan engine-code/youtube.py
     (build_service + upload_video). Skrip ini TIDAK membuat koneksi baru
     dan TIDAK PERNAH mencetak isi kredensial.
  4. --dry-run memakai DryRunYouTube (simulasi, tanpa jaringan YouTube).

Pakai (manual, oleh parent setelah Magrib menyetujui satu video):
  python3 scripts/upload_youtube.py --video hasil/accoustic.mp4 \\
      --chapters hasil/accoustic_chapters.txt \\
      --title "Judul Video" --description "..." --tags "aero tune,musik" \\
      --approve-file approvals/accoustic.json
  # publish (hanya bila approval action = upload+publish):
  python3 scripts/upload_youtube.py ... --publish
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

STAGING = os.path.expanduser("~/workspace/tools/music-factory")
TOKEN_PATH = os.path.join(STAGING, "data", "credentials", "youtube_token.json")
YOUTUBE_PY = os.path.join(STAGING, "engine-code", "youtube.py")


def fail(msg, code=2):
    print(f"DITOLAK: {msg}", file=sys.stderr)
    sys.exit(code)


def load_approval(path, video_slug, want_publish):
    if not path or not os.path.isfile(path):
        fail("--approve-file wajib: file persetujuan Magrib untuk video ini tidak ada.")
    try:
        ap = json.load(open(path, encoding="utf-8"))
    except Exception as e:
        fail(f"file persetujuan tidak bisa dibaca: {e}")
    if ap.get("approved_by") != "Magrib":
        fail("approved_by harus 'Magrib'.")
    if ap.get("video_slug") != video_slug:
        fail(f"video_slug persetujuan ({ap.get('video_slug')!r}) tidak cocok "
             f"dengan video ini ({video_slug!r}).")
    action = ap.get("action")
    if action not in ("upload", "upload+publish"):
        fail("action persetujuan harus 'upload' atau 'upload+publish'.")
    if want_publish and action != "upload+publish":
        fail("publish diminta tapi persetujuan hanya 'upload' (bukan 'upload+publish').")
    try:
        at = datetime.fromisoformat(str(ap.get("approved_at", "")).replace("Z", "+00:00"))
    except ValueError:
        fail("approved_at tidak valid (pakai format ISO, mis. 2026-12-12T15:00:00+07:00).")
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) - at > timedelta(days=7):
        fail("persetujuan sudah lebih dari 7 hari — minta persetujuan baru dari Magrib.")
    return ap


def build_description(base, chapters_path):
    desc = base or ""
    if chapters_path and os.path.isfile(chapters_path):
        ch = open(chapters_path, encoding="utf-8").read().strip()
        if ch:
            desc = (desc + "\n\nChapters:\n" + ch).strip()
    return desc[:5000]


def main():
    ap = argparse.ArgumentParser(description="Upload hasil render ke YouTube (butuh persetujuan Magrib).")
    ap.add_argument("--video", required=True, help="File mp4 hasil render")
    ap.add_argument("--chapters", help="File chapters .txt (ditempel ke deskripsi)")
    ap.add_argument("--title", required=True, help="Judul video (maks 100 karakter)")
    ap.add_argument("--description", default="", help="Deskripsi video")
    ap.add_argument("--tags", default="", help="Tag dipisah koma")
    ap.add_argument("--approve-file", required=True, help="File JSON persetujuan Magrib (wajib)")
    ap.add_argument("--publish", action="store_true", help="Publish ke Public (butuh approval upload+publish)")
    ap.add_argument("--dry-run", action="store_true", help="Simulasi tanpa upload beneran")
    args = ap.parse_args()

    if not os.path.isfile(args.video) or os.path.getsize(args.video) == 0:
        fail(f"file video tidak ada / kosong: {args.video}")
    slug = os.path.splitext(os.path.basename(args.video))[0]
    approval = load_approval(args.approve_file, slug, args.publish)
    print(f"Persetujuan OK: {approval['approved_by']} @ {approval['approved_at']} "
          f"(action: {approval['action']})")

    if args.dry_run:
        sys.path.insert(0, os.path.dirname(YOUTUBE_PY))
        import youtube as yt
        svc = yt.DryRunYouTube()
        info = svc.get_channel_info()
        print(f"[DRY-RUN] channel simulasi: {info['yt_channel_title']}")
        vid = svc.upload_video(args.video, args.title,
                               build_description(args.description, args.chapters),
                               [t.strip() for t in args.tags.split(",") if t.strip()])
        print(f"[DRY-RUN] simulasi upload OK, video id simulasi: {vid}")
        if args.publish:
            svc.set_privacy(vid, "public")
            print("[DRY-RUN] simulasi publish OK")
        return 0

    if not os.path.isfile(TOKEN_PATH):
        fail(f"token YouTube staging tidak ditemukan: {TOKEN_PATH} "
             "(instalasi Jeane Studio v5 belum lengkap — jangan buat koneksi baru tanpa Magrib).")
    if not os.path.isfile(YOUTUBE_PY):
        fail(f"youtube.py staging tidak ditemukan: {YOUTUBE_PY}")
    token = json.load(open(TOKEN_PATH, encoding="utf-8"))
    if not token.get("refresh_token"):
        fail("youtube_token.json tidak berisi refresh_token.")
    sys.path.insert(0, os.path.dirname(YOUTUBE_PY))
    import youtube as yt

    service = yt.build_service(token["refresh_token"], token["client_id"],
                               token["client_secret"])
    info = yt.get_channel_info(service)
    print(f"Channel terverifikasi: {info.get('yt_channel_title', '?')} "
          f"(id cocok: {info.get('yt_channel_id') == 'UCEwEb_nDQSOxtLAfC8eNqfw'})")

    desc = build_description(args.description, args.chapters)
    tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    print(f"Upload sebagai PRIVATE: {args.video} ({os.path.getsize(args.video) / 1e9:.2f} GB) ...")
    video_id = yt.upload_video(service, args.video, args.title, desc, tags,
                               category_id="10", privacy="private")
    print(f"UPLOAD OK (private): https://www.youtube.com/watch?v={video_id}")
    if args.publish:
        yt.set_privacy(service, video_id, "public")
        print(f"PUBLISH OK: video {video_id} sekarang Public.")
    else:
        print("Video masih Private. Publish hanya dengan --publish + approval 'upload+publish'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
