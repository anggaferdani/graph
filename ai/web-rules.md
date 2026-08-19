# Internet

Mira bisa mencari di web — **lewat Claude**, bukan lewat browser di komputer
ini.

```
pertanyaan → _ask_a_question() → Cloud.answer(web=True)
                                      ↓
                         Claude mencari di server Anthropic
                                      ↓
                         jawaban + sumbernya → chat (dan suara)
```

## Kenapa lewat Claude, bukan Google

Tidak ada key kedua, tidak ada paket baru, tidak ada scraping yang rusak
begitu halaman mereka berubah, dan sumbernya ikut sebagai sitasi. Google
punya API resmi, tapi butuh key + Search Engine ID sendiri; menembak
google.com langsung melanggar aturan mereka dan diblokir CAPTCHA. Alat
pencarian Claude memakai key yang **sudah ada** di aplikasi ini.

Tool-nya `web_search_20250305` dengan `max_uses` 3. `pause_turn` ditangani:
pesan asisten dikirim balik apa adanya satu kali supaya pencarian panjang bisa
selesai.

## Di mana ia boleh dipakai

**Hanya di jalur bertanya** (`kind "ask"`). Alasannya tiga:

1. Jalur itu sudah berjalan di thread lain, jadi UI tidak beku menunggu.
2. Jawabannya **hanya ke chat**, tidak pernah ke note — jadi hasil pencarian
   tidak bisa mengotori isi note tanpa diminta.
3. Rencana yang mengubah note tidak butuh internet; memberinya akses cuma
   menambah cara untuk salah.

Model lokal (qwen) tidak bisa mencari; ia menjawab dari yang ia tahu, seperti
biasa.

## Sumbernya disebut

Yang ditampilkan **host**-nya saja: `sumber bmkg.go.id`. Semua teks di aplikasi
ini lewat `plain_text()` yang hanya menerima huruf, angka, `.`, `@`, dan spasi
— link utuh akan hancur jadi puing. Host tetap utuh, dan itu yang berguna
dibaca maupun didengar.

## Saklarnya

Setelan `web` di `mira.json`, bawaannya **on**:

- "matiin internet" / "internet off" → offline penuh lagi
- "nyalain internet" → boleh mencari

Dikerjakan aturan, tanpa model. Perlu disadari sebelum menyalakannya:
**pertanyaanmu keluar dari komputer ini**, dan tiap pencarian ditagih
(sekitar $10 per 1000 pencarian) di atas biaya token. Claude sendiri yang
memutuskan perlu mencari atau tidak — "apa itu laravel" dijawab dari
pengetahuannya, "cuaca jakarta sekarang" dicari.

`voice.log` mencatat `web: N search(es)` tiap kali benar-benar mencari, jadi
biayanya bisa dilihat, bukan ditebak.

## Yang tetap tidak ada

Lokasi (lat/long) — pemiliknya memilih tidak. Browser sungguhan, unduhan file,
dan membuka URL sembarangan juga tidak: yang ada cuma pencarian yang hasilnya
kembali sebagai teks bersitasi.
