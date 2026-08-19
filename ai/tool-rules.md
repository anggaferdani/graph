# Tool

Semua tool ada di `app/agent.py` sebagai `_do_<nama>`, terdaftar di
`READ_TOOLS` / `WRITE_TOOLS` / `APP_TOOLS`, dan namanya masuk enum di
`PLAN_SCHEMA`. Menambah kemampuan berarti menambah tool — bukan memberi
model kebebasan menulis.

## Yang ada sekarang (29)

**Membaca** — boleh dipakai oleh rencana ber-intent `query`:

| Tool | Kerjanya |
| --- | --- |
| `open_note` | tampilkan note di editor |
| `read_note` | bacakan isinya |
| `sum_amounts` | jumlahkan nominal; `text` jadi filter (entity/tanggal) |
| `list_open` | entri `[0]` yang belum selesai |
| `search_notes` | cari judul/isi di **seluruh** note |
| `related_notes` | note yang terhubung, dua arah |
| `close_note` | tutup editor, kembali ke intro |
| `recall` | baca memory |

**Menulis**:

| Tool | Kerjanya | Pagarnya |
| --- | --- | --- |
| `create_note` | buat note | judul dicuci `plain_text()`; dibaca ulang |
| `append_content` | tulis isi | baris kosong setelah judul kalau note masih kosong |
| `append_entry` | entri `[0] ... nominal tanggal` | total dihitung ulang |
| `append_checkbox` | kotak kosong | tanpa timestamp |
| `append_list_item` | item bernomor | nomor melanjutkan yang sudah ada di note |
| `rename_note` | ganti judul | `@mention` di note lain ikut ditulis ulang, kalau tidak relasinya putus diam-diam; nama yang sudah dipakai ditolak; judul lama harus disebut, ambigu → tanya |
| `tick` | centang/buka centang | hanya kotaknya yang berubah, kata-katanya tidak |
| `delete_lines` | hapus baris yang memuat `match` | `match` ≥ 4 karakter; nihil = gagal |
| `delete_note` | hapus satu node | judul harus disebut; ambigu → tanya; **semua file** yang memakai judul itu ikut, kalau tidak notenya balik lagi waktu folder dibaca ulang |
| `delete_notes` | hapus beberapa | butuh kata "semua"/"kecuali" |
| `delete_notes_except` | hapus semua **kecuali** daftar | target ditentukan aplikasi, lalu folder dibaca ulang |
| `restore_note` | ambil kembali dari `.trash` | hanya yang benar-benar ada di sana |
| `link_notes` | tulis `@mention` | dibaca ulang; gagal kalau edge tidak muncul |
| `unlink_notes` | lepas mention | nihil = gagal |

**Aplikasi**: `set_voice`, `set_reader`, `set_whisper`, `remember_name`,
`remember`, `forget`.

## Kontrak tiap tool

Satu langkah rencana selalu berbentuk sama (`PLAN_SCHEMA.steps.items`):

```
tool  note  text  amount  mentions  match  value
```

Field yang tak terpakai dikirim kosong. Setiap `_do_*` menerima langkah itu
dan satu `Outcome`, lalu **wajib**:

1. mengisi `outcome.lines` dengan apa yang benar-benar terjadi,
2. menyalakan `outcome.failed` kalau gagal — bukan diam,
3. menyalakan `outcome.changed` kalau note berubah, supaya UI ikut,
4. verifikasi kalau perubahannya destruktif atau harus persisten.

`Agent.run()` menulis satu baris JSON ke `actions.log` untuk tiap tool:
tool, sasaran, hasil, sukses.

## Yang belum ada, dan alasannya

- `focus_node` / `select_node` — `open_node` sudah melakukannya: note yang
  dibuka otomatis jadi node yang menyala di graph. Tool kedua dengan kerja
  yang sama hanya menambah pilihan yang bisa salah.
- `search_memory` — memory berukuran belasan baris; `recall` tanpa kunci
  mengembalikan semuanya sekaligus.
- `update_list` / `delete_list` — mengubah dan menghapus item dikerjakan
  `delete_lines` + `append_list_item`. Yang benar-benar hilang darinya:
  **penomoran ulang** setelah item tengah dihapus (1, 3, 4). Belum dikerjakan
  karena menomori ulang otomatis akan mengubah baris yang tidak diminta
  siapa pun; kalau nanti dibuat, harus jadi tool tersendiri yang diminta
  eksplisit.
