# Rute

Siapa yang mengerjakan satu kalimat. Urutannya murah dulu, mahal belakangan —
tapi yang murah hanya boleh jalan kalau **tidak ada yang ditebak**.

```
kalimat
  ↓
perintah aplikasi (voice/setting/name/recall)   → aturan, selalu
  ↓
is_instant()                                     → aturan, tanpa model
  ↓
_planners()  → Claude (atau qwen kalau dipilih)  → Agent.validate() → tool
  ↓ rencana gagal
aturan sebagai cadangan
```

## Kenapa perintah aplikasi selalu duluan

"pake claude" tidak boleh harus dipahami dulu oleh reader yang sedang aktif.
Kalau reader-nya lemah, penggunanya terkunci di sana.

## `is_instant()` — syaratnya semua, bukan salah satu

Di [commands.py](../app/commands.py). Sebuah kalimat dikerjakan aturan sendirian
hanya kalau:

| Syarat | Kenapa |
| --- | --- |
| `kind` ∈ open, create, checkbox, link | ada verba yang dikenali aturan di kalimatnya, dan tidak ada yang bisa hilang kalau salah |
| judulnya ditulis `@Judul` di kalimat | pencocokan kuping ("buka pengeluaran" → @Running) bukan urusan aturan |
| tidak ada kata sambung | "terus"/"dan" berarti ada permintaan kedua |
| tidak ada kata karang (`COMPOSE_WORDS`) | isinya harus ditulis model |
| `_covered()`: tiap kata terpakai | lihat di bawah |
| notenya benar-benar ada (`_targets_exist`) | kecuali `create`, yang justru butuh judulnya kosong |

`_covered()` ada karena kejadian nyata: **"open @Pengeluaran tadi beli jelly
latte 16.000"** diparse aturan sebagai *open*, dan belanjanya hilang tanpa
suara. Sekarang kata yang tidak terpakai — bukan judul, bukan isi entri, bukan
kata pengantar — membatalkan jalur instan, dan kalimatnya diberikan ke planner
yang bisa membuka **dan** menulis dalam satu rencana.

## Kenapa `write` tidak ada di daftar

`write` adalah kind cadangan aturan: kalimat yang **tidak** dikenali jadi entri
yang teksnya kalimat itu sendiri. Artinya semua katanya otomatis "terpakai",
dan `_covered()` selalu meloloskannya. Waktu `write` sempat masuk daftar,
`listtooltest` langsung merah: "ganti nama @Project jadi Project Website"
tercatat sebagai `[0] ganti nama jadi Website`, bukan diganti namanya. Sebuah
kind hanya boleh instan kalau yang menaruhnya di sana adalah verba yang memang
dikenali aturan.

## Kenapa hapus tidak pernah instan

Aturan tidak punya pemeriksaan ambigu. Agent punya: "@Project" waktu ada
@Project Lama dan @Project Baru menjadi pertanyaan, bukan tebakan. Menghemat
satu detik tidak sebanding dengan menghapus note yang salah.

## Kenapa qwen bukan perencana default

Sudah diukur: sebagai perencana, qwen 3B lebih buruk daripada aturan. Ia tetap
pembaca offline dan cadangan. `_planners()` memilih Claude kecuali penggunanya
sendiri yang bilang "pake qwen".

## Jejaknya

Setiap aksi di `actions.log` membawa `route` (rules / claude / nama model
lokal) dan `ms` (lama rencana ditunggu). Itu satu-satunya cara menjawab "ini
sebenarnya mahal di mana".
