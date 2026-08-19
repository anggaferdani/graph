# Memory

Disimpan di `mira.json` di folder project, sebelah `notes/`. Dibaca waktu
jendela dibuka (`MainWindow._load_memory()`), jadi tetap ada setelah aplikasi
ditutup — diuji dengan benar-benar menutup jendela dan membuka yang baru
(`tests/acceptancetest.py`, Test C).

```json
{ "name": "Angga", "minuman": "kopi", "reader": "claude" }
```

## Scope

Per folder project. Tidak ada `user_id`: aplikasi ini desktop satu pengguna,
dan kolom yang selamanya berisi satu nilai hanya menambah kebohongan struktur.
Buka vault lain, memorinya lain.

## Setelan bukan memory

`reader` dan `whisper` ada di file yang sama tapi tidak ikut `memory()` —
itu setelan aplikasi, bukan sesuatu yang diberitahukan orang. `forget()`
menolak menyentuhnya.

## Membaca ≠ menulis

- "namaku Angga", "inget gue kerja di jakarta" → tulis
- "siapa nama gue", "lu masih inget nama gue" → baca

Pembedanya di `commands.CommandParser._name_request()`: apakah masih ada sisa
kata setelah kata tanya dan partikel dibuang. Tanpa itu, kata "siapa"
tersimpan sebagai nama orang — dan itu pernah terjadi sungguhan di vault
pemiliknya.

## Verifikasi

`remember` menulis, lalu **membaca filenya kembali** sebelum menjawab. Kalau
isinya tidak sama, jawabannya "gagal inget", bukan "ok". Diuji dengan
mematikan penyimpanannya di tengah jalan (`tests/masterstest.py`).
