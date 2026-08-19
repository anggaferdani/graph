# Design

Kenapa aplikasi ini berbentuk seperti sekarang. README menjelaskan *cara
pakai*; file ini menjelaskan *alasan*, terutama untuk keputusan yang kelihatan
aneh kalau tidak tahu latarnya.

## Satu kalimat

Satu file Markdown adalah satu note, satu note adalah satu node, dan satu-satunya
cara membuat relasi adalah `@mention`. Semua yang lain menyesuaikan aturan itu.

## File adalah kebenarannya

Tidak ada database, tidak ada index, tidak ada metadata tersembunyi. Yang ada di
folder `notes/` itulah isinya, dan semuanya masih bisa dibaca serta diedit pakai
editor teks lain. Konsekuensinya dipilih sadar:

- **Judul ada di dalam file**, bukan di nama file — baris pertama `@Judul`.
  Menghapus baris itu menghapus node dari graph, dan sisanya tetap teks biasa.
  Nama file jadi urusan filesystem saja, bukan urusan pengguna.
- **Setiap simpan membangun ulang seluruh index.** Judul bisa muncul dan hilang
  kapan saja, jadi menambal index secara parsial akan salah lebih sering daripada
  benar. Diukur dengan 500 note: scan ~160 ms, build graph ~3 ms — murah.
- **Checkbox disimpan `[0]`/`[1]`**, bukan `- [ ]`/`- [x]`. Dua karakter itu sama
  lebarnya, jadi teks tidak bergeser waktu dicentang, dan keduanya lolos aturan
  karakter yang boleh diketik.

## Python memegang data, JavaScript hanya menggambar

Batasnya keras: Python melakukan scan filesystem, membaca judul, meresolusi
`@mention`, dan mengirim `{"nodes": [...], "edges": [...]}` lewat QWebChannel.
JavaScript tidak pernah menyentuh file dan tidak pernah memutuskan apa itu
relasi — ia hanya melakukan layout force-directed, render, dan mouse.

Untuk render: satu `THREE.Points` untuk semua node dan satu `THREE.LineSegments`
untuk semua edge, jadi jumlah draw call tetap dua berapa pun jumlah note. Label
digambar di satu canvas 2D di atasnya, bukan satu objek 3D per label.

Graph **tidak** menata ulang dirinya waktu ada node dihapus, dan kamera tidak
membingkai ulang. Posisi yang sudah dihafal mata lebih berharga daripada layout
yang optimal.

## Dari pencocokan kata ke agent

Awalnya perintah dibaca aturan dulu, model belakangan. Itu bagus untuk kalimat
yang bentuknya sudah diketahui, tapi runtuh pada kalimat yang bentuknya tidak
diketahui — dan runtuhnya diam-diam. "total pengeluaran berapa" dibaca sebagai
perintah menulis, lalu lahir `[0] berapa`. Penyebabnya bukan kata "berapa" yang
kelewat; penyebabnya aturan **tidak tahu apa itu @Pengeluaran**. Ia melihat
deretan kata, bukan note berisi angka.

Karena itu urutannya dibalik — tapi hanya ketika ada perencana yang mampu:

1. **Agent** (`agent.py`) dengan **Claude** — melihat seluruh keadaan
   aplikasi, membuat rencana, menjalankannya lewat tool.
2. **Aturan** (`commands.py`) — jalur instan waktu tidak ada key, dan cadangan
   waktu rencana gagal dibuat.

Satu perkecualian di atas semuanya: perintah tentang **aplikasinya sendiri**
(matikan mikrofon, ganti model, ingat nama) dijalankan aturan lebih dulu,
sebelum agent. Alasannya bukan kecepatan — kalau "pake claude" harus dipahami
dulu oleh reader yang sedang aktif, maka reader yang lemah bisa mengunci
penggunanya di sana. Jalan keluar tidak boleh melewati pintu yang rusak.

Model lokal 3B **tidak** dijadikan perencana kecuali diminta ("pake qwen").
Itu bukan asumsi: waktu agent-first dinyalakan untuk qwen, lima suite tes yang
sebelumnya hijau langsung merah — plannya lebih buruk daripada hasil parsing
aturan. Jadi qwen tetap pada perannya yang lama: membaca kalimat yang aturan
tidak paham.

Supaya kesalahan kelas itu juga tertutup waktu offline, aturan sekarang punya
gerbang tanya: kata tanya **di mana pun** dalam kalimat (bukan cuma di depan)
membuat kalimat itu dibaca sebagai pertanyaan — kecuali kalimatnya dibuka kata
kerja perintah, supaya "buat checkbox berapa galon" tetap sebuah perintah.

Yang dikirim keluar: kalimatnya, daftar judul note, dan potongan isi note
(dibatasi 60 note × 14 baris) — karena tanpa isi, model kembali menebak. Note
yang tidak muat tidak dikirim.

### Rencana, bukan jawaban

Model tidak menjawab "sudah saya hapus". Model menjawab rencana:

```json
{"intent": "query", "mutation": false,
 "steps": [{"tool": "sum_amounts", "note": "Pengeluaran"}]}
```

Python yang menjalankannya. Bedanya besar: model tidak bisa mengaku berhasil
untuk sesuatu yang tidak terjadi, dan tidak bisa mengarang angka — `63181` itu
hasil penjumlahan baris `[0]` di notenya sendiri, bukan tebakan yang kebetulan
terdengar benar.

### Empat pagar yang tidak boleh dilepas

- **Pertanyaan tidak menulis.** Plan ber-intent `query` kehilangan seluruh tool
  tulisnya di `validate()` — bukan diminta lewat prompt, tapi dipaksa di kode.
  Ini yang membuat "berapa", "apa", "cek" aman selamanya.
- **Note harus ada.** Judul yang tidak dimiliki siapa pun bukan target;
  satu-satunya pengecualian `create_note`, dan langkah sesudahnya boleh memakai
  judul yang baru saja dibuat rencana itu.
- **Hapus note menuntut penyebutan.** Menghapus note satu-satunya aksi yang
  tidak bisa dibatalkan dari dalam aplikasi, jadi judulnya harus benar-benar
  disebut di kalimat. "bersihin dong" tidak menghapus apa pun.
- **Gagal dilaporkan gagal.** `delete_lines` yang tidak menemukan apa-apa
  menjawab "tidak ketemu", bukan "ok".

Lingkup penghapusan sengaja dipisah jadi tool berbeda — `delete_note`,
`delete_lines`, `unlink_notes` — supaya "hapus @laravel" dan "hapus penjelasan
di @laravel" tidak pernah bisa tertukar karena salah menafsirkan satu kalimat.

### Menyapu banyak note sekaligus

"hapus semua note kecuali @Angga" tidak boleh dikerjakan dengan menyuruh model
mengulang `delete_note` satu per satu. Alasannya bukan kerapian: model hanya
melihat potongan keadaan (60 note × 14 baris), jadi daftar korbannya akan
sediam-diamnya terpotong — dan yang tersisa terlihat seperti pilihan, padahal
kelalaian.

Karena itu `delete_notes_except` menerima daftar yang **dipertahankan**, lalu
aplikasi sendiri yang menentukan targetnya dari seluruh note yang ada,
menghapusnya, dan **membaca ulang foldernya** untuk menghitung apa yang benar
benar hilang. Angka di balasan ("ok hapus 14 note. sisa @Angga") berasal dari
disk sesudahnya, bukan dari niat model. Kalau ada yang gagal terhapus, yang
tersisa disebut satu per satu, dan balasannya bukan "ok".

Sapuan juga menuntut bukti di kalimatnya — kata seperti "semua", "kecuali",
"selain". "beresin dong" tidak menghapus apa pun; diuji dengan Claude
sungguhan, dan dia balik bertanya note mana yang dimaksud.

### Satu node bisa punya lebih dari satu file

Judul ada di dalam file, dan tidak ada yang melarang dua file dibuka dengan
`@Judul` yang sama. Index memilih yang pertama, jadi di graph tetap satu node
— sampai node itu dihapus, dan file kembarannya langsung mengklaim judul yang
sama begitu folder dibaca ulang.

Ini terjadi sungguhan: satu sapuan melaporkan "hapus 19 note tapi 1 gagal:
@laravel", karena `laravel 2.md` dan `laravel dan penjelasannya.md` sama-sama
membuka dengan `@laravel`. Pelaporannya benar — penghapusannya yang tidak
tuntas.

Jadi menghapus **node** berarti menghapus **setiap file yang mendeklarasikan
judulnya** (`names_for_title()`), bukan yang kebetulan dimenangkan index. Dan
judul kembar sekarang disebut di snapshot (`2 files: ...`), supaya kelihatan
sebelum jadi masalah.

Pelajaran keduanya soal balasan: waktu ditanya "kenapa gagal", model menjawab
"mungkin filenya terkunci" — tebakan, karena aplikasi tidak memberi tahu
alasannya. Sekarang kegagalan menyebutkan file mana yang masih memegang judul
itu. Kalau lapisan ini tidak menyediakan fakta, model akan mengarang; itu
bukan salah modelnya.

### Menghapus tidak memusnahkan

Begitu satu kalimat bisa menyapu seluruh vault, tidak adanya jalan pulang jadi
cacat yang paling mahal — dan cacat itu lahir dari fitur sapuan itu sendiri.
Karena itu `delete()` tidak pernah `unlink()`: filenya dipindah ke
`notes/.trash/`. Karena scan hanya melihat `*.md` langsung di `notes/`, note
itu hilang dari graph seketika tanpa benar-benar hilang, dan `restore()`
mengembalikannya utuh. Isi tempat sampah ikut dikirim ke model, jadi "balikin
@Golang" bisa dia kerjakan sendiri.

Nama yang bentrok tidak saling menimpa: menghapus @Coffee dua kali menyimpan
dua salinan, bukan satu yang menggilas yang lain.

### Memory

Yang mira ingat disimpan di `mira.json` di folder project, jadi tetap ada
sesudah aplikasi ditutup, dan ikut dikirim ke model sebagai bagian dari
keadaan aplikasi — tanpa itu, "siapa nama gue" cuma bisa dijawab dengan
tebakan.

Membaca dan menulis dipisah tegas, karena bentuk kalimatnya nyaris sama:
"namaku Angga" menulis, "nama gue siapa" membaca. Yang membedakan hanya apakah
masih ada sisa kata setelah kata tanya dan partikel dibuang — tanpa itu, kata
"siapa" tersimpan sebagai nama orang. Pertanyaan tentang memory dijawab aturan
langsung, instan dan tanpa model.

### Kenapa Claude, padahal salah dengarnya di Whisper

Contoh nyata dari `voice.log`: "buka pengeluaran" ditranskrip jadi
`Open Pungging`, lalu dibuka `@Running`.

Diukur dengan pencocokan bunyi yang dipakai aplikasi ini:

| kata terdengar | mirip ke @Running | mirip ke @Pengeluaran |
| --- | --- | --- |
| "pungging" | **0,77** | 0,44 |
| "hedar" (maksudnya @Badar) | — | @Badar hanya 0,60 |

Jawaban yang salah **skornya lebih tinggi** daripada yang benar, dan jawaban
yang benar skornya lebih rendah daripada tebakan yang salah tadi. Tidak ada
angka ambang yang bisa memisahkan keduanya — jadi menaikkan atau menurunkan
threshold cuma memindahkan kesalahan, bukan menghapusnya.

Karena itu keputusannya: **aturan dibuat pengecut**. `OPEN_SIMILARITY` naik dari
0,55 ke 0,78 dan pemenangnya wajib unggul `OPEN_MARGIN` dari juara dua. Kalau
dua note kedengarannya mirip, aturan tidak menebak; kalimatnya diserahkan ke
model, yang melihat *daftar judul yang benar-benar ada* dan bisa menyimpulkan
"Pungging" itu "Pengeluaran". Membuka note yang salah lebih buruk daripada
mengaku tidak paham.

Harganya: tanpa key dan tanpa Ollama, "buka hedar" sekarang tidak jalan dan
dijawab `heard "buka hedar"` supaya bisa diulang.

### Jawaban model tidak dipercaya bulat-bulat

`understanding.py` menyaring jawaban kedua model dengan aturan yang sama:

- Judul yang tidak ada di folder `notes/` **ditolak** — model tidak boleh
  mengarang note.
- Note yang mau dibuka atau di-link harus benar-benar disebut. "Disebut" berarti
  salah satu dari: namanya ada di kalimat mentahnya, namanya ada di bacaan ulang
  model, atau ada rangkaian kata yang **bunyinya** cukup mirip (≥ 0,55). Dua
  syarat pertama menampung nama yang dibetulkan, syarat ketiga menampung nama
  yang salah dengar.
- Kalimat tanpa nominal, tanpa nama note, dan tanpa kata perintah tidak ditulis
  ke mana pun.

Model lokal hanya dapat dua syarat terakhir: ia tidak dikirimi kolom "bacaan
ulang", karena model 3B lebih sering mengarang daripada membetulkan.

### Kenapa dijalankan di thread lain

Permintaan ke Claude makan beberapa detik dan model lokal punya timeout 30 detik.
Jendela yang berhenti menggambar selama itu — sementara mikrofon masih menyala —
terlihat seperti aplikasi mati. Jadi jawabannya kembali lewat signal
`modelAnswered`, dan selama menunggu statusnya `thinking`.

## Suara

Mikrofon menyala terus dan setiap kalimat ditranskrip lokal; hanya yang diawali
"mira" yang dijalankan. Karena mikrofonnya selalu terbuka, kalimat suara yang
tidak menyebut nominal maupun nama note **ditolak** — obrolan yang salah dengar
lebih baik hilang daripada nyasar masuk ke note yang sedang terbuka.

Model Whisper-nya dipilih per keadaan, dari ukuran di mesin ini dengan klip
yang sama (`small` 3,1 dtk, `large-v3-turbo` 8,7 dtk, `large-v3` 12,0 dtk):
dengan Claude tersambung dipakai `small`, karena salah dengar nama bisa
dibetulkan Claude dan yang terasa justru jedanya; tanpa Claude dipakai turbo,
karena tidak ada yang membetulkan dan nama orang justru yang paling penting.

Pertanyaan ("cari tau apa itu ...") tidak pernah menjadi catatan: jawabannya
hanya hidup di chat. Model boleh menjawab bebas justru karena jalur itu tidak
menyentuh file — pagar `shape()` tetap hanya untuk aksi yang menulis.

Mira bisa mengendalikan aplikasinya sendiri — menghapus note, me-link dua
note, mematikan mikrofon, mengganti model — tapi semua lewat **aturan** dengan
kata perintah eksplisit, bukan lewat kebebasan model. "kasi penjelasan" adalah
pembagian kerja yang disengaja: model menulis isinya, aturan yang menentukan
note mana dan menuliskannya; menghapus menuntut nama yang jelas, karena salah
hapus jauh lebih mahal daripada mengaku tidak paham.

Semua teks dari model atau transkrip dicuci `plain_text()` sebelum menyentuh
note atau chat — aturan karakter editor berlaku untuk semua penulis, bukan
hanya manusia. Dan selama mira berpikir, pintu ditutup (chat terkunci, suara
diabaikan): dua perintah yang balapan menulis ke note yang sama lebih buruk
daripada menunggu dua detik.

Windows kadang mencabut device input di tengah jalan (`AUDCLNT_E_DEVICE_INVALIDATED`
di log), dan setelah itu streamnya diam selamanya. Karena itu ada watchdog tiap
3 detik: kalau `QAudioSource` error atau tidak ada sampel sama sekali selama 6
detik, mikrofonnya dibuka ulang sendiri dan dicatat di log.

## Chat adalah pintu lain ke pipeline yang sama

Susunannya: note di kiri setinggi jendela, graph di kanan atas, mira di kanan
bawah. Yang ditulis dapat satu kolom utuh; yang dilihat dan yang diajak bicara
berbagi kolom sebelahnya.

Kolom chat bukan chatbot terpisah — ia masuk ke `run_command` yang sama
dengan perintah suara dan perintah `mira ...` yang diketik di note. Tidak ada
jalur kedua: aturan dulu, lalu model, semua jawaban model tetap lewat `shape()`,
dan panel note mengikuti hasilnya (menulis membuka note yang ditulis, "buka"
memindahkan).

Dua keputusan di dalamnya:

- **Kalimat chat diperlakukan seperti kalimat suara** (`heard=True`). Jalur
  ketik-di-note memang sengaja longgar — "mira aaa" menulis ke note yang
  terbuka, karena mengetik itu disengaja. Chat tidak: semua baris di sana untuk
  mira, termasuk basa-basi, jadi kalimat tanpa nominal/nama note diserahkan ke
  model, bukan ditulis asal. Ngobrol tidak boleh mengotori note.
- **Kotak chat memakai aturan karakter editor.** Kalimat chat bisa berakhir
  sebagai isi note, jadi karakternya harus lolos aturan yang sama dari awal.

Log chat membedakan pembicara lewat sisi, bukan label nama: kalimatmu rata
kanan, jawaban mira rata kiri. (Widgetnya QTextEdit, bukan QPlainTextEdit —
yang plain mengabaikan alignment per blok.)

Indikator di bawahnya menjawab satu pertanyaan: siapa yang membaca kalimat
berikutnya? (`claude online`, `qwen2.5:3b lokal`, `rules only offline`).
Probenya jalan di thread tiap 15 detik supaya UI tidak pernah menunggu socket,
dan **pilihan menang atas ketersediaan**: sesudah "pake qwen" barisnya wajib
bilang qwen, kalau tidak label dan perilaku aplikasi saling berbohong.

Label di sebelah tombol voice hanya untuk mikrofon (`•••` waktu kamu bicara).
Status kerja mira tidak di situ: begitu kalimat dikirim, satu baris **dipesan**
di chat pada posisi jawabannya nanti — `...` → `thinking` → `thinking 6s` —
lalu baris yang sama diisi jawabannya, bukan ditambah baris baru. Dua
alasannya: mata sudah menunggu di situ, dan detik yang berjalan adalah
satu-satunya hal jujur yang bisa dikatakan aplikasi tentang apa yang sedang
dikerjakan model. Kalau ternyata tidak ada jawaban, baris pesanan itu dibuang,
bukan ditinggal membeku.

Isi yang ditulis model ke note **tidak** diulang di chat — sudah terbaca di
note yang barusan terbuka; chat cukup bilang `ok @php`.

Satu konsekuensi dari tidak adanya tanda baca: kata sambung adalah satu
satunya batas kalimat yang tersisa. "buat note javascript **terus** masukan
penjelasannya" itu dua permintaan, dan judulnya cuma yang pertama — tapi
pemotongan hanya terjadi kalau ekornya memang permintaan lain, supaya "buat
note Tom **dan** Jerry" tetap satu nama. Imbuhan juga diperhitungkan:
"penjelasan**nya**" tetap dikenali sebagai "penjelasan", karena tanpa itu
kalimatnya lolos begitu saja jadi judul.

Membuat note lewat kalimat ("buat baru @Roblox") adalah pengecualian yang
disengaja dari aturan "note tidak dikarang sendiri": yang dilarang tetap
model — hanya *aturan* yang boleh membuat note, dan hanya dengan kata perintah
eksplisit. "buat" polos ambigu (juga berarti "untuk"), jadi tanpa kata
"baru"/"note" ia hanya dianggap create kalau namanya ditulis `@Nama`, dan
kalimat tentang note yang sudah ada ("buat @Angga besok meeting") tidak
membuat apa-apa.

## Antarmuka

Yang tidak ada, ada alasannya: tidak ada dashboard, kartu, toolbar, search bar,
maupun status bar. Navigasi utamanya adalah graph itu sendiri, dan satu-satunya
panel tambahan adalah chat mira — karena ia pintu ke pipeline perintah, bukan
fitur baru.

Yang seragam dijaga seragam: satu ukuran font (15 px), satu warna teks
(`#c4c4cc`), satu tebal border (1 px), dan satu jarak (`PAD = 26`) untuk semua
sisi — termasuk antara editor dan graph, yang tidak dipisahkan garis.

Garisnya cuma di tepi tiga section dan di kotak chat — satu tebal, satu warna,
dan dimintanya belakangan oleh pemiliknya. Selebihnya tetap dijaga aktif:
semua widget teks di-set `NoFrame`, dan waktu jendela dimaksimalkan web engine menyisakan satu
kolom piksel hitam di tepi kanannya (bukan frame Qt — permukaan kompositornya
sendiri; diukur di `x=1125` warna `#000000` sepanjang 34 dari 35 baris sampel).
Kolom itu ditutup satu sliver 2 px berwarna latar aplikasi.

Satu-satunya widget berbingkai adalah kotak chat, karena di situ bingkai
bekerja: ia menandai tempat mengetik. Ia tumbuh mengikuti jumlah baris supaya
tidak ada scroll di dalam kotak sekecil itu, berhenti di 8 baris supaya
percakapannya tidak habis termakan. Tingginya dihitung dari konstanta yang
sama yang membentuk stylesheet-nya — mengukur tinggi widget yang sedang diubah
tingginya membuatnya mengejar ekornya sendiri sampai mengecil jadi 6 px
(sempat terjadi, ketahuan lewat tes). Navbar
(voice · add new · refresh) sejajar dengan baris pertama note, bukan komponen
terpisah di atasnya.

Editor hanya menerima huruf, angka, `.`, `@`, spasi, dan enter. Sisanya ditolak
dan hasil paste dibersihkan otomatis. Itu yang membuat entri perintah bisa
memakai `14.08.2026 19.51` sebagai tanggal — `/` dan `:` tidak akan pernah ada di
dalam note, jadi barisnya tetap bisa diedit tangan tanpa merusak parser.

Markup checkbox disembunyikan dengan syntax highlighter transparan dan kotaknya
digambar di atasnya; caret tidak boleh masuk ke dalam markup dan seleksi tidak
boleh membocorkannya. Ini mahal untuk ditulis, tapi hasilnya kotak yang
kelihatan seperti kotak sungguhan sementara filenya tetap teks biasa.
