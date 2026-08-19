# Izin

Semua di `Agent.validate()`, dijalankan sebelum satu pun tool berjalan.
Ditegakkan di kode, bukan diminta lewat prompt — prompt bisa diabaikan model,
kode tidak.

| Pagar | Kenapa |
| --- | --- |
| Rencana `query`/`chat` kehilangan seluruh tool tulis | Bertanya tidak boleh mengubah apa pun |
| Setiap `note` harus judul yang benar-benar ada | Model tidak boleh mengarang sasaran |
| Kecuali `create_note`, dan langkah sesudahnya boleh memakai judul yang baru dibuat rencana itu | Kalau tidak, "buat note X lalu isi" mustahil |
| `delete_note` menuntut judulnya disebut di kalimat (`grounded()`) | Menghapus note tidak bisa dibatalkan dari dalam percakapan |
| Judul yang cocok ke beberapa note → **pertanyaan**, bukan tebakan | "hapus @Project" waktu ada @Project Lama dan @Project Baru |
| Sapuan menuntut kata "semua"/"kecuali"/"selain" | "beresin dong" tidak boleh menyapu |
| Judul di daftar-pertahankan harus disebut di kalimat | Daftar itu tidak boleh diam-diam berganti isi |
| Daftar-pertahankan boleh kosong | "hapus semua note" tanpa pengecualian memang berarti tidak ada yang disisakan |
| Daftar-korban yang isinya persis seluruh note lolos tanpa `grounded()` | "hapus semua" tidak mungkin menyebut satu per satu; yang lebih pendek dari itu tetap harus disebut |
| `delete_lines` menuntut `match` ≥ 4 karakter | Satu-dua huruf akan menyapu setengah note |
| `restore_note` hanya untuk yang ada di `.trash` | |
| Semua teks lewat `plain_text()` | Aturan karakter editor berlaku untuk semua penulis, bukan hanya manusia |

## Langkah yang ditolak harus terdengar

`validate()` mencatat alasan setiap langkah yang dibuang. Kalau rencana yang
niatnya mengubah sesuatu kehilangan **semua** langkahnya, `run()` tidak boleh
memakai `reply` model — kalimat itu ditulis sebelum apa pun berjalan, jadi
selalu berbunyi seperti berhasil. Yang keluar adalah alasannya:

    gak ada yang gue kerjain: delete_notes_except: kalimatnya gak bilang semua

Ini bukan kosmetik. Pernah terjadi di vault pemiliknya: "hapus semua note"
dijawab "Semua note sudah dihapus." dua kali sementara tiga note masih ada di
graph, karena langkah sapuannya dibuang diam-diam.

## Sesudahnya: verifikasi

Izin menahan yang tidak boleh jalan; verifikasi memastikan yang jalan
benar-benar terjadi. Lihat [response-rules.md](response-rules.md).

## Yang tidak dipegang di sini

Izin tingkat pengguna (siapa boleh apa) tidak ada, karena aplikasinya satu
pengguna dan datanya adalah file di komputernya sendiri. Yang dijaga di sini
adalah kesalahan, bukan hak akses.
