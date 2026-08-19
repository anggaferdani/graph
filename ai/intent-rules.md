# Intent

Model mengembalikan salah satu dari tujuh intent
(`agent.py` → `PLAN_SCHEMA.intent`):

```
query   create   update   delete   open   app   chat
```

Aturan (`commands.py`) punya kind-nya sendiri untuk jalur offline:
`write`, `open`, `create`, `checkbox`, `ask`, `compose`, `delete`, `link`,
`voice`, `name`, `recall`, `setting`.

Keduanya bertemu di titik yang sama: `MainWindow._carry_out()` atau
`Agent.run()`.

## Pertanyaan tidak pernah menulis

Ditegakkan di **kode**, bukan diminta lewat prompt:

```python
# agent.validate()
if intent in ("query", "chat") and tool in WRITE_TOOLS:
    continue
```

Aturan punya gerbang sendiri (`_is_question`): kata tanya **di mana pun**
dalam kalimat membuatnya dibaca sebagai pertanyaan — kecuali kalimatnya
dibuka kata kerja perintah, supaya "buat checkbox berapa galon" tetap
perintah.

Contoh yang pernah salah dan sekarang tertutup:

| Kalimat | Dulu | Sekarang |
| --- | --- | --- |
| "total pengeluaran berapa" | `[0] berapa` ditulis | `query` → 63181 |
| "nama gue siapa" | tersimpan nama "siapa" | `recall` → dibaca |
| "apa itu laravel" | — | `chat`, tanpa menyentuh note |

## Membaca vs menulis memory

Bentuk kalimatnya nyaris sama; pembedanya apakah masih ada sisa kata setelah
kata tanya **dan partikel** ("sih", "dong", "kok") dibuang —
`commands.CommandParser._name_request()`.

## Perintah aplikasi didahulukan

`voice` / `setting` / `name` / `recall` dijalankan aturan **sebelum** agent.
Kalau tidak, "pake claude" harus dipahami dulu oleh reader yang sedang aktif,
dan reader yang lemah bisa mengunci penggunanya di sana.
