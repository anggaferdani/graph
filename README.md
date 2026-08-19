# graph

Note AI assistant, dibuat oleh **[@anggaferdani](https://github.com/anggaferdani)**.

Aplikasi catatan desktop: satu file Markdown = satu note = satu node di graph
3D, dan satu-satunya cara membuat relasi adalah `@mention`. Di dalamnya ada
asisten bernama **mira** yang bisa diperintah lewat chat atau suara. Datanya
cuma folder `.md` di komputer sendiri; tanpa API key aplikasinya tetap jalan
penuh secara offline.

## Apa aja yang bisa

**Catatan**

- Note baru, ganti judul, hapus, dan balikin lagi (hapus = pindah ke
  `notes/.trash/`, bukan hilang).
- `@mention` bikin garis di graph; ganti nama note ikut menulis ulang semua
  mention di note lain supaya garisnya tidak putus.
- Checkbox (`[0]` / `[1]`) dan numbered list, dengan autocomplete `@` waktu
  mengetik.
- Entri belanja otomatis diberi tanggal dan jam, dan note yang berisi nominal
  punya baris `total` yang dihitung ulang tiap ada entri baru.

**Graph 3D**

- Layout force-directed, rotate / zoom / pan pakai mouse, klik node untuk buka
  notenya.
- Diuji dengan 500 note dan 1203 edge: scan ~160 ms, build graph ~3 ms.

**Asisten (mira)**

- Perintah lewat chat atau suara: bikin note, tulis pengeluaran, centang
  checkbox, koreksi baris yang salah, hapus isi tanpa menghapus notenya, sapu
  banyak note sekaligus ("hapus semua note kecuali @Angga"), link / unlink.
- Pertanyaan dijawab dari isi note yang sebenarnya — total pengeluaran per kata
  atau per periode, apa yang belum dicentang, note ini nyambung ke apa saja —
  dan pertanyaan tidak pernah menulis apa pun.
- Pengingat berjadwal, ingatan yang bertahan setelah aplikasi ditutup, dan
  pemutar musik dari folder `Music/`.
- Suara dua arah: transkrip mikrofon jalan lokal (`faster-whisper`), jawabannya
  bisa dibacakan balik.

## Cara kerjanya

```
kalimat → aturan (offline) → model → rencana → validasi → tool → note → balasan
```

- **Aturan dulu, model belakangan.** Kalimat yang tidak ada tebakannya
  ("open @X", "buat baru @X", belanja dengan nominal) dikerjakan aturan tanpa
  memanggil model sama sekali — instan dan offline. Model dipanggil cuma untuk
  kalimat yang benar-benar butuh dibaca.
- **Model tidak pernah menyentuh file.** Yang dihasilkannya cuma rencana: tool
  mana yang harus jalan. Python yang menjalankan, dan memeriksa dulu — nama
  note harus benar-benar ada, pertanyaan tidak boleh memakai tool tulis, hapus
  note harus menyebut judulnya, dan kegagalan dilaporkan apa adanya.
- **Angka dihitung Python**, bukan dikarang model.
- **Python memegang data, JavaScript cuma merender.** Scan folder, baca judul
  `@`, resolve mention, dan susun `nodes` + `edges` semuanya di Python;
  frontend cuma menerima JSON lalu menggambarnya dengan Three.js.
- **Teks yang masuk note dicuci dulu** ke karakter yang editor izinkan (huruf,
  angka, `.`, `@`, spasi) — itu sebabnya tanggalnya ditulis `14.08.2026 19.51`.

Alasan di balik keputusan-keputusan itu ada di [DESIGN.md](DESIGN.md), dan
lapisan asistennya dijelaskan di [ai/](ai/).

## Format note

Baris pertama file adalah judul, ditulis dengan `@`:

```markdown
@Angga

Software developer, kerja di @Project Website.
Ikut @Meeting tiap minggu.

[0] beli jelly latte
[1] booking ruangan
```

Baris `@Angga` itulah identitas notenya, dan itu yang jadi label node di graph.
Kalau baris itu dihapus, notenya hilang dari graph dan isinya jadi teks biasa.

## Install

```bash
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # macOS / Linux
pip install -r requirements.txt
```

Opsional: `faster-whisper` + `numpy` untuk mikrofon, `anthropic` untuk Claude,
Ollama untuk model lokal, `yt-dlp` + Node untuk download lagu.

## Menjalankan

```bash
python main.py
```

Note-nya dibaca dari folder `notes/` di samping `main.py`; kalau belum ada,
tinggal klik **add new** di aplikasinya.

## Struktur

```
main.py
app/
  main_window.py    jendela: note, graph, chat, layar mira
  note_manager.py   scan notes/, baca judul @, resolve mention, trash
  graph_manager.py  nodes + edges
  agent.py          tool + rencana model + penjaganya
  commands.py       kalimat -> perintah (aturan, offline)
  understanding.py  penjaga jawaban model
  cloud.py          Claude
  brain.py          model lokal (Ollama)
  voice.py          mikrofon -> Whisper lokal
  speech.py         mira bicara
  music.py          pemutar musik
frontend/           Three.js: layout 3D, render, mouse
```

---

© 2026 Angga Ferdani ([@anggaferdani](https://github.com/anggaferdani)) — MIT.
Lihat [LICENSE](LICENSE); baris atribusi ini bagian dari lisensinya dan ikut ke
mana pun kodenya dibawa.
