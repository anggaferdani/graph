# Musik

Perpustakaannya adalah folder `Music/` di samping `notes/` — **file adalah
index-nya**, keputusan yang sama dengan note. Pemutarnya `QMediaPlayer`
bawaan PySide6: tanpa dependency, tanpa layanan, tanpa akun.

```
"putar lagu kangen" → aturan (kind music) → Music.play() → layar 4
```

## Perintahnya, semuanya tanpa model

| Kalimat | Aksi |
| --- | --- |
| putar lagu X / play X | cari di folder, putar yang cocok + antrikan sisanya |
| pause / jeda | jeda |
| resume / lanjutin lagunya | lanjut |
| next / skip · sebelumnya | pindah lagu |
| stop musiknya | berhenti, layar kembali `•••` |
| ada lagu apa aja | hitung dan sebut isi folder |
| download lagunya | unduh link **dari clipboard** |

Pencarian mencocokkan **semua kata** ke nama file; yang tidak ketemu dijawab
`gak ada lagu X` — lagu yang salah lebih buruk daripada tidak ada lagu.
Tool agent `music(value, text)` memakai pintu yang sama (`run_music`).

## Layar 4 saat musik jalan

```
dewa 19 kangen
━━━━━●───────
1.24 / 4.12
```

Diperbarui tiap detik selama ada yang dimuat; `stop` mengembalikan `•••`.
Reminder yang jatuh tempo tetap menimpa sebentar — alarm menang dari lagu.

## @Music di graph

`_mirror_music()` menulis note `@Music` berisi daftar bernomor isi folder,
dan menulisnya **ulang** tiap kali ada lagu baru. Folder tetap kebenarannya —
mengetik di note itu sia-sia, isinya digambar ulang dari folder. Note-nya baru
muncul kalau sudah ada lagunya.

Path sungguhannya bisa ditanyakan: tool `where` menjawab dari `project_dir`
(app, notes, music, trash, memory) — dibangun Python, bukan diingat model,
karena path yang lewat `plain_text()` kehilangan garis miringnya.

## Kontrol di layar 4

Seek bar (`QSlider#seek`, bisa digeser — `Music.seek()`), lalu **prev · play/
pause · next · repeat**. Semuanya tersembunyi kalau tidak ada lagu yang dimuat.
Tombol tidak menulis ke chat: hasilnya sudah di depan mata. `repeat` mengulang
lagu yang sama waktu habis; tanpa itu lanjut ke antrean berikutnya.

## Ganti nama lagu

`rename lagu X jadi Y` — **file-nya** yang diganti nama, karena file adalah
lagunya. `rename_note` bukan untuk musik dan tidak boleh dipakai untuk itu.

Windows menolak mengganti nama file yang masih dipegang player, jadi lagunya
dilepas dulu, di-rename, lalu diambil lagi **dari posisi yang sama** — kalau
gagal, ia dikembalikan seperti semula. Note `@Music` ikut digambar ulang.

## Download

- **Link dibaca dari clipboard.** Chat hanya menerima huruf/angka/`.`/`@`,
  jadi URL memang tidak bisa diketik — salin dulu, lalu "download lagunya".
- **Link file langsung** (`.mp3` dst.) diunduh apa adanya lewat urllib.
- **Halaman (YouTube dkk.) lewat yt-dlp.** Awalnya ditolak; pemiliknya
  memintanya dengan nama, dua kali, sesudah mendengar bahwa ini bersandar ke
  ketentuan YouTube (16.08.2026) — keputusan pemilik, tercatat di sini.
  Dependency-nya `yt-dlp` + Node sebagai JS runtime (`--js-runtimes node` —
  tanpa itu YouTube menjawab 403; diukur). Audio diambil sebagaimana
  disajikan (`bestaudio`, m4a/webm), tanpa konversi — ffmpeg CLI tidak ada,
  dan Qt memutar kontainer itu langsung.
- **Platform DRM tetap ditolak**: Spotify, Apple Music, Deezer, Tidal.
  Audionya dienkripsi sungguhan — itu gembok, bukan pagar, dan jawabannya
  jujur: `open.spotify.com audionya dienkripsi`.
- Unduhan jalan di thread sendiri (`musicDownloaded` signal); "selesai" hanya
  diucapkan setelah filenya terverifikasi di disk. Nama yang sudah ada tidak
  ditimpa; file kosong dibuang.
- **403 bukan berarti linknya salah.** YouTube menolak sebagian lagu untuk
  client bawaan tapi melayaninya untuk client lain. Diukur 16.08.2026 pada
  satu lagu YouTube Music: bawaan, `android`, `ios`, `mweb`, dan `tv`
  semuanya gagal — `web_embedded` berhasil sekali coba. Karena itu
  `PLAYER_CLIENTS` dicoba **berurutan** sebelum menyerah, dan pesannya
  menyebut sebab yang benar: `youtube nolak sekarang. coba lagi bentar`,
  `videonya private`, `videonya gak tersedia`.
- Bertingkat begini menambah waktu **hanya waktu gagal** (link mati ~17 detik,
  link normal tetap ~4 detik) — dan gagal sungguhan tetap dilaporkan gagal.

## Yang belum ada, dan dikatakan begitu

Metadata tag (artis/album — butuh dependency), volume, seek lewat klik,
antrean susun-ulang, dan streaming. Judul = nama file. Kalau ditanya, jawab
apa adanya.
