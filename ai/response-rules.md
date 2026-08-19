# Balasan

Balasan **selalu** berasal dari hasil tool, bukan dari niat rencana.

## Verifikasi dulu, baru menjawab

| Aksi | Yang dibaca ulang sebelum menjawab |
| --- | --- |
| hapus satu / banyak | folder di-scan ulang; yang tersisa disebut namanya |
| buat note | judulnya dicari lagi di index |
| simpan memory | `mira.json` dibaca ulang |
| buat link | note-nya dibaca ulang, mention harus muncul |
| centang | jumlah baris yang berubah dihitung |
| hapus baris | nihil = "tidak ketemu", bukan "ok" |

Kalau sapuan tidak tuntas, yang tersisa disebut satu per satu dan
`Outcome.failed` menyala — bukan "selesai".

`reply` dari model hanya dipakai kalau ada tool yang benar-benar berjalan.
Rencana yang niatnya mengubah sesuatu tapi semua langkahnya ditolak menjawab
`gak ada yang gue kerjain: <alasan>` — lihat
[permission-rules.md](permission-rules.md).

## Bentuknya mengikuti aksinya

| Aksi | Contoh |
| --- | --- |
| query | `total @Pengeluaran 63181 dari 6 entri` |
| create | `ok @laravel` |
| update isi | `ok @php` — isinya tidak diulang di chat, sudah terbaca di notenya |
| delete | `ok hapus @Golang` |
| sapuan | `ok hapus 14 note. sisa @Angga` |
| memory | `nama lu Angga` |
| ambigu | `ada beberapa yang cocok. @Project @Project Lama. yang mana` |
| gagal | `tidak ketemu penjelasan di @laravel` |

Angka di dalamnya dihitung Python dari isi note, tidak pernah diambil dari
kalimat model.

## Baris tunggu

Begitu kalimat dikirim, satu baris dipesan di chat pada posisi jawabannya:
`thinking` → `thinking 6s` sesudah empat detik, lalu baris itu **berubah** jadi
jawabannya. Kalau tidak ada jawaban, barisnya dibuang.

## Jejak

`voice.log` — satu baris kalimat per kejadian, untuk dibaca manusia.
`actions.log` — satu baris JSON per tool, untuk dibaca skrip:

```json
{"at": "...", "intent": "delete", "tool": "delete_notes_except",
 "mentions": ["Angga"], "result": ["ok hapus 14 note. sisa @Angga"],
 "success": true}
```
