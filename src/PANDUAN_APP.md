# Cukmai Rendering Studio (aplikasi laptop)

## Pasang sekali
1. Pasang Python 3.10+ dari python.org (centang **Add python.exe to PATH**).
2. Token Kaggle (pilih salah satu), di kaggle.com akun sambalsasa87 > Settings > API:
   - **Token baru (disarankan):** klik **Generate New Token**, salin tokennya, simpan sebagai file
     `C:\Users\<nama>\.kaggle\access_token` (isi file = token saja; nama `access_token.txt` juga bisa).
   - **Legacy:** klik **Create Legacy API Key**, file `kaggle.json` taruh di `C:\Users\<nama>\.kaggle\`.
   Token cuma disimpan di laptop, jangan dikirim ke chat atau ke siapa pun.
   Setelah itu di aplikasi klik **Tes login**; harus muncul "Login OK sebagai sambalsasa87".
3. Salin folder `app` ini ke laptop (lokasi bebas).

## Pakai
1. Klik dua kali `start_cukmai.bat`. Paket kaggle dipasang otomatis kalau belum ada (butuh internet), lalu browser terbuka di http://localhost:8770.
   Kalau masih muncul "Paket kaggle belum terpasang", klik tombol **Pasang paket kaggle** di aplikasi.
2. **+ Proyek baru**, lalu tarik file ke kotak upload di kiri (atau klik + Lagu, + Gambar, + CTA, + Logo, + Lirik). Nomor urut diberi otomatis, urutan lagu bisa diubah dengan ▲▼, gambar per lagu diganti dengan 🖼. Isinya disimpan ke:
   - `audio/` lagu (01 Judul - Artis.mp3 ...)
   - `images/` gambar per lagu (nomor sama dengan lagunya)
   - `lyrics/` opsional (.lrc/.txt), `cta/` video greenscreen subscribe, `logo.png` opsional
3. Klik **↻**, atur di panel kanan, tekan **▶** untuk preview live (spektrum ikut lagu),
   **Sambutan** untuk lihat pembukaan. Klik **Simpan**.
4. Centang proyek yang mau dirender (maks 10), klik **Kirim & Render**.
   Aplikasi upload aset sebagai dataset privat lalu menyuruh Kaggle menjalankan notebook
   "Cukmai Rendering" (GPU T4 x2, dibuat otomatis saat kirim pertama). Setelah log bilang terkirim, laptop boleh dimatikan.
5. Nanti klik **Cek status**. Kalau `complete`, klik **Unduh hasil**: video + chapters YouTube
   masuk ke `proyek/<nama>/hasil/`.

## Perkiraan waktu (GPU T4 x2)
- Proyek diantre satu per satu (2 GPU per proyek), persiapan proyek berikutnya jalan bareng render.
- Tanpa lirik: ±5-6 menit per proyek 7 lagu. 10 proyek ±1 jam.
- Dengan lirik karaoke (pisah vokal + whisper): ±20-25 menit per proyek. 10 proyek ±3,5-4,5 jam.
- Batas Kaggle: 12 jam per sesi, kuota GPU 30 jam per minggu.

## Background video
Tarik video ke kotak upload (atau 🖼 di lagu tertentu). Video dengan nama berisi "cta"/"subscribe" masuk ke CTA; video lain jadi background lagu.
Klip ≤30 dtk diputar maju-mundur, footage panjang diulang biasa. Atur di Pengaturan > Background (mode ulang, blur, kecerahan video).
Preview klip pendek: aplikasi membuat sekali klip maju+mundur (folder _cache di proyek, pakai ffmpeg yang terpasang otomatis), lalu diputar mulus. Hasil render Kaggle tidak memakai _cache.

## Jalur notebook manual (tanpa antre API)
Kalau render lewat API lama antre, pakai tombol **Jalur notebook manual**: aplikasi hanya upload dataset proyek, lalu lo jalankan sendiri.
1. Klik Jalur notebook manual, tunggu log "DATASET SIAP", lalu **Unduh notebook**.
2. kaggle.com > Create > New Notebook > File > Import Notebook > pilih `cukmai_rendering.ipynb`.
3. Add Input: dataset `cukmai-<nama proyek>` (+ `studio-audio-models` kalau karaoke dinyalakan). Accelerator: GPU T4 x2. Internet: On.
4. Run All dan biarkan tab terbuka. Hasil: panel Output di kanan (`<nama>.mp4` + chapters).

## Template & preset (baru)
Di panel kanan paling atas ada **Preset 1-Klik** (10 tema) dan **Layout template** (8 pilihan):
vinyl_classic (bawaan), cinema_minimal, center_vinyl, glass_card, lofi_cafe, cassette_retro, lyric_focus, split_magazine.
Preset mengatur template + warna + partikel + blur + gaya spektrum sekaligus; setelah itu semua kolom masih bisa diubah. Klik **Simpan** lalu **Kirim & Render**.
Catatan: pilihan kiri/kanan (`layout_side`) hanya berlaku di template vinyl_classic. Template lyric_focus otomatis memperbesar lirik karaoke.
