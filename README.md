# Cukmai RenderQona — Cukmai Rendering di RunPod

Render video kompilasi musik Magrib (layout vinyl, spektrum, lirik karaoke)
di pod GPU RunPod, bukan lagi di Kaggle. Aplikasi laptop tetap jadi tempat
menyiapkan proyek + mengedit template; yang pindah hanya mesin render-nya.

**Status (2026-12-12, sore): BUILD SELESAI + tombol RunPod di UI, siap
deploy.** Tombol RunPod sudah ada di UI (izin Magrib 2026-12-12), nama image
resmi sudah ditetapkan (`ghcr.io/sambalsasa69-code/cukmai-render:latest`),
uji render pertama ditetapkan 1 lagu. Yang belum: kunci API RunPod dan
build image pertama (lihat "Yang masih dibutuhkan").

## Arsitektur

```
Magrib (Poco / laptop)
   │  edit template & config MANUAL lewat UI web (port 8770, di VM ini)
   ▼
Cukmai Rendering Studio — app/cukmai_app_runpod.py (port 8770)
   │  proyek di app/proyek/<nama>/ (audio/images/lyrics/cta/logo/config.json)
   ├─► Kaggle (fallback, tidak berubah): dataset + notebook 3 sel, GPU T4 x2
   └─► RunPod (baru): ZIP proyek ──► render_server.py di pod (port 8000)
                                       │  cukmai_engine.py (ter-patch 1 baris)
                                       │  GPU RTX A5000/A4500 (NVENC)
                                       ▼
                                     mp4 + chapters ──► app/proyek/<nama>/hasil/
   │  upload ke YouTube HANYA dengan persetujuan Magrib per video
   ▼
YouTube aero tune (upload sebagai Private dulu, publish terpisah)
```

## Isi folder

| File | Keterangan |
|---|---|
| `Dockerfile` | Image render: runpod/pytorch CUDA 12.4 + ffmpeg (libass+nvenc) + faster-whisper + onnxruntime-gpu + model UVR + font Poppins |
| `render_server.py` | Layanan HTTP di pod: `POST /render`, `GET /status`, `GET /download`, `GET /health` (stdlib saja) |
| `src/cukmai_engine.py` | Engine ASLI Magrib (128.729 byte, SHA256 `07af69b3…`, jangan diubah) |
| `src/cukmai_engine.patched.py` | Engine untuk image: **1 baris diubah** — pencarian model UVR juga di `CUKMAI_MODEL_DIR` / `/app/models` / `models/` (fallback Kaggle tetap ada) |
| `src/cukmai_app.py`, `src/cell1_install.py`, `src/PANDUAN*.md` | Salinan sumber asli (referensi, jangan diubah) |
| `app/cukmai_app_runpod.py` | Aplikasi laptop + transport RunPod (Kaggle utuh sebagai fallback) |
| `app/cukmai_engine.py` | Salinan engine ter-patch untuk staging ZIP |
| `app/cell1_install.py` | Salinan sel install Kaggle (dipakai notebook Kaggle) |
| `app/index.html` | UI asli Magrib (70.378 byte) + tombol RunPod ditambahkan 2026-12-12 dengan izin Magrib (diff: hanya 3 baris HTML + handler JS; tombol Kaggle utuh) |
| `app/runpod_config.example.json` | Contoh config pod (salin jadi `runpod_config.json`, isi `pod_url`) |
| `app/proyek/uji-satu-lagu/` | Proyek contoh 1 lagu (nada 440 Hz 10 dtk + gambar polos) untuk verifikasi staging — ganti audio/gambar lewat UI untuk uji sungguhan |
| `.github/workflows/build-image.yml` | GitHub Actions: build + push image ke GHCR (jalur build yang disarankan, karena Docker tidak ada di VM) |
| `models/README.txt` | Tempat salinan lokal model UVR (opsional, lihat bawah) |
| `scripts/runpod_api.py` | Pembungkus RunPod REST API v2 lewat helper connector (tanpa kunci di file/env, tidak pernah dicetak) |
| `scripts/deploy_pod.sh` | Nyalakan pod + tunggu health OK |
| `scripts/stop_pod.sh` | Matikan pod (kredit berhenti) |
| `scripts/render_client.py` | Kirim ZIP proyek ke pod, pantau, unduh hasil (CLI) |
| `scripts/upload_youtube.py` | Upload ke aero tune — **menolak tanpa file persetujuan Magrib** |
| `tests/test_render_server.py` | 25 cek otomatis (tanpa GPU) |
| `.env.example` | Contoh variabel env (tanpa nilai rahasia) |

## Keputusan penting (dan alasannya)

1. **Pod dulu, bukan serverless.** File proyek + mp4 hasil bisa ±2 GB; kirim-terima
   sebesar itu lewat serverless butuh storage tambahan. Pod juga paling mirip
   alur Kaggle sekarang. Pola pod sudah terbukti (batch CukmaiOver 10/10 di
   A5000, 10 Des 2026).
2. **1 GPU cukup.** Engine membagi lagu ke N GPU lewat subprocess worker; dengan
   `ng=1` semua lagu jalan di satu GPU. RTX A5000 (24 GB) jauh lebih kencang
   dari satu T4, plus NVENC. **Jangan A100/H100** — tidak ada NVENC.
3. **Base image `runpod/pytorch:2.4.0-py3.11-cuda12.4.1-devel-ubuntu22.04`**
   (PyTorch 2.4.1, CUDA 12.4.1, Python 3.11) — tag terverifikasi sebagai
   template resmi RunPod.
4. **ffmpeg statis BtbN** (bukan apt) — supaya filter `ass` (libass,
   untuk lirik karaoke) + encoder `h264_nvenc` pasti ada. Build **gagal**
   kalau salah satunya tidak terdeteksi. (Sebelumnya johnvansickle 7.0.2 —
   ternyata tidak punya nvenc, build pertama gagal di gate ini.)
5. **Model UVR terverifikasi.** `UVR-MDX-NET-Voc_FT.onnx`, URL resmi
   `github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/…`,
   66.762.490 byte, SHA256 `534b2070fcc7df514b13ef660dc8cbb328679c2374d04354a5c42bb14ecce111`
   (dua sumber independen). Build mengecek ukuran + SHA256. Kalau Magrib
   punya salinan dari dataset Kaggle `studio-audio-models`, taruh di `models/`
   sebelum build — salinan lokal itu yang dipakai (SHA tetap dicek).
6. **Whisper large-v3 (~3 GB) TIDAK di-bake** (default `BAKE_WHISPER=0`).
   Alasan: +3 GB bikin image besar dan push/pull lama; faster-whisper
   mengunduh sekali saat render karaoke pertama dan menyimpannya di `HF_HOME`.
   Dengan network volume, unduhan bertahan antar pod. Kalau mau bake:
   `docker build --build-arg BAKE_WHISPER=1 .`
7. **Font:** Poppins Bold/SemiBold/Medium diunduh dari `google/fonts` saat
   build ke `/app/assets/fonts/`; fallback DejaVu dari apt. Font milik
   pengguna di `input_dir/fonts/` tetap didahulukan engine (tidak berubah).
8. **Template/config tetap manual oleh Magrib.** UI web tidak diubah
   nilainya; `cukmai_app_runpod.py` hanya menambah transport + endpoint API
   RunPod. Nilai default template/config engine tidak diubah. Tombol RunPod
   ditambahkan ke UI 2026-12-12 dengan izin Magrib — hanya 1 tombol kirim
   + 1 tombol status pod + 1 baris status; semua tombol Kaggle utuh.
9. **Upload YouTube bergate persetujuan.** `upload_youtube.py` menolak
   (exit 2) tanpa file persetujuan JSON Magrib untuk video itu
   (`approved_by: Magrib`, `video_slug` cocok, `action` cocok, umur ≤ 7 hari).
   Upload selalu sebagai Private dulu; publish butuh `--publish` +
   approval `upload+publish`.
10. **Tidak ada secret di repo — kunci hanya di Secure Vault.**
    Kunci API RunPod tersimpan sebagai connector `custom.runpod`
    (connected 2026-12-12). Launcher (`scripts/runpod_api.py`) tidak pernah
    menerima, mencetak, atau menyimpan nilai kunci: semua request ber-auth
    pergi lewat helper connector
    (`~/workspace/custom-connectors/custom.runpod/bin/runpod.py`, lihat
    `scripts/CONNECTOR_CONTRACT.md`). Cara lama (env `RUNPOD_API_KEY` /
    file `~/.config/cukmai-render/runpod_api_key`) sudah dihapus dari kode
    dan dokumen 2026-12-12 — jangan dipakai lagi. Token YouTube dipakai dari
    instalasi Jeane Studio v5 yang sudah ada
    (`~/workspace/tools/music-factory/data/credentials/`).

## Cara build image

Docker **tidak tersedia di VM ini**, jadi build belum bisa dijalankan di sini.
Dua jalur — yang disarankan nomor 1:

**1. GitHub Actions (disarankan).** Push folder ini ke repo GitHub (mis.
`sambalsasa69-code/cukmai-render`); file `.github/workflows/build-image.yml`
sudah siap: setiap push ke `main` (atau tombol Run workflow) build image dan
push ke `ghcr.io/sambalsasa69-code/cukmai-render:latest` memakai
`GITHUB_TOKEN` (tanpa secret tambahan). Setelah push pertama, atur
visibilitas paket GHCR ke **Public** (Package settings → Change visibility)
supaya RunPod bisa menarik image tanpa login.

**2. Docker di mesin lain / VM nanti.** Di laptop Magrib (Docker Desktop)
atau setelah Docker dipasang di VM ini (`sudo apt install docker.io`):

```bash
cd ~/workspace/cukmai-render
# opsional: taruh salinan lokal model UVR di models/ (lihat Keputusan 5)
docker build -t ghcr.io/sambalsasa69-code/cukmai-render:latest .
docker push ghcr.io/sambalsasa69-code/cukmai-render:latest
```

Build akan gagal dengan jelas kalau: ffmpeg tanpa `ass`/`h264_nvenc`, model UVR
ukurannya/SHA-nya tidak cocok, atau import Python gagal.

## Cara deploy (saat kunci API sudah ada)

Kunci API RunPod sudah tersimpan di Secure Vault sebagai connector
`custom.runpod` (connected 2026-12-12) — **jangan** export kunci ke shell,
jangan simpan ke file env/config. Launcher memakai helper connector
(`~/workspace/custom-connectors/custom.runpod/bin/runpod.py`, lihat
`scripts/CONNECTOR_CONTRACT.md`) dan gagal dengan pesan jelas kalau helper
belum tersedia.

```bash
# 1. Bukti credential bekerja (bacaan tanpa efek samping):
python3 ~/workspace/custom-connectors/custom.runpod/bin/runpod.py list-pods
#    Harus menjawab JSON daftar pod. Kalau helper belum ada / error,
#    berhenti di sini — jangan lanjut deploy.
#    (Perintah `get-user` TIDAK ADA di helper v2 — jangan dipakai.
#     `get-balance` butuh scope billing:read yang tidak dimiliki kunci
#     ini (2026-12-12: 403) — cek saldo di konsol RunPod.)

# 2. Nyalakan pod (default GPU RTX A5000, disk 50 GB, image resmi sudah default):
./scripts/deploy_pod.sh
#    Simpan URL service yang dicetak. State pod ada di .pod_state.json.

# 3a. Render dari aplikasi web (VM, port 8770):
cp app/runpod_config.example.json app/runpod_config.json
#    isi "pod_url" dengan Service URL dari langkah 2, lalu:
python3 app/cukmai_app_runpod.py
#    Buka http://localhost:8770 (atau lewat browser cloud) — pilih proyek,
#    edit template manual, lalu klik "Kirim & Render (RunPod)".
#    Tombol "Status pod" menunjukkan apakah pod_url terisi dan pod sehat.

# 3b. Atau render dari CLI:
python3 scripts/render_client.py --pod-url <service-url> \
    --project app/proyek/<nama> --out app/proyek/<nama>/hasil

# 4. Matikan pod SETELAH hasil diunduh (file di pod tanpa volume akan hilang):
./scripts/stop_pod.sh
```

## Audit migrasi v1 → v2 (2026-12-12)

Klaim agen connector ("launcher masih memanggil v1") **terbukti benar
untuk bentuk payload**, bukan untuk URL: tidak ada URL `rest.runpod.io`
atau path `/v1` yang dipanggil hidup-hidup — yang tersisa hanya 2 sebutan
di komentar dan 1 body create-pod berbentuk v1. Semua sudah diperbaiki
dan diverifikasi terhadap skema OpenAPI resmi
https://api.runpod.io/v2/openapi.json (diakses 2026-12-12):

- **Body create-pod** (`scripts/runpod_api.py:create_pod`): dulu v1
  (`imageName`, `gpuTypeIds`, `containerDiskInGb`, `volumeInGb`,
  `volumeMountPath`, `ports` string) — API v2 menolak field tak dikenal
  dengan 422. Sekarang v2: `{"name", "image", "gpu": {"id", "count"},
  "disk", "ports": ["8000/http"], "env"}` + opsional
  `"mounts": {"persistent": {"size", "path": "/app/work"}}`.
- **Status polling** (`scripts/deploy_pod.sh`): dulu membaca
  `desiredStatus` (tidak ada di v2 — 0 hasil di OpenAPI) dan gagal pada
  `FAILED` (itu status antrean, bukan status pod). Sekarang hanya
  `status`, dengan status gagal `ERROR|EXITED|TERMINATED` sesuai enum
  `PodStatus` v2. Tambahan: jawaban create 202 (`QUEUED`, GPU penuh)
  sekarang ditolak dengan pesan jelas dan tanpa menulis `.pod_state.json`.
- **Bukti credential**: perintah `get-user` **tidak ada** di helper v2
  yang nyata — diganti `get-balance` (GET /v2/billing/balance) di
  `scripts/runpod_api.py`, `scripts/CONNECTOR_CONTRACT.md`, dan dokumen
  ini. Host terdaftar yang benar adalah `api.runpod.io` (bukan
  `rest.runpod.io`, yang pensiun 15 Nov 2026).
- **Tidak berubah**: helper connector (`bin/runpod.py`) dan doc-nya,
  `app/index.html`, dan semua credential. Verifikasi ulang: sintaks
  Python + bash lolos, adapter diuji dengan stub helper, grep akhir
  membuktikan tidak ada lagi `rest.runpod.io` / field v1 di `scripts/`
  kecuali catatan historis ini.

## Alur pakai dari UI

1. Jalankan `python3 app/cukmai_app_runpod.py` (port 8770).
2. Buka UI di browser (dari VM ini; Magrib lewat panel browser di chat).
   UI asli tampil — proyek, upload lagu/gambar/lirik, preview live, preset
   10 tema + 8 template, semua seperti di laptop.
3. **Magrib edit nilai template/config manual** di UI, klik Simpan.
4. Kirim & Render: ada dua jalur di UI — tombol Kaggle "Kirim & Render"
   (jalur lama, utuh) dan tombol RunPod "Kirim & Render (RunPod)" yang
   memanggil `/api/runpod/send` (backend yang sama dengan `render_client.py`).
   Tombol "Status pod" mengecek `pod_url` + health pod.
5. Hasil (`<slug>.mp4` + `<slug>_chapters.txt`) masuk ke `proyek/<nama>/hasil/`.
6. Upload ke YouTube: hanya lewat `scripts/upload_youtube.py` dengan file
   persetujuan Magrib per video (lihat Keputusan 9).

## Perkiraan biaya (RTX A5000, ~$0,28/jam)

| Beban | Waktu (acuan T4 x2) | Biaya pod |
|---|---|---|
| 1 proyek, 7 lagu, tanpa lirik | ±5–6 mnt | ±$0,03 |
| 1 proyek, 7 lagu, karaoke | ±20–25 mnt | ±$0,10–0,12 |
| 10 proyek karaoke | ±3,5–4,5 jam | ±$1,0–1,3 |
| 10 proyek tanpa lirik | ±1 jam | ±$0,28 |

Pod hanya ditagih saat jalan; `stop_pod.sh` setelah unduh hasil. Saldo
Magrib terakhir tercatat $10,56 (10 Des 2026) — cukup untuk beberapa batch.
Kecepatan pasti di 1× A5000 vs 2× T4 belum terukur (butuh render pertama).

## Yang sudah diverifikasi

- **Engine dibaca penuh** (2.430 baris): `render_batch` sekuensial + `prepare()`
  latar, `render_all` bagi lagu per frame ke subprocess worker per GPU
  (`chunk_XXX.mp4` + `.done` = resume), `finalize` concat + AAC 384k,
  output ±1,7 GB/27 mnt @8 Mbps. Dependensi lengkap: numpy, torch (lazy),
  Pillow, opencv-python (cv2), faster-whisper, onnxruntime; loudness via
  filter ffmpeg `loudnorm` (tanpa pyloudnorm).
- **Patch engine**: tepat 1 baris berubah (diff diverifikasi), sintaks lolos,
  file asli tidak berubah (SHA256 `07af69b3…` tetap).
- **Model UVR**: URL + ukuran + SHA256 terverifikasi dari dua sumber independen.
- **Base image**: tag terverifikasi sebagai template resmi RunPod.
- **Tes otomatis** `tests/test_render_server.py`: **25/25 lolos** — validasi ZIP
  (termasuk zip-slip), endpoint health/status/download, alur `/render` proyek
  mini (gagal dengan jujur tanpa GPU — state `failed`, bukan klaim `done`),
  aplikasi laptop menyajikan UI asli + API RunPod menolak rapi tanpa `pod_url`.
- **Gate upload**: 3 cek — tanpa approval ditolak (exit 2), approval salah
  ditolak, dry-run dengan approval benar lolos simulasi.
- **Sintaks**: semua file Python (`py_compile`) + skrip bash (`bash -n`) lolos.
- **UI asli**: `index.html` 70.378 byte terpasang verbatim (SHA256 cocok),
  aplikasi menyajikannya + API `/api/projects`, `/api/runpod/*` menjawab.
- **Tombol RunPod di UI (2026-12-12):** `index.html` asli tidak berubah
  (SHA256 `22d7a66e…` tetap); diff hanya 3 baris HTML + handler JS RunPod;
  sintaks JS lolos `node --check`; tombol Kaggle utuh.
- **Aplikasi jalan di VM tanpa paket kaggle:** start di port 8770 tanpa
  percobaan `pip install` (auto-install hanya di Windows); `/api/projects`
  menjawab, token Kaggle `no_package` (transport Kaggle nonaktif di VM,
  transport RunPod yang utama); `/api/status` Kaggle gagal rapi (HTTP 500,
  pesan jelas) tanpa mematikan aplikasi.
- **Uji kering endpoint RunPod:** `POST /api/runpod/send` proyek
  `uji-satu-lagu` → `{"ok": true}`, lalu job `gagal` dengan log jelas
  "pod_url belum diisi di runpod_config.json"; kirim tanpa nama → HTTP 400;
  staging ZIP terverifikasi (config.json + engine ter-patch + mp3 + jpg).
- **Adapter credential (2026-12-12):** `scripts/runpod_api.py` memakai
  interface NYATA helper `custom.runpod` (`list-pods` / `get-pod` /
  `create-pod <body.json>` / `terminate-pod` / `get-balance`); diverifikasi
  dengan stub helper (semua operasi + error diteruskan + file body temp
  dibersihkan); tanpa helper, deploy gagal cepat exit 2 dengan pesan
  jelas dan tanpa `.pod_state.json`.
- **Audit migrasi v1 → v2 (2026-12-12):** lihat "Audit migrasi v1 → v2"
  di bawah "Cara deploy" — body create-pod, status polling, dan perintah
  bukti credential sudah v2; sisa v1 sudah dibersihkan.
- **Tes otomatis `tests/test_render_server.py`: 25/25 lolos** (dijalankan
  ulang setelah semua perubahan).

## Yang BELUM teruji (jujur)

- Build image Docker (tidak ada Docker di VM ini) — Dockerfile diverifikasi
  statis saja; build pertama bisa menemukan masalah (mis. tag base berubah,
  mirror apt, unduhan model).
- Render sungguhan (butuh GPU) — kecepatan A5000 vs T4 x2, NVENC runtime,
  unduhan whisper pertama, dan resume chunk `.done` belum terbukti.
- Deploy pod + health check end-to-end (butuh kunci API RunPod).
- Upload YouTube sungguhan (hanya dry-run yang diuji) — token staging ada
  dan `refresh_token` terisi, tapi otorisasi upload produksi Jeane Studio
  masih tercatat "pending" di goal instalasi.
- Konkurensi: penolakan job kedua (409) hanya dicek logikanya, belum diuji
  live dengan dua POST bersamaan.

## Yang masih dibutuhkan dari Magrib

1. **Bukti credential + build image** — kunci API sudah tersimpan di
   Secure Vault (`custom.runpod`, connected 2026-12-12) dan diganti
   2026-12-12 dengan kunci berscope pods (terbukti: `list-pods`
   menjawab 10 pod). Yang masih perlu: (a) image di-build + push ke
   `ghcr.io/sambalsasa69-code/cukmai-render:latest` (GitHub Actions,
   lihat "Cara build image") + visibilitas paket GHCR diatur Public.
   Catatan: `get-balance` butuh scope billing:read yang tidak dimiliki
   kunci ini — cek saldo di konsol RunPod, bukan lewat API.
2. **Nama image / registry** — ✅ disetujui Magrib 2026-12-12:
   `ghcr.io/sambalsasa69-code/cukmai-render:latest` (sudah default di
   `deploy_pod.sh`, `.env.example`, dan workflow GitHub Actions).
3. **Tombol RunPod di UI** — ✅ selesai 2026-12-12 (izin Magrib, diff
   terverifikasi hanya tambahan RunPod; tombol Kaggle utuh).
4. **Proyek pertama untuk uji render** — ✅ ditetapkan 2026-12-12: **1 lagu
   saja**. Proyek contoh `app/proyek/uji-satu-lagu/` sudah disiapkan
   (nada 440 Hz 10 dtk + gambar polos) — untuk uji sungguhan Magrib ganti
   audio/gambar lewat UI (lihat "Uji render pertama — 1 lagu").
5. **Persetujuan per video** — setiap upload YouTube butuh file persetujuan
   Magrib (format di `scripts/upload_youtube.py`).

## Checklist kesiapan deploy (saat helper connector sudah ada)

- [ ] Helper connector ada:
  `~/workspace/custom-connectors/custom.runpod/bin/runpod.py` (file-nya ada).
- [ ] Bukti credential bekerja (bacaan tanpa efek samping):
  `python3 ~/workspace/custom-connectors/custom.runpod/bin/runpod.py list-pods`
  menjawab JSON daftar pod (terbukti 2026-12-12: 10 pod, semua EXITED).
  Saldo TIDAK bisa dicek lewat API (kunci tanpa billing:read) — cek di konsol RunPod.
- [ ] Image sudah di-build + push ke
  `ghcr.io/sambalsasa69-code/cukmai-render:latest` (GitHub Actions, lihat
  "Cara build image") — cek tag-nya ada di paket GHCR repo yang dipakai.
- [ ] Visibilitas paket GHCR = **Public** (kalau private, pod tidak bisa
  menarik image tanpa kredensial).
- [ ] `docker build` lolos gate: ffmpeg punya filter `ass` + encoder
  `h264_nvenc`, model UVR ukuran + SHA256 cocok.
- [ ] `./scripts/deploy_pod.sh` mencetak Service URL + HEALTH OK
  (engine, ffmpeg ass/nvenc, GPU, model UVR).
- [ ] `app/runpod_config.json` terisi `pod_url` dari Service URL
  (salin dari `app/runpod_config.example.json`; file ini TIDAK berisi
  secret dan tidak di-commit).
- [ ] Aplikasi `python3 app/cukmai_app_runpod.py` jalan di port 8770;
  tombol "Status pod" di UI menunjukkan Pod OK.
- [ ] Uji render 1 lagu berhasil (lihat bawah) sebelum batch sungguhan.
- [ ] Setelah hasil diunduh: `./scripts/stop_pod.sh` (file di pod tanpa
  volume akan hilang kalau pod dimatikan sebelum unduh).

## Uji render pertama — 1 lagu

Tujuan: buktikan render + NVENC + unduhan di pod sebelum proyek sungguhan.
Karaoke dimatikan di uji ini supaya tidak menunggu unduhan model whisper
(~3 GB) — nyalakan karaoke di uji kedua kalau mau.

**Yang Magrib siapkan (lewat UI web port 8770):**

1. Buka UI, klik "+ Proyek baru", beri nama (mis. `uji-satu-lagu`).
2. Upload 1 file MP3 ke kotak Lagu (drag ke kotak upload atau tombol + Lagu).
3. Upload 1 gambar ke kotak Gambar/Video (tombol + Gambar/Video) — jadi
   background + cover vinyl lagu itu.
4. (Opsional) lirik `.lrc`/`.txt` kalau mau uji karaoke — lewati dulu untuk
   uji pertama.
5. Di panel Pengaturan, pilih template (mis. `vinyl_classic`), atur nilai
   lain seperti biasa, klik **Simpan**. (Nilai template tetap Magrib yang
   edit manual.)
6. Centang proyek itu.

**Perintah end-to-end (begitu checklist deploy di atas centang semua):**

```bash
cd ~/workspace/cukmai-render
./scripts/deploy_pod.sh              # tunggu HEALTH OK, catat Service URL
cp app/runpod_config.example.json app/runpod_config.json
# isi "pod_url" di app/runpod_config.json dengan Service URL tadi
python3 app/cukmai_app_runpod.py     # port 8770
# di UI: klik "Kirim & Render (RunPod)" untuk proyek yang dicentang
# pantau log di UI; hasil masuk ke app/proyek/<nama>/hasil/
./scripts/stop_pod.sh                # SETELAH hasil terunduh
```

**Yang dianggap lolos:** file `<slug>.mp4` + `<slug>_chapters.txt` ada di
`hasil/`, video bisa diputar, durasi ≈ durasi lagu + crossfade, dan log pod
tidak menunjukkan error. Kalau gagal, simpan log dari UI (`/api/runpod/job`)
dan kirim ke memey — jangan kirim ulang sebelum tahu penyebabnya.
Catatan: proyek contoh `app/proyek/uji-satu-lagu/` (nada 440 Hz 10 dtk +
gambar polos) sudah ada untuk verifikasi staging; untuk uji sungguhan di
pod, pakai lagu asli Magrib lewat langkah di atas.

## Keamanan

- Tidak ada API key, token, atau secret di repo ini. Kunci API RunPod hanya
  ada di Secure Vault (connector `custom.runpod`); launcher tidak pernah
  menerima/mencetak/menyimpan nilainya. `grep -rn "RUNPOD_API_KEY\|runpod_api_key" .`
  hanya menemukan penyebutan di dokumen yang menyatakan cara lama itu
  DILARANG/dihapus — tidak ada kode yang membaca kunci dari env/file.
- `.pod_state.json` (dibuat saat deploy) hanya berisi pod id + URL, tanpa secret.
- Jangan pernah commit file `.env` atau `runpod_config.json` yang berisi URL
  pod pribadi ke repo publik tanpa pikir ulang.
