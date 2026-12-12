# Cukmai Rendering — Panduan

## Dataset Kaggle
```
audio/     01 Judul - Artis.mp3, 02 ...        (urutan = nomor depan)
images/    01 bg.jpg, 02 bg.jpg ...            (1 gambar per lagu: jadi background blur + cover + label vinyl)
lyrics/    01 Judul - Artis.txt / .lrc          (opsional, nama sama dengan audio)
logo.png                                       (opsional, logo kanan atas; tanpa ini dibuat inisial channel)
cta/       subscribe.mp4                       (opsional, video greenscreen hijau)
overlays/  fonts/                              (opsional)
cukmai_engine.py                               (mesin render, wajib ada di salah satu input)
```
Nama file lagu "Judul - Artis" otomatis dipecah jadi judul & artis (ubah `title_format` kalau kebalikannya).

## Sel
1. Install + library CUDA 12 + salin mesin render
2. CONFIG (nama channel, tagline, warna, overlay, running text, CTA, dll)
3. Persiapan + 3 frame contoh + preview 15 detik (`output/preview.mp4`)
4. Render penuh → `output/final_cukmai.mp4` + `youtube_chapters.txt`

## Layout
- Kiri: cover + vinyl berputar, NOW PLAYING (judul, artis), timeline lagu (menit jalan / durasi), 5 hati (terisi sesuai progres, berdenyut ikut beat) + partikel hati
- Kanan: tracklist 2 kolom, lagu aktif di-highlight + equalizer kecil
- Bawah: spektrum ikut beat (FFT audio asli) + running text dengan glow
- Kanan atas: logo (flip/spin)
- Awal: sambutan nama channel; CTA greenscreen di awal/akhir
- Background: gambar di-blur & digelapkan, Ken Burns pelan, TANPA efek bass

## Background video (loop)
- Taruh video di `images/` dengan nomor lagu, contoh `03 hujan.mp4` (bisa campur dengan gambar).
- Klip pendek AI (≤30 dtk): diputar maju lalu mundur, jadi 15 dtk jadi loop mulus 30 dtk, diulang sampai lagu habis.
- Footage panjang (mis. 5 menit): diputar apa adanya lalu diulang dari awal; dibaca bertahap (stream), tidak dimuat sekaligus ke memori.
- `bg_video_loop`: "auto" / "pingpong" / "loop". `bg_video_blur` (default 0 = tajam), `bg_video_dim` (default 0.85). Tanpa zoom/goyang bass.
- Footage 1080p panjang sedikit memperlambat render karena di-decode CPU; klip pendek tidak berpengaruh.

## Resolusi hasil
- `output_resolution`: "1080p" (default) atau "1440p" (2K). Layout digambar 1080p lalu di-upscale halus di GPU; bitrate otomatis naik ke 12M.
- 4K tidak disediakan: di T4 waktunya kira-kira 2-3x lebih lama dan file jauh lebih besar, padahal teks/layout tetap dari 1080p.

## Posisi layout
- `layout_side`: "kiri" (default: vinyl + Now Playing di kiri, tracklist kanan, logo kanan atas) atau "kanan" (semua dibalik, teks rata kanan, logo kiri atas). Pilih sesuai posisi karakter di video supaya subjek tidak tertutup.

## Standar YouTube (audio & bitrate)
- Audio: tiap lagu disamakan ke -14 LUFS (naik maks +12 dB), puncak dijaga limiter -1 dBTP; AAC 384 kbps 48 kHz.
- Video: 1080p 8 Mbps (maks 12), 1440p 16 Mbps (maks 20), sesuai rekomendasi upload YouTube untuk 30 fps.
- `normalize_lufs: None` kalau mau audio apa adanya (misal sudah di-master sendiri).

## Template (8 layout) & preset
Kunci config `template`: vinyl_classic | cinema_minimal | center_vinyl | glass_card | lofi_cafe | cassette_retro | lyric_focus | split_magazine. `radio_badge` = teks badge lofi_cafe. Proyek tanpa kunci `template` = vinyl_classic (sama seperti sebelumnya).
