# Loop

Satu kalimat boleh memakan lebih dari satu putaran — tapi hanya kalau putaran
sebelumnya meninggalkan pekerjaan yang gagal, dan hanya sampai batas.

```
rencana
  ↓  Agent.act()          jalankan langkah, catat StepResult
  ↓  Agent.recover()      perbaiki yang pasti, tanpa model
  ↓  Agent.carry_on()     masih ada alasan lanjut?
  ↓  ya → MainWindow._plan_again()   satu panggilan model lagi, di thread lain
  ↓  tidak → Agent.settle()          jawaban + stop_reason
```

## Kenapa loop-nya di `main_window.py`, bukan di `agent.py`

Putaran kedua berarti panggilan model kedua, dan model tidak boleh dipanggil
di thread UI. Jadi satu putaran dijalankan di thread UI (tool menyentuh file
dan tampilan), lalu pekerjanya dikirim lagi dan `_on_plan` dimasuki kedua
kalinya lewat sinyal `planReady`. `_agent_state` dan `_agent_outcome` yang
membawa keadaannya menyeberang.

## AgentState

Ditulis Python, bukan model:

| Isi | Untuk apa |
| --- | --- |
| `goal`, `intent` | kalimat aslinya, tetap sama di semua putaran |
| `iterations` | putaran ke berapa |
| `steps` | `StepResult` tiap tool: tool, note, match, ok, baris jawabannya, bisa dibatalkan atau tidak, putaran ke berapa |
| `last_steps` | berapa langkah di putaran barusan |
| `recoveries` | berapa yang diperbaiki tanpa model |
| `tried` | tanda tangan langkah yang sudah dicoba, supaya tidak diulang |
| `stop_reason` | kenapa berhenti |

Loop tidak pernah memutuskan dari prosa. Ia membaca `StepResult`.

## Berhenti karena apa

| `stop_reason` | Kapan |
| --- | --- |
| `selesai` | tidak ada langkah yang gagal |
| `gagal` | ada yang gagal, tapi putaran terakhir tidak menambah kegagalan baru |
| `batas putaran` | `MAX_ITERATIONS` (4) tercapai |
| `gak ada langkah lain` | putaran berikutnya tidak membawa langkah apa pun |
| `ditolak` | semua langkahnya dibuang `validate()` |
| `gak ada yang bisa mikir lagi` | tidak ada perencana yang tersedia |

**Yang menghidupkan putaran berikutnya hanya kegagalan di putaran terakhir.**
Kegagalan lama adalah pertanyaan yang sudah diajukan; kalau jawabannya jalan,
menanyakan lagi cuma menghabiskan uang. Pertanyaan (`query`/`chat`) tidak
pernah dapat putaran kedua.

## Koreksi diri, tanpa model

`Agent.recover()` hanya menangani kegagalan yang jawabannya pasti:

1. **`delete_lines` / `replace_lines` / `tick` tidak ketemu** — dicoba lagi
   dengan kata terpanjang dari `match` yang **memang ada** di note itu.
   "hapus penjelasan singkatnya" jadi ketemu waktu notenya cuma menulis
   "penjelasan". Katanya diambil dari permintaan, tidak pernah dari isi note —
   memilih kata dari note berarti memilih korban.
2. **`delete_note` ke note yang sudah tidak ada** — dicek: ada di `.trash`
   berarti "udah kehapus sebelumnya", tidak ada berarti memang tidak pernah
   ada. Keduanya kebenaran, bukan kegagalan.

Kalau perbaikan berhasil, keluhan yang pertama **dicabut** dari jawaban
(`_forget`) supaya chat tidak berbunyi "tidak ketemu" lalu "ok" untuk hal yang
sama.

## Batasnya

`MAX_ITERATIONS = 4`. Putaran yang berguna selesai di dua; ini pagar
kalau-kalau, bukan anggaran. Diuji `looptest`: delapan rencana palsu yang
selalu gagal berhenti di empat.

## Undo

`undo_last` membaca `actions.log`, bukan percakapan. Yang bisa dibatalkan
cuma dua yang punya lawan persis: note yang dihapus dikembalikan, note yang
baru dibuat dipindah ke trash. Sisanya dikatakan tidak bisa.

Aksi yang dikerjakan aturan dicatat dengan **nama tool yang setara**
(`RULES_TOOLS`), supaya "batalin" tidak perlu tahu lewat pintu mana
pekerjaannya masuk.
