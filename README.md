# AM4 Strategy Bot

**[English](#english) · [Bahasa Indonesia](#bahasa-indonesia)**

---

## English

A Discord + Telegram bot for **Airline Manager 4**. It finds the most profitable routes for every aircraft, sets up seats and ticket prices, recommends aircraft and hubs to buy, audits your routes, and works out catering for your hub.

### Commands

| Command | What it does |
|---|---|
| `/route <aircraft> <hub>` | Every profitable route for that aircraft from the hub, with Y/J/F seat configuration, optimal ticket prices, flights per day and profit per day. Results come in pages with ⏮ ◀ ▶ ⏭ buttons and a 📎 CSV button |
| `/route <aircraft> <hub> fleet=N` | Spreads N planes over the hub's routes based on remaining demand. A route with enough demand gets several planes, each with its own configuration |
| `/buy <hub> [budget]` | Best aircraft to buy, by profit per day or fastest payback (`sort=roi`) |
| `/hub [country]` | Airport recommendations for a new hub |
| `/check <from> <to> <aircraft>` | Compares your configuration and prices with the optimum and shows the potential gain |
| `/catering <passengers/day> [hub]` | Most efficient catering type, duration and amount |
| `/aircraft <name>` | Aircraft specs and all engine options |
| `/language` | Switch between Bahasa Indonesia and English |
| `/ping`, `/help` | Bot status and help |
| `/setchannel [channel]`, `/unsetchannel [channel]` | Discord only, server admins: limit the bot to certain channels |

- On **Discord**, every reply is private (*Only you can see this*) and aircraft and airport names autocomplete. Once a server uses `/setchannel`, the bot only answers in those channels.
- On **Telegram**, add optional settings at the end of a command: `mode=easy|realism rep=90 fuel=500 co2=120 departures=4 ci=200 owned=0`.

Examples (Telegram):

```
/route a388 WIII departures=2
/route b744 WIII fleet=20
/buy CGK 50m sort=roi
/check WIII ZJHK b721 y=96 j=4 f=9 hy=1342 hj=2903 hf=4714
/catering 5000 WIII rate=80
```

### Language

- **Discord:** each user picks their own language with `/language`. If not set, the bot follows the user's Discord app language. Command names are shown in English for non-Indonesian clients (`/route`, `/buy`, `/check`, …).
- **Telegram:** per chat with `/language id` or `/language en` (admins only in groups). If not set, it follows the user's Telegram app language. Both Indonesian and English command names work.

### How it works

- **Route demand** comes from two sources:
  1. The **official AM4 API**, if `AM4_API_KEY` is set. Request a key by email at am4@xombat.dk (see https://airline4.net/api/docs/). The quota is 500 requests per 24 hours.
  2. The game's **Route research page** (read-only), using the AM4 account in `.env`. Used automatically when there is no API key, the API fails, or the quota runs out. An interrupted scan continues from where it stopped.

  The bot never buys, sells or departs anything. A hub used for the first time takes ~2–3 minutes to scan; after that the data is cached in `demand.db` and replies are instant.
- **Aircraft and airport data** come from the community dataset [abc8747/am4](https://github.com/abc8747/am4) (MIT license). IDs match the game.
- **Formulas** come from community research:
  - Optimal ticket price = autoprice × 1.10 (Y) / 1.08 (J) / 1.06 (F). VIP: 1.22 / 1.195 / 1.175.
  - Seats are filled from the most valuable class first, up to demand ÷ flights per day. Seat units: Y = 1, J = 2, F = 3.
  - Costs include fuel, CO2, A-checks, repairs and the effect of cost index (CI) on speed.
  - Easy mode speed = 1.5 × Realism, checked against flight times in the game.
- **Catering:** all three types earn a $2 margin per meal, and the price does not depend on duration. Recommendation: Type #1, 1 Week, 90% of the expected weekly passengers.

### Notes

- Profits are **estimates**. Real numbers vary with reputation, events, fuel prices and other players on the same route.
- **Cargo aircraft are not supported yet.**
- Cached demand is not refreshed automatically. Delete `demand.db` to rescan.

### Installation

1. Install Python 3.11+.
2. Create a venv and install dependencies:
   ```powershell
   py -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   .\.venv\Scripts\python.exe -m playwright install chromium
   ```
3. Copy `.env.example` to `.env` and fill in:
   - `DISCORD_TOKEN`: a Discord application token from https://discord.com/developers/applications. Invite the bot with the `bot` and `applications.commands` scopes.
   - `TELEGRAM_BOT_TOKEN`: a bot token from @BotFather.
   - `AM4_API_KEY` (optional) and/or `AM4_EMAIL` + `AM4_PASSWORD`: the demand data source.
   - One token is enough if you only use one platform.
4. Run the bot:
   ```powershell
   .\.venv\Scripts\python.exe bot.py
   ```

### Data license

`data/airports.csv` and `data/aircrafts.csv` © abc8747, MIT license. See `data/SOURCE.md`.

---

## Bahasa Indonesia

Bot Discord + Telegram untuk **Airline Manager 4**. Bot ini mencari rute paling untung untuk setiap pesawat, mengatur kursi dan harga tiket, merekomendasikan pesawat dan hub yang layak dibeli, mengaudit rute Anda, dan menghitung catering untuk hub.

### Command

| Command | Fungsi |
|---|---|
| `/rute <pesawat> <hub>` | Semua rute yang untung untuk pesawat itu dari hub, lengkap dengan kursi Y/J/F, harga tiket optimal, jumlah terbang dan untung per hari. Hasil dibagi per halaman dengan tombol ⏮ ◀ ▶ ⏭ dan tombol 📎 CSV |
| `/rute <pesawat> <hub> armada=N` | Membagi N pesawat ke rute-rute hub sesuai sisa demand. Rute yang demandnya cukup mendapat beberapa pesawat, masing-masing dengan konfigurasinya sendiri |
| `/beli <hub> [budget]` | Pesawat terbaik untuk dibeli, berdasarkan untung per hari atau balik modal tercepat (`urut=roi`) |
| `/hub [negara]` | Rekomendasi bandara untuk hub baru |
| `/cek <asal> <tujuan> <pesawat>` | Membandingkan konfigurasi dan harga Anda dengan setelan optimal, beserta potensi tambahan untung |
| `/catering <penumpang/hari> [hub]` | Tipe, durasi, dan jumlah catering yang paling efisien |
| `/pesawat <nama>` | Spesifikasi pesawat dan semua pilihan mesinnya |
| `/bahasa` | Ganti bahasa: Bahasa Indonesia atau English |
| `/ping`, `/bantuan` | Status bot dan bantuan |
| `/setchannel [channel]`, `/unsetchannel [channel]` | Khusus Discord, admin server: membatasi bot hanya di channel tertentu |

- Di **Discord**, semua balasan bersifat pribadi (*Only you can see this*), dan nama pesawat serta bandara bisa dilengkapi otomatis. Setelah server memakai `/setchannel`, bot hanya menjawab di channel tersebut.
- Di **Telegram**, pengaturan opsional ditambahkan di akhir command: `mode=easy|realism rep=90 fuel=500 co2=120 berangkat=4 ci=200 pesawat_dimiliki=0`.

Contoh (Telegram):

```
/rute a388 WIII berangkat=2
/rute b744 WIII armada=20
/beli CGK 50jt urut=roi
/cek WIII ZJHK b721 y=96 j=4 f=9 hy=1342 hj=2903 hf=4714
/catering 5000 WIII beli=80
```

### Bahasa

- **Discord:** setiap pengguna memilih bahasanya sendiri lewat `/bahasa`. Kalau belum diatur, bot mengikuti bahasa aplikasi Discord pengguna. Pengguna non-Indonesia melihat nama command dalam bahasa Inggris (`/route`, `/buy`, `/check`, …).
- **Telegram:** per chat lewat `/bahasa id` atau `/bahasa en` (di grup hanya admin). Kalau belum diatur, mengikuti bahasa aplikasi Telegram pengguna. Nama command bahasa Indonesia maupun Inggris sama-sama bisa dipakai.

### Cara kerja

- **Demand rute** diambil dari dua sumber:
  1. **API resmi AM4**, jika `AM4_API_KEY` diisi. Kuncinya diminta lewat email ke am4@xombat.dk (lihat https://airline4.net/api/docs/). Kuotanya 500 request per 24 jam.
  2. **Halaman *Route research* di game** (read-only), memakai akun AM4 di `.env`. Dipakai otomatis jika API tidak ada, error, atau kuotanya habis. Pindaian yang terputus dilanjutkan dari titik terakhir.

  Bot tidak pernah membeli, menjual, atau memberangkatkan apa pun. Hub yang baru pertama kali dipakai butuh ±2–3 menit untuk dipindai. Setelah itu data disimpan di `demand.db`, jadi balasan berikutnya langsung keluar.
- **Data pesawat dan bandara** berasal dari dataset komunitas [abc8747/am4](https://github.com/abc8747/am4) (lisensi MIT). ID-nya sama dengan ID di game.
- **Rumus** berasal dari riset komunitas:
  - Harga tiket optimal = autoprice × 1,10 (Y) / 1,08 (J) / 1,06 (F). Untuk VIP: 1,22 / 1,195 / 1,175.
  - Kursi diisi dari kelas yang paling bernilai, sebanyak demand ÷ jumlah terbang. Unit kursi: Y = 1, J = 2, F = 3.
  - Biaya yang dihitung: fuel, CO2, A-check, perbaikan, dan pengaruh cost index (CI) terhadap kecepatan.
  - Kecepatan mode Easy = 1,5 × Realism, sudah dicocokkan dengan waktu terbang di game.
- **Catering:** ketiga tipe sama-sama memberi margin $2 per makanan, dan harganya tidak bergantung durasi. Rekomendasi: Type #1, 1 Week, 90% dari perkiraan penumpang seminggu.

### Catatan

- Untung yang ditampilkan adalah **perkiraan**. Angka sebenarnya bisa berbeda karena reputasi, event, harga fuel, dan pemain lain di rute yang sama.
- Pesawat **kargo belum didukung**.
- Demand di cache tidak diperbarui otomatis. Hapus `demand.db` untuk memindai ulang.

### Instalasi

1. Install Python 3.11+.
2. Buat venv dan pasang dependensi:
   ```powershell
   py -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   .\.venv\Scripts\python.exe -m playwright install chromium
   ```
3. Salin `.env.example` menjadi `.env`, lalu isi:
   - `DISCORD_TOKEN`: token aplikasi Discord dari https://discord.com/developers/applications. Undang bot dengan scope `bot` dan `applications.commands`.
   - `TELEGRAM_BOT_TOKEN`: token bot dari @BotFather.
   - `AM4_API_KEY` (opsional) dan/atau `AM4_EMAIL` + `AM4_PASSWORD`: sumber data demand.
   - Cukup isi satu token kalau hanya memakai satu platform.
4. Jalankan bot:
   ```powershell
   .\.venv\Scripts\python.exe bot.py
   ```

### Lisensi data

`data/airports.csv` dan `data/aircrafts.csv` © abc8747, lisensi MIT. Lihat `data/SOURCE.md`.
