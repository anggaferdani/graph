# Suara

Masuk lewat mikrofon, keluar lewat speaker — dan di antaranya **tidak ada
internet** untuk pekerjaan biasa.

```
mic → faster-whisper → run_command() → is_instant()? → tool → verifikasi
                                                          ↓
                                              speak()  ←  say_outcome()
```

## Satu otak, bukan dua

Suara dan chat memanggil `run_command()` yang **sama**. Tidak ada sistem
perintah khusus suara. Bedanya cuma satu bendera: `_heard_it`, yang menentukan
apakah jawabannya juga diucapkan.

## Yang tidak memanggil model sama sekali

"mira tadi saya beli coffee sb 50 ribu tolong catat di pengeluaran" dikerjakan
aturan: nol panggilan Claude, nol panggilan qwen, langsung ke `@Pengeluaran`.

Syaratnya di `is_instant()`: kind `write` **plus** ada nominal **plus** ada
kata belanja. "ganti nama @Project jadi X" tidak punya keduanya, jadi tetap ke
planner. Khusus pembelian, judul note tidak wajib ditulis `@` — tidak ada yang
mengucapkan "at" waktu bicara, dan satu entri di note yang salah adalah satu
baris untuk dicabut; note yang salah terhapus tidak begitu.

## Angka yang diucapkan

`spoken_amount()` di [commands.py](../app/commands.py) membaca angka ucapan
secara deterministik:

| Diucapkan | Jadi |
| --- | --- |
| lima puluh ribu | 50000 |
| dua ratus lima puluh ribu | 250000 |
| lima belas ribu | 15000 |
| sejuta / satu juta | 1000000 |
| tiga galon | *bukan angka* |

Sebuah rangkaian tanpa kata skala (`puluh`, `ratus`, `ribu`, `juta`, `belas`)
tidak dianggap uang — supaya "beli tiga galon" tetap tiga galon.

## Yang diucapkan balik

Kalimat ucapan **bukan** baris chat. Chat menulis "ok @Pengeluaran" karena
notenya kelihatan; telinga tidak melihat apa-apa, jadi ia dapat kalimat:

```
sudah saya catat Coffee SB sebesar 50 ribu di Pengeluaran
```

Dibangun `app/speech.py` dari hasil yang **sudah diverifikasi** — entrinya
dibaca ulang dari note, bukan dari perintah yang dikirim. Kalau tulisannya
gagal, yang diucapkan "maaf, saya belum berhasil", dan kalau tidak ada yang
terjadi, tidak ada yang diucapkan.

Uang dibulatkan untuk telinga: `50000` → "50 ribu", `2000000` → "2 juta",
`16250` tetap "16250".

## Jam

"jam berapa sekarang" dan "tanggal berapa hari ini" dijawab **aturan**, dari
jam mesinnya sendiri (`clock_now()`): tanpa model, tanpa internet, dan tidak
mungkin salah. Jamnya juga ikut di `Agent.request()` sebagai baris `Now:`,
supaya model tidak lagi menjawab "aku gak punya akses ke waktu" — aplikasinya
memang selalu tahu, tiap entri yang ditulisnya berstempel waktu.

Yang memang **tidak** ada dan dikatakan apa adanya: internet, browser, dan
lokasi. `INSTRUCTIONS` menyuruhnya mengatakan itu terus terang, bukan
berpura-pura mencari.

## Providernya

`make_speaker()` memilih:

1. **`QtVoice`** — `QTextToSpeech` bawaan PySide6. Offline, tanpa dependency
   baru, tanpa key. Windows menyimpan voice-nya di **dua** tempat dan
   menampilkannya lewat dua engine: `sapi` (registry lama) dan `winrt`
   (yang modern). Voice dari language pack mendarat di yang modern, jadi
   keduanya diperiksa — `winrt` dulu — sebelum menyerah ke bahasa Inggris.
   Voice bisa dipatok lewat setelan `tts_voice` di `mira.json` atau variabel
   `MIRA_TTS_VOICE`, misalnya "Andika" atau "Gadis". Kalau tidak dipatok,
   yang dipilih adalah **suara perempuan** — Windows memulai dari "Microsoft
   David" yang laki-laki, dan itu cuma urutan daftarnya, bukan pilihan
   siapa-siapa.

   Kalau tidak ada voice Indonesia, voice Inggris tetap membaca teksnya —
   vokal Indonesia cukup dekat untuk diikuti — dan `voice.log` mencatat
   `no Indonesian voice installed` supaya jelas kenapa aksennya begitu.

## Angka diucapkan sebagai kata

Suara Inggris membaca "23.00" sebagai *twenty three zero zero*. Karena itu
semua angka di kalimat ucapan diubah jadi kata Indonesia lebih dulu
(`say_number`, `in_words`), tepat sebelum diucapkan:

| Di chat | Yang diucapkan |
| --- | --- |
| `sekarang jam 23.00` | sekarang jam dua puluh tiga tepat |
| `[0] kopi fm 16000` | sudah saya catat kopi fm sebesar enam belas ribu |
| `total 63181 dari 6 entri` | total enam puluh tiga ribu seratus delapan puluh satu dari enam entri |

Chat tetap menyimpan angkanya sebagai digit — yang berubah cuma yang masuk ke
telinga. Ini bukan pengganti voice Indonesia, tapi membuatnya kedengaran
Indonesia bahkan sebelum language pack-nya dipasang.
2. **`Silent`** — mesin tanpa engine bicara. `available()` False, aplikasinya
   jalan penuh, dan yang tercatat cuma satu baris `tts: none` di `voice.log`.

Menambah provider = satu kelas dengan `available()`, `speak()`, `stop()`, lalu
dipilih di `make_speaker()`.

`MIRA_TTS=off` memaksa `Silent`. Dipakai `tests/run.py` supaya satu putaran
tes tidak membacakan tiga puluh kalimat keras-keras.

Suaranya bisa diganti tanpa restart: **"ganti suara ke cewe"** / "ke cowo" /
nama voice ("zira"). Aturan menangkapnya (kind `setting`, `tts <kata>`),
`QtVoice.repick()` memilih berdasarkan gender atau nama, hasilnya disimpan di
`tts_voice`, dan mira memperkenalkan diri dengan suara barunya. Tool agent
`set_tts` memakai pintu yang sama — dulu "ganti suara ke cewe" dijawab
"gak ada tool buat suara", dan itu memang benar: tool-nya belum ada.

## Berapa banyak yang dibacakan

Tombol **say** di sebelah tombol voice di baris status: satu klik mematikan,
satu klik menghidupkan. Labelnya menyebut keadaan yang sedang berlaku
(`say` / `say mic` / `muted`), dan jadi `no voice` kalau mesinnya memang tidak
punya engine bicara.

Lewat kalimat, dikerjakan aturan tanpa model: **"matiin suara mira"**,
"nyalain suara mira", "tts off", "ngomong on". Perhatikan bedanya — **"matiin
suara" tanpa "mira" tetap mikrofon**, seperti sejak dulu; yang membedakan
adalah kata miliknya (`mira`, `lu`, `kamu`, `asisten`) atau kata khususnya
(`tts`, `ngomong`, `bicara`, `speaker`).

Setelan `speak` di `mira.json`, tool `set_speak`:

| Nilai | Artinya |
| --- | --- |
| `on` (bawaan) | semua jawaban dibacakan, dari chat maupun suara |
| `mic` | hanya yang ditanya lewat mikrofon |
| `off` | tidak ada |

Awalnya ini `mic` — asumsi saya, bukan permintaan pemiliknya, dan asumsi itu
salah: yang diketik di chat pun ingin didengar. Sekarang bawaannya `on`.

## Pagar
- **Provider yang error tidak menjatuhkan permintaan.** `MainWindow.speak()`
  menangkap apa pun, mencatatnya, dan jalan terus. Notenya sudah tertulis;
  suara adalah bagian yang paling tidak penting.
- **Bicara sesudah verifikasi, tidak pernah sebelum.**
- **Bicara di atas mira menghentikannya** — `_on_transcript` memanggil
  `speaker.stop()` lebih dulu.
- **Bisa dimatikan**: tool `set_speak("off")`, disimpan di `mira.json` sebagai
  setelan (bukan memory).
