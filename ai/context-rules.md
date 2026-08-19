# Konteks

Empat jenis, dikirim terpisah di `Agent.request()` supaya tidak saling
tertukar.

## 1. Keadaan aplikasi

`Agent.snapshot()` — untuk tiap note: judul, isinya, entri `[0]`/`[1]`
berikut nominal dan tanggal, jumlah entri, total, link keluarnya, dan tanda
`open now` untuk yang sedang dibuka. Ditambah daftar judul, isi `.trash`,
dan note yang sedang terbuka.

Batasnya: 60 note × 14 baris × 120 karakter. Kalau lebih, snapshot
**menyebutkan jumlah sebenarnya** dan menegaskan tool bulk bekerja atas
semuanya — supaya rencana tidak pernah dibangun di atas keyakinan bahwa yang
terlihat itulah seluruh isinya.

Note yang dipotong ditampilkan **awal dan akhirnya**, dengan penanda di
tengah. Kalau hanya awalnya, entri terbaru — yang paling sering jadi rujukan
"yang tadi" — justru tak terlihat.

## 2. Percakapan

20 giliran terakhir disimpan (`MainWindow._history`), 8 terakhir dikirim.
Dicatat di satu tempat: `_chat_append()`. Apa pun yang muncul di chat itulah
percakapannya, dari jalur mana pun — baris tunggu (`thinking`) sengaja tidak
ikut.

Ini yang membuat "hapus penjelasan tadi" punya rujukan.

## 3. Yang barusan dikerjakan

`MainWindow.recent_actions()` — enam aksi terakhir, dibaca dari ekor
`actions.log` (16 KB terakhir, jadi filenya boleh tumbuh selamanya):

```
delete_note Project Lama -> ok hapus @Project Lama
tick Tugas -> tidak ketemu tidak ada baris ini di @Tugas (gagal)
link Angga
```

Yang **dikatakan** bukan yang **dikerjakan**. Percakapan menyimpan kalimatnya;
ini menyimpan tool mana yang benar-benar jalan, ke note mana, dan berhasil
atau tidak — termasuk yang dikerjakan aturan tanpa model. Itu yang membuat
"balikin yang tadi gue hapus" punya rujukan yang pasti, bukan tebakan dari
kalimat.

## 4. Memory

Lihat [memory-rules.md](memory-rules.md). Dikirim sebagai blok tersendiri,
bukan dicampur ke percakapan, karena umurnya berbeda.

## Note yang sedang terbuka

Dipakai sebagai tujuan bawaan kalau kalimat tidak menyebut note
(`fallback_note` di `commands.parse`, `Open note:` di request). "tambahin ini
ke note itu" berujung ke sana.
