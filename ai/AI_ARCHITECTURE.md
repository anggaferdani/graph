# Arsitektur Mira

Dokumen ini **menjelaskan kode yang ada**, bukan rencana. Setiap bagian
menyebut file dan fungsi yang benar-benar menjalankannya, supaya kalau
dokumen dan kode berbeda, kodenya yang menang dan dokumen ini yang salah.

## Jalannya satu kalimat

```
kalimat
  ↓  MainWindow.run_command()            main_window.py
perintah aplikasi?  → aturan, langsung   commands.CommandParser.parse()
  ↓  tidak
kalimat yang pasti? → aturan, tanpa model sama sekali   commands.is_instant()
  ↓  tidak
Agent.request()      keadaan + memory + percakapan
  ↓
Cloud.plan() / Brain.plan()              rencana dari model (JSON schema)
  ↓
Agent.validate()     pagar: query tak menulis, note harus ada, hapus butuh
  ↓                  penyebutan, sapuan butuh kata "semua", ambigu → tanya
Agent.act()          tool sungguhan, satu per satu, dicatat StepResult
  ↓
verifikasi           baca ulang dari disk
  ↓
Agent.recover()      perbaiki yang jawabannya pasti, tanpa model
  ↓
Agent.carry_on()     masih gagal di putaran ini? → satu putaran lagi (maks 4)
  ↓
Agent.settle()       jawaban + stop_reason
  ↓
MainWindow._on_plan()  buka note, sinkron graph, tulis balasan, log
```

Aturan (`commands.py`) tetap jadi jalur instan waktu tidak ada model, dan
cadangan waktu rencana gagal dibuat.

## Lapisannya

| Lapisan | Di mana | Isinya |
| --- | --- | --- |
| Pengetahuan | `ai/*.md` | dokumen ini dan aturan-aturannya |
| Rencana | `app/agent.py` `PLAN_SCHEMA`, `INSTRUCTIONS` | bentuk jawaban model |
| Rute | `app/commands.py` `is_instant()` | siapa yang mengerjakan: aturan atau model |
| Loop | `app/agent.py` `act/recover/carry_on/settle` | satu putaran, dan alasan berhenti |
| Izin | `app/agent.py` `validate()` | apa yang boleh jalan |
| Aksi | `app/agent.py` `_do_*` | 31 tool yang menyentuh data |
| Kemampuan | `app/agent.py` `CAPABILITIES` | daftar tool, dibaca dari `INSTRUCTIONS` |
| Data | `app/note_manager.py` | file `.md`, `.trash`, index, mention |
| Memory | `mira.json` | apa yang diingat lintas sesi |
| Jejak | `voice.log`, `actions.log` | kalimat, dan JSON per tool |
| Tampilan | `app/main_window.py`, `frontend/app.js` | editor, chat, graph 3D |

## Yang membedakan dari "LLM + prompt"

- Model **tidak pernah** menyentuh file. Ia hanya mengembalikan rencana;
  Python yang menjalankan.
- Angka tidak pernah dari model. `sum_amounts` menghitung dari isi note.
- Klaim tidak pernah dari niat. Setelah menghapus, folder dibaca ulang;
  setelah menyimpan memory, filenya dibaca ulang; setelah membuat link,
  notenya dibaca ulang.
- Claude dan qwen memakai **satu** `Agent`, `PLAN_SCHEMA`, dan tool yang sama
  (`_planners()` hanya memilih siapa yang merencanakan).

## Yang tidak ada, dan kenapa

- **Tidak ada database.** Penyimpanannya file `.md` — itu keputusan pokok di
  [DESIGN.md](../DESIGN.md), bukan kekurangan. Jadi tidak ada transaction
  atau rollback; gantinya `notes/.trash/` membuat penghapusan bisa dibatalkan.
- **Tidak ada `user_id`.** Aplikasi desktop satu pengguna; memory ter-scope
  per folder project.
- **Tidak ada entity id selain judul.** `id` node **adalah** judulnya
  (`graph_manager.py`), jadi resolusi mention berujung ke judul yang nyata,
  bukan ke UUID yang tidak dipakai siapa pun.
- **Skill tidak di-route saat runtime.** Lihat [skills/README.md](skills/README.md).
- **Tidak ada developer agent** yang menulis kode, memasang dependency, atau
  membuat tool sendiri saat aplikasi berjalan. Lihat
  [capability-rules.md](capability-rules.md) — bagian "Yang ditolak".

Rutenya dijelaskan di [routing-rules.md](routing-rules.md), daftar
kemampuannya di [capability-rules.md](capability-rules.md).
