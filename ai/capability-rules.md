# Kemampuan

## Daftarnya satu, bukan dua

`CAPABILITIES` di [agent.py](../app/agent.py) **dibaca dari `INSTRUCTIONS`** —
teks yang sama yang dikirim ke model. Menambah tool berarti menulis satu baris
`- nama(argumen): apa yang dilakukannya`, dan baris itu sekaligus menjadi:

- penjelasan untuk perencana,
- isi jawaban `list_capabilities`,
- dan yang dicek `routertest`.

`routertest` membandingkan `set(CAPABILITIES)` dengan `set(ALL_TOOLS)` dan
gagal begitu ada tool yang ditambahkan tanpa penjelasan. Jadi daftar kemampuan
tidak bisa basi — tidak ada tempat kedua untuk lupa memperbaruinya.

## Sebelum bilang tidak bisa

`list_capabilities(text)` menyaring daftar itu. "bisa export pdf ga" dijawab
dari registry:

```
gak ada tool buat pdf
```

bukan dari imajinasi model, dan bukan "sudah saya export" untuk file yang tidak
pernah ada.

## Yang ditolak, dan kenapa

Spesifikasinya meminta developer agent yang bisa menulis file, memasang
dependency, membuat tool baru, dan mendaftarkannya sendiri saat aplikasi
berjalan. Itu tidak dibangun, dengan alasan yang bisa diukur:

- **Aplikasinya sendiri yang jadi taruhannya.** Mira berjalan di dalam proses
  yang sama dengan note pemiliknya. Kode yang ditulis model dan langsung
  dijalankan di proses itu bisa merusak `notes/` tanpa jalan pulang — dan
  `.trash` tidak menolong kalau yang rusak adalah kode yang menulis file.
- **Tidak ada sandbox.** Tidak ada container, tidak ada review, tidak ada CI.
  Satu-satunya penjaga adalah pemiliknya sendiri membaca diff — yaitu sesi ini.
- **`pip install` dari kalimat suara.** Salah dengar satu kata sudah cukup.
- **Yang dibutuhkan sudah ada tanpa itu.** Menambah tool di sini butuh dua
  baris kode dan satu baris dokumentasi, lalu 32 suite menjaganya. Itu lebih
  cepat, dan hasilnya bisa dibaca sebelum jalan.

Yang **ada** sebagai gantinya: registry yang jujur (tool yang tidak ada
dikatakan tidak ada), dan jalur menambah tool yang pendek. Kalau suatu saat
export PDF memang dibutuhkan, itu satu tool baru yang ditulis sadar-sadar —
bukan aplikasi yang menulis dirinya sendiri di tengah percakapan.

## Yang juga tidak ada

| Diminta | Kenapa tidak |
| --- | --- |
| MCP / tool eksternal | tidak ada satu pun yang dipasang; registry palsu lebih buruk daripada kosong |
| Transaction / rollback DB | tidak ada database. Penggantinya `notes/.trash/` |
| Auth, tenant, user_id | aplikasi desktop satu orang, datanya file di komputernya |
| Export PDF/DOCX/CSV | butuh dependency baru dan keputusan pemilik, bukan tebakan |
| Semantic search | 60 note masih dicari dengan substring; embedding baru masuk akal di ratusan |
