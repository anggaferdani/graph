# Skill

Pengetahuan domain Mira ada di `app/agent.py` → `INSTRUCTIONS`: satu blok
yang menjelaskan aplikasinya dan seluruh tool, dikirim utuh tiap permintaan.

## Kenapa belum dipecah dan di-route

Spesifikasi meminta skill terpisah per domain (notes, mentions, memory,
expenses, checkbox, graph, search, bulk) yang dimuat sesuai kebutuhan. Belum
dikerjakan, dan alasannya diukur bukan dirasa:

- **Blok itu ±1.500 token.** Memecahnya menghemat paling banyak sekitar
  seribu token per kalimat — sekitar setengah sen. Vault pemiliknya sendiri
  masih 6.657 karakter untuk 28 note.
- **Route butuh tahu intent lebih dulu**, sedangkan intent baru diketahui
  *dari* rencana. Jadi perlu klasifikasi murah dulu (qwen), lalu rencana —
  dua panggilan menggantikan satu. Latensinya naik untuk menghemat biaya yang
  belum jadi masalah.
- **Risikonya nyata**: memberi model potongan tool saja membuat rencana
  lintas-domain ("buat note lalu isi lalu hubungkan") kehilangan tool yang
  tidak ikut dimuat.

Yang membuatnya layak dikerjakan nanti: jumlah note tembus ratusan, tool
tembus ~40, atau biaya per kalimat mulai terasa. Sampai itu terjadi,
memecahnya menambah kerumitan tanpa membayar apa pun.

Sementara itu, penjelasan tiap domain hidup sebagai dokumen di
[../tool-rules.md](../tool-rules.md), [../memory-rules.md](../memory-rules.md),
[../context-rules.md](../context-rules.md), dan
[../permission-rules.md](../permission-rules.md) — dibaca manusia dan sesi
berikutnya, bukan dikirim per permintaan.
