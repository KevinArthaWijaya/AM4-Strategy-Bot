# AM4 Strategy Bot

Bot Discord + Telegram untuk **Airline Manager 4**. Bot ini mencari rute paling untung untuk setiap pesawat, mengatur kursi dan harga tiket, merekomendasikan pesawat dan hub yang layak dibeli, mengaudit rute Anda, dan menghitung jumlah catering di hub.

## Fitur

| Command | Fungsi |
|---|---|
| `/rute <pesawat> <hub>` | Rute terbaik untuk pesawat itu, lengkap dengan konfigurasi kursi Y/J/F, harga tiket optimal, jumlah terbang per hari, dan untung per hari |
| `/beli <hub> [budget]` | Pesawat terbaik untuk dibeli, diurutkan berdasarkan untung per hari atau waktu balik modal (`urut=roi`) |
| `/hub [negara]` | Rekomendasi bandara untuk hub baru |
| `/cek <asal> <tujuan> <pesawat>` | Membandingkan konfigurasi dan harga Anda dengan setelan optimal, beserta potensi tambahan untung |
| `/catering <penumpang/hari> [hub]` | Tipe, durasi, dan jumlah catering yang paling efisien |
| `/pesawat <nama>` | Spesifikasi pesawat dan semua pilihan mesinnya |
| `/ping`, `/bantuan` | Status bot dan bantuan |
| `/setchannel [channel]`, `/unsetchannel [channel]` | Khusus Discord, hanya untuk admin server: membatasi bot hanya di channel tertentu |

Di Telegram, pengaturan opsional ditambahkan di akhir command: `mode=easy|realism rep=90 fuel=500 co2=120 berangkat=4 ci=200 pesawat_dimiliki=0`.

Contoh:

```
/rute a388 WIII berangkat=2
/beli CGK 50jt urut=roi
/cek WIII ZJHK b721 y=96 j=4 f=9 hy=1342 hj=2903 hf=4714
/catering 5000 WIII beli=80
```

Di Discord, semua parameter muncul sebagai isian slash command, dan nama pesawat serta bandara bisa dilengkapi otomatis.

## Cara kerja

- **Demand rute** diambil dari dua sumber:
  1. **API resmi AM4**, jika `AM4_API_KEY` diisi. Kuncinya diminta lewat email ke am4@xombat.dk (lihat https://airline4.net/api/docs/). Kuotanya 500 request per 24 jam.
  2. **Halaman *Route research* di game** (read-only), memakai akun AM4 di `.env`. Sumber ini dipakai otomatis jika API tidak ada, error, atau kuotanya habis. Pindaian yang terputus di tengah jalan dilanjutkan dari titik terakhir.

  Bot tidak pernah membeli, menjual, atau memberangkatkan apa pun. `/ping` menunjukkan sumber yang sedang aktif dan sisa kuota API. Hub yang baru pertama kali dipakai butuh ±2–3 menit untuk dipindai. Setelah itu data disimpan di `demand.db`, jadi command berikutnya langsung keluar.
- **Data pesawat dan bandara** berasal dari dataset komunitas [abc8747/am4](https://github.com/abc8747/am4) (lisensi MIT). ID-nya sama dengan ID di game.
- **Rumus yang dipakai** berasal dari riset komunitas:
  - Harga tiket optimal = autoprice × 1,10 (Y) / 1,08 (J) / 1,06 (F). Untuk VIP: 1,22 / 1,195 / 1,175.
  - Kursi diisi dari kelas yang paling bernilai, sebanyak demand ÷ jumlah terbang. Unit kursinya: Y = 1, J = 2, F = 3.
  - Biaya yang dihitung: fuel, CO2, A-check, perbaikan, dan pengaruh cost index (CI) terhadap kecepatan.
  - Kecepatan di mode Easy = 1,5 × Realism. Ini sudah dicocokkan dengan waktu terbang di game.
- **Catering**: ketiga tipe sama-sama memberi margin $2 per makanan, dan harganya tidak bergantung pada durasi. Rekomendasinya: Type #1, durasi 1 Week, jumlah 90% dari perkiraan penumpang seminggu.

## Catatan

- Untung yang ditampilkan adalah **perkiraan**. Angka sebenarnya bisa berbeda karena reputasi, event, harga fuel, dan pemain lain di rute yang sama.
- Pesawat **kargo belum didukung**.
- Demand di cache tidak diperbarui otomatis. Hapus `demand.db` untuk memindai ulang.

## Instalasi

1. Install Python 3.11+.
2. Buat venv dan pasang dependensi:
   ```powershell
   py -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   .\.venv\Scripts\python.exe -m playwright install chromium
   ```
3. Salin `.env.example` menjadi `.env`, lalu isi:
   - `DISCORD_TOKEN`: token aplikasi Discord baru dari https://discord.com/developers/applications. Undang bot dengan scope `bot` dan `applications.commands`.
   - `TELEGRAM_BOT_TOKEN`: token bot baru dari @BotFather.
   - `AM4_API_KEY` (opsional) dan/atau `AM4_EMAIL` + `AM4_PASSWORD`: sumber data demand.
   - Cukup isi salah satu token kalau hanya memakai satu platform.
4. Jalankan bot:
   ```powershell
   .\.venv\Scripts\python.exe bot.py
   ```

## Lisensi data

`data/airports.csv` dan `data/aircrafts.csv` © abc8747, lisensi MIT. Lihat `data/SOURCE.md`.
