"""Logika command (dipakai Discord & Telegram). Hasil berupa teks HTML ala Telegram."""

from __future__ import annotations

import asyncio
import csv
import html
import io
import math
from collections import Counter, OrderedDict
from dataclasses import dataclass

import engine
import gamedata
from engine import Settings
from game import GameClient

MAX_TOP = 20
MAX_FLEET = 1000


class UserError(ValueError):
    """Input pengguna tidak valid (pesan aman untuk ditampilkan)."""


@dataclass
class Reply:
    """Balasan bertingkat: header + daftar item (dibagi per halaman oleh bot) + footer.

    filename/data = CSV opsional (dikirim kalau pengguna menekan tombol CSV).
    """
    text: str
    filename: str | None = None
    data: bytes | None = None
    header: str = ""
    items: list[str] | None = None
    footer: str = ""
    per_page: int = 5


def paginate(reply: Reply, limit: int, per_page: int | None = None) -> list[str]:
    """Bagi item menjadi halaman: maksimal per_page item dan panjang <= limit karakter."""
    per_page = per_page or reply.per_page
    if not reply.items:
        return [reply.text]
    base = len(reply.header) + len(reply.footer) + 40
    pages, cur, size = [], [], base
    for it in reply.items:
        if cur and (len(cur) >= per_page or size + len(it) + 1 > limit):
            pages.append(cur)
            cur, size = [], base
        cur.append(it)
        size += len(it) + 1
    if cur:
        pages.append(cur)
    n = len(pages)
    return [f"{reply.header}\n\n" + "\n".join(p)
            + (f"\n\n{reply.footer}" if reply.footer else "")
            + (f"\n\n📄 Halaman {i}/{n}" if n > 1 else "")
            for i, p in enumerate(pages, 1)]


def _csv(header: list[str], rows: list[list]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")     # ';' supaya langsung rapi di Excel versi Indonesia
    w.writerow(header)
    w.writerows(rows)
    return ("\ufeff" + buf.getvalue()).encode("utf-8")   # BOM: Excel membaca UTF-8 dengan benar


PLAN_HEADER = ["icao", "iata", "bandara", "negara", "jarak_km", "mesin", "terbang_per_hari",
               "jam_per_terbang", "kursi_y", "kursi_j", "kursi_f", "harga_y", "harga_j", "harga_f",
               "untung_per_hari", "demand_y", "demand_j", "demand_f", "muat_pesawat"]


def _plan_row(p) -> list:
    d = p.dest
    return [d.icao if d else "", d.iata if d else "", d.name if d else "", d.country if d else "",
            round(p.distance, 1), p.ac.ename, p.flights_per_day, round(p.hours, 2),
            p.seats["y"], p.seats["j"], p.seats["f"], p.prices["y"], p.prices["j"], p.prices["f"],
            round(p.profit_day), p.demand["y"], p.demand["j"], p.demand["f"], p.planes_on_route]


def money(v: float) -> str:
    sign = "-" if v < 0 else ""
    v = abs(v)
    if v >= 1e9:
        return f"{sign}${v / 1e9:.2f}B"
    if v >= 1e6:
        return f"{sign}${v / 1e6:.2f}M"
    if v >= 1e4:
        return f"{sign}${v / 1e3:.0f}K"
    return f"{sign}${v:,.0f}"


def hm(hours: float) -> str:
    h, m = int(hours), int(round((hours - int(hours)) * 60))
    if m == 60:
        h, m = h + 1, 0
    return f"{h}j {m:02d}m"


def esc(s: str) -> str:
    return html.escape(str(s))


def settings_line(s: Settings) -> str:
    return (f"<i>Mode {s.mode.title()} · reputasi {s.reputation:.0f}% · fuel ${s.fuel_price:.0f} · "
            f"CO2 ${s.co2_price:.0f} · maks {s.max_departures}x berangkat/hari · CI {s.ci}</i>")


def resolve_airport(q: str) -> gamedata.Airport:
    a = gamedata.find_airport(q or "")
    if not a:
        raise UserError(f"Bandara '{esc(q)}' tidak ditemukan. Pakai kode ICAO/IATA, mis. WIII atau CGK.")
    return a


def resolve_model(q: str) -> list[gamedata.Aircraft]:
    models = gamedata.find_models(q or "")
    if not models:
        raise UserError(f"Pesawat '{esc(q)}' tidak ditemukan. Contoh: b744, a388, B737-800.")
    if len(models) > 1:
        names = ", ".join(sorted({m[0].shortname for m in models})[:12])
        raise UserError(f"'{esc(q)}' cocok dengan beberapa pesawat: {esc(names)}. Tulis lebih spesifik.")
    return models[0]


def plan_block(p: engine.Plan, mode: str, rank: int | None = None) -> str:
    auto = engine.auto_prices(p.distance, mode, p.ac.type == 2)
    head = f"{rank}. " if rank else ""
    dest = f"{p.dest.icao} {esc(p.dest.name)}, {esc(p.dest.country)}" if p.dest else "-"
    return (
        f"<b>{head}{dest}</b> — {p.distance:,.0f} km\n"
        f"   💰 <b>{money(p.profit_day)}/hari</b> · {p.flights_per_day}x terbang/hari · {hm(p.hours)} per terbang\n"
        f"   💺 Kursi: Y {p.seats['y']} · J {p.seats['j']} · F {p.seats['f']}\n"
        f"   🎫 Harga: Y ${p.prices['y']:,} · J ${p.prices['j']:,} · F ${p.prices['f']:,} "
        f"<i>(autoprice {auto['y']:,}/{auto['j']:,}/{auto['f']:,})</i>\n"
        f"   📊 Demand/hari: {p.demand['y']:,} / {p.demand['j']:,} / {p.demand['f']:,} · "
        f"muat ±{p.planes_on_route} pesawat"
    )


class Commands:
    def __init__(self, game: GameClient) -> None:
        self.game = game

    async def _routes(self, hub: gamedata.Airport, notify=None):
        complete, _ = self.game.cache.scan_state(hub.id)
        if not complete and notify:
            await notify(f"⏳ Hub <b>{hub.icao}</b> baru pertama kali dipakai. Mengambil demand semua "
                         "rute dari game (±2-3 menit, hanya sekali)...")
        return await self.game.scan_hub(hub.id)

    # ---------- /rute ----------
    async def rute(self, aircraft: str, hub_q: str, s: Settings, top: int = 5, notify=None,
                   fleet: int | None = None) -> Reply:
        model = resolve_model(aircraft)
        hub = resolve_airport(hub_q)
        ac0 = model[0]
        if ac0.type == 1:
            raise UserError("Pesawat kargo belum didukung. Pilih pesawat penumpang/VIP.")
        if s.mode == engine.REALISM and hub.rwy < ac0.rwy:
            raise UserError(f"Landasan {hub.icao} ({hub.rwy:,} ft) terlalu pendek untuk {esc(ac0.name)} "
                            f"(butuh {ac0.rwy:,} ft) di mode Realism.")
        if fleet is not None and not 1 <= fleet <= MAX_FLEET:
            raise UserError(f"Jumlah armada harus 1–{MAX_FLEET}.")
        routes = await self._routes(hub, notify)
        if fleet:
            return await self._rute_fleet(model, hub, routes, s, fleet, top)
        plans = await asyncio.to_thread(engine.best_routes, model, hub, routes, s, None)
        if not plans:
            return Reply(f"Tidak ada rute menguntungkan untuk {esc(ac0.name)} dari {hub.icao} "
                         "dengan pengaturan ini.")
        header = "\n".join([
            f"✈️ <b>Rute terbaik {esc(ac0.name)} dari {hub.icao} ({esc(hub.name)})</b> — "
            f"{len(plans):,} rute untung",
            f"Mesin terbaik: <b>{esc(plans[0].ac.ename)}</b> · jangkauan {ac0.range:,} km · "
            f"kapasitas {ac0.capacity} · harga {money(ac0.cost)}",
            settings_line(s),
        ])
        items = [plan_block(p, s.mode, i + 1) for i, p in enumerate(plans)]
        footer = (f"💡 Punya banyak {esc(ac0.shortname)} di hub ini? Tambahkan <b>armada=jumlah</b> "
                  "untuk membagi pesawat ke rute sesuai sisa demand.")
        data = _csv(["no"] + PLAN_HEADER, [[i] + _plan_row(p) for i, p in enumerate(plans, 1)])
        reply = Reply("", f"rute_{ac0.shortname}_{hub.icao}.csv", data, header, items, footer,
                      max(1, min(top, MAX_TOP)))
        reply.text = paginate(reply, 3900)[0]
        return reply

    async def _rute_fleet(self, model, hub, routes, s: Settings, fleet: int, per_page: int = 5) -> Reply:
        ac0 = model[0]
        planes = await asyncio.to_thread(engine.allocate_fleet, model, hub, routes, s, fleet)
        if not planes:
            return Reply(f"Tidak ada rute menguntungkan untuk {esc(ac0.name)} dari {hub.icao}.")
        groups: OrderedDict[int, list] = OrderedDict()
        for p in planes:
            groups.setdefault(p.dest.id, []).append(p)
        # Urutkan rute berdasar total untung
        order = sorted(groups.values(), key=lambda ps: -sum(p.profit_day for p in ps))
        total = sum(p.profit_day for p in planes)
        header = "\n".join([
            f"🛫 <b>Rencana {len(planes)} {esc(ac0.name)} dari {hub.icao} ({esc(hub.name)})</b>",
            f"Total perkiraan untung: <b>{money(total)}/hari</b> · {len(groups)} rute"
            + (f" · ⚠️ hanya {len(planes)} dari {fleet} pesawat yang masih untung"
               if len(planes) < fleet else ""),
            settings_line(s)])
        items = []
        for i, ps in enumerate(order, 1):
            d = ps[0].dest
            block = [f"<b>{i}. {d.icao} {esc(d.name)}, {esc(d.country)}</b> — {ps[0].distance:,.0f} km · "
                     f"<b>{len(ps)} pesawat</b> · {money(sum(p.profit_day for p in ps))}/hari"]
            cfg = Counter((p.flights_per_day, p.seats["y"], p.seats["j"], p.seats["f"],
                           p.prices["y"], p.prices["j"], p.prices["f"], round(p.profit_day)) for p in ps)
            for (fl, y, j, f, hy, hj, hf, pr), cnt in cfg.items():
                block.append(f"   • {cnt}× {fl}x/hari · Y{y} J{j} F{f} · ${hy:,}/${hj:,}/${hf:,} · "
                             f"{money(pr)}/hari per pesawat")
            items.append("\n".join(block))
        footer = ("<i>Pesawat berikutnya di rute yang sama memakai sisa demand, jadi kursinya bisa "
                  "berbeda.</i>")
        data = _csv(["pesawat_ke"] + PLAN_HEADER,
                    [[i] + _plan_row(p) for i, p in enumerate(planes, 1)])
        reply = Reply("", f"armada_{len(planes)}_{ac0.shortname}_{hub.icao}.csv", data,
                      header, items, footer, max(1, min(per_page, MAX_TOP)))
        reply.text = paginate(reply, 3900)[0]
        return reply

    # ---------- /beli ----------
    async def beli(self, hub_q: str, budget: float | None, s: Settings, sort: str = "untung",
                   top: int = 10, notify=None) -> str:
        hub = resolve_airport(hub_q)
        routes = await self._routes(hub, notify)
        ranked = await asyncio.to_thread(engine.rank_aircraft, hub, routes, s, budget, True, 1000)
        if sort == "roi":
            ranked.sort(key=lambda p: p.roi_days)
        ranked = ranked[:min(top, MAX_TOP)]
        if not ranked:
            return "Tidak ada pesawat yang cocok dengan budget/pengaturan ini."
        title = "ROI tercepat" if sort == "roi" else "untung/hari terbesar"
        lines = [f"🛒 <b>Pesawat terbaik dibeli untuk hub {hub.icao}</b> ({title}"
                 + (f", budget {money(budget)}" if budget else "") + ")",
                 settings_line(s), ""]
        for i, p in enumerate(ranked, 1):
            roi = f"{p.roi_days:.1f} hari" if math.isfinite(p.roi_days) else "-"
            lines.append(
                f"<b>{i}. {esc(p.ac.name)}</b> ({esc(p.ac.ename)}) — {money(p.ac.cost)}\n"
                f"   💰 {money(p.profit_day)}/hari · balik modal {roi}\n"
                f"   🛫 Rute terbaik: {p.dest.icao} {esc(p.dest.name)} ({p.distance:,.0f} km, "
                f"{p.flights_per_day}x/hari) · Y{p.seats['y']} J{p.seats['j']} F{p.seats['f']}")
        lines += ["", "<i>Dihitung untuk satu pesawat di rute terbaiknya. Pakai /rute &lt;pesawat&gt; "
                  "untuk pilihan rute lain.</i>"]
        return "\n".join(lines)

    # ---------- /hub ----------
    async def hub(self, s: Settings, country: str | None = None, continent: str | None = None,
                  budget: float | None = None, aircraft: str | None = None, top: int = 10) -> str:
        min_rwy = 0
        ac_note = ""
        if aircraft:
            model = resolve_model(aircraft)
            if s.mode == engine.REALISM:
                min_rwy = model[0].rwy
                ac_note = f" · landasan ≥ {min_rwy:,} ft untuk {esc(model[0].name)}"
        hubs = engine.rank_hubs(s, country, continent, budget, min_rwy, min(top, MAX_TOP))
        if not hubs:
            return "Tidak ada bandara yang cocok dengan filter ini."
        where = ", ".join(x for x in [country, continent] if x) or "seluruh dunia"
        lines = [f"🏢 <b>Rekomendasi hub ({esc(where)})</b>{ac_note}",
                 f"<i>Biaya hub = biaya dasar × (pesawat dimiliki + 1) = × {s.planes_owned + 1}</i>", ""]
        for i, h in enumerate(hubs, 1):
            a = h.airport
            lines.append(f"<b>{i}. {a.icao}/{a.iata} {esc(a.name)}</b>, {esc(a.country)}\n"
                         f"   Biaya hub {money(h.cost)} · market {a.market}% · landasan {a.rwy:,} ft")
        lines += ["", "<i>Biaya hub tinggi = demand rata-rata tinggi (riset komunitas). Cek rute dengan "
                  "/rute &lt;pesawat&gt; &lt;hub&gt; sebelum membeli.</i>"]
        return "\n".join(lines)

    # ---------- /cek ----------
    async def cek(self, dep_q: str, arr_q: str, aircraft: str, s: Settings,
                  seats: dict[str, int] | None = None, prices: dict[str, int] | None = None,
                  flights: int | None = None) -> str:
        dep, arr = resolve_airport(dep_q), resolve_airport(arr_q)
        model = resolve_model(aircraft)
        rd = await self.game.route_demand(dep.id, arr.id)
        if not rd:
            raise UserError("Demand rute ini tidak bisa diambil dari game.")
        demand = {"y": rd.y, "j": rd.j, "f": rd.f}
        ac = model[0]
        if rd.distance > ac.range:
            raise UserError(f"Jarak {rd.distance:,.0f} km melebihi jangkauan {esc(ac.name)} ({ac.range:,} km).")
        if seats and seats["y"] + 2 * seats["j"] + 3 * seats["f"] > ac.capacity:
            raise UserError(f"Konfigurasi melebihi kapasitas {ac.capacity} "
                            f"(Y×1 + J×2 + F×3 = {seats['y'] + 2 * seats['j'] + 3 * seats['f']}).")
        best = engine.best_variant(model, rd.distance, demand, s, arr)
        lines = [f"🔍 <b>Audit rute {dep.icao} ⇄ {arr.icao}</b> dengan {esc(ac.name)} — {rd.distance:,.0f} km",
                 f"Demand/hari: Y {rd.y:,} · J {rd.j:,} · F {rd.f:,}", settings_line(s), ""]
        if seats or prices or flights:
            n = flights or (best.flights_per_day if best else 1)
            cur = engine.evaluate(best.ac if best else ac, rd.distance, demand, s, flights=n,
                                  seats=seats or (best.seats if best else None),
                                  prices=prices or engine.auto_prices(rd.distance, s.mode, ac.type == 2),
                                  dest=arr)
            if cur:
                lines += ["<b>Sekarang (perkiraan):</b>", plan_block(cur, s.mode), ""]
                if best:
                    gain = best.profit_day - cur.profit_day
                    lines += ["<b>Rekomendasi:</b>", plan_block(best, s.mode), "",
                              f"📈 Potensi tambahan: <b>{money(gain)}/hari</b>"
                              + (f" (+{gain / cur.profit_day * 100:.0f}%)" if cur.profit_day > 0 else "")]
        elif best:
            lines += ["<b>Rekomendasi:</b>", plan_block(best, s.mode)]
        return "\n".join(lines)

    # ---------- /catering ----------
    async def catering(self, pax_per_day: float, sell_rate: float = 1.0, hub_q: str | None = None) -> str:
        if pax_per_day <= 0:
            raise UserError("Isi jumlah penumpang yang berangkat dari hub per hari, mis. /catering 5000.")
        hub = resolve_airport(hub_q) if hub_q else None
        plans = engine.plan_catering(pax_per_day, sell_rate)
        p1 = plans[0]
        where = f" di {hub.icao}" if hub else ""
        if p1.meals == 0:
            return "Penumpang terlalu sedikit untuk paket catering terkecil (200 makanan)."
        buys = ", ".join(f"{a:,}" for a in p1.purchases)
        lines = [f"🍱 <b>Rekomendasi catering{where}</b>",
                 f"Penumpang berangkat ±{pax_per_day:,.0f}/hari · tingkat beli {sell_rate * 100:.0f}%", "",
                 f"✅ <b>Type #1 · durasi 1 Week · {p1.meals:,} makanan</b>",
                 f"   Beli: {buys}",
                 f"   Modal {money(p1.cost)} → perkiraan untung <b>{money(p1.expected_profit)}</b>/minggu", "",
                 "<b>Perbandingan tipe</b> (jumlah sama):"]
        for p in plans:
            lines.append(f"   Type #{p.type}: modal {money(p.cost)} · untung {money(p.expected_profit)} · "
                         f"margin ${p.profit_per_meal}/makanan")
        lines += ["", "<i>Semua tipe margin $2/makanan → Type #1 paling hemat modal & risiko. Harga tidak "
                  "tergantung durasi → pilih 1 Week. Jumlah = 90% perkiraan penumpang seminggu karena "
                  "makanan tak terjual hangus.</i>"]
        return "\n".join(lines)

    # ---------- /pesawat ----------
    async def pesawat(self, aircraft: str, s: Settings) -> str:
        model = resolve_model(aircraft)
        a = model[0]
        lines = [f"✈️ <b>{esc(a.name)}</b> ({esc(a.manufacturer)}, {a.kind})",
                 f"Harga {money(a.cost)} · kapasitas {a.capacity} · jangkauan {a.range:,} km",
                 f"Landasan min {a.rwy:,} ft · A-check {money(a.check_cost)} tiap {a.maint} jam",
                 f"Kru: {a.pilots} pilot, {a.crew} awak, {a.engineers} engineer, {a.technicians} teknisi",
                 "", "<b>Pilihan mesin:</b>"]
        for v in sorted(model, key=lambda v: -v.speed):
            lines.append(f"   {esc(v.ename)}: {engine.speed_kmh(v, s):,.0f} km/j ({s.mode}) · "
                         f"fuel {v.fuel} lbs/km · CO2 {v.co2} kg/pax/km")
        return "\n".join(lines)


HELP = (
    "🤖 <b>AM4 Strategy Bot</b>\n"
    "Bantu cari rute, pesawat, hub & catering paling untung di Airline Manager 4.\n\n"
    "/rute &lt;pesawat&gt; &lt;hub&gt; [armada=N] — rute terbaik + kursi + harga tiket "
    "(semua rute, dengan tombol halaman; armada=N membagi N pesawat ke rute-rute hub)\n"
    "/beli &lt;hub&gt; [budget] — pesawat terbaik untuk dibeli\n"
    "/hub [negara] — rekomendasi hub\n"
    "/cek &lt;asal&gt; &lt;tujuan&gt; &lt;pesawat&gt; [y= j= f=] [hy= hj= hf=] — audit rute\n"
    "/catering &lt;penumpang/hari&gt; [hub] — rekomendasi catering\n"
    "/pesawat &lt;nama&gt; — spesifikasi pesawat\n"
    "/ping — status bot\n"
    "/setchannel, /unsetchannel — (Discord, admin) batasi bot di channel tertentu\n\n"
    "<b>Pengaturan opsional</b> (tambahkan di akhir): mode=easy|realism, rep=90, fuel=500, co2=120, "
    "berangkat=4, ci=200, pesawat_dimiliki=0\n"
    "Contoh: <code>/rute a388 WIII mode=easy berangkat=2</code>"
)
