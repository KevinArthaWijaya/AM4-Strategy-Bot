"""Logika command (dipakai Discord & Telegram). Hasil berupa teks HTML ala Telegram.

Semua teks tersedia dalam Bahasa Indonesia ("id") dan English ("en"); bahasa dibawa
lewat Settings.lang.
"""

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
LANGS = ("id", "en")


def tr(lang: str, id_text: str, en_text: str) -> str:
    """Pilih teks sesuai bahasa."""
    return en_text if lang == "en" else id_text


def norm_lang(v: str | None) -> str | None:
    """'id', 'indonesia', 'en', 'english', 'en-US', ... -> 'id' / 'en' / None."""
    v = (v or "").strip().lower()
    if v.startswith(("id", "indo", "bahasa")):
        return "id"
    if v.startswith(("en", "eng", "inggris")):
        return "en"
    return None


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
    lang: str = "id"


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
    label = tr(reply.lang, "Halaman", "Page")
    return [f"{reply.header}\n\n" + "\n".join(p)
            + (f"\n\n{reply.footer}" if reply.footer else "")
            + (f"\n\n📄 {label} {i}/{n}" if n > 1 else "")
            for i, p in enumerate(pages, 1)]


def _csv(header: list[str], rows: list[list]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")     # ';' supaya langsung rapi di Excel versi Indonesia
    w.writerow(header)
    w.writerows(rows)
    return ("\ufeff" + buf.getvalue()).encode("utf-8")   # BOM: Excel membaca UTF-8 dengan benar


PLAN_HEADER = {
    "id": ["icao", "iata", "bandara", "negara", "jarak_km", "mesin", "terbang_per_hari",
           "jam_per_terbang", "kursi_y", "kursi_j", "kursi_f", "harga_y", "harga_j", "harga_f",
           "untung_per_hari", "demand_y", "demand_j", "demand_f", "muat_pesawat"],
    "en": ["icao", "iata", "airport", "country", "distance_km", "engine", "flights_per_day",
           "hours_per_flight", "seats_y", "seats_j", "seats_f", "price_y", "price_j", "price_f",
           "profit_per_day", "demand_y", "demand_j", "demand_f", "planes_fit"],
}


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


def hm(hours: float, lang: str = "id") -> str:
    h, m = int(hours), int(round((hours - int(hours)) * 60))
    if m == 60:
        h, m = h + 1, 0
    return f"{h}{tr(lang, 'j', 'h')} {m:02d}m"


def esc(s: str) -> str:
    return html.escape(str(s))


def per_day(lang: str) -> str:
    return tr(lang, "/hari", "/day")


def settings_line(s: Settings) -> str:
    L = s.lang
    return (f"<i>Mode {s.mode.title()} · {tr(L, 'reputasi', 'reputation')} {s.reputation:.0f}% · "
            f"fuel ${s.fuel_price:.0f} · CO2 ${s.co2_price:.0f} · "
            f"{tr(L, 'maks', 'max')} {s.max_departures}x {tr(L, 'berangkat/hari', 'departures/day')} · "
            f"CI {s.ci}</i>")


def resolve_airport(q: str, lang: str = "id") -> gamedata.Airport:
    a = gamedata.find_airport(q or "")
    if not a:
        raise UserError(tr(lang, f"Bandara '{esc(q)}' tidak ditemukan. Pakai kode ICAO/IATA, mis. WIII atau CGK.",
                           f"Airport '{esc(q)}' not found. Use an ICAO/IATA code, e.g. WIII or CGK."))
    return a


def resolve_model(q: str, lang: str = "id") -> list[gamedata.Aircraft]:
    models = gamedata.find_models(q or "")
    if not models:
        raise UserError(tr(lang, f"Pesawat '{esc(q)}' tidak ditemukan. Contoh: b744, a388, B737-800.",
                           f"Aircraft '{esc(q)}' not found. Examples: b744, a388, B737-800."))
    if len(models) > 1:
        names = esc(", ".join(sorted({m[0].shortname for m in models})[:12]))
        raise UserError(tr(lang, f"'{esc(q)}' cocok dengan beberapa pesawat: {names}. Tulis lebih spesifik.",
                           f"'{esc(q)}' matches several aircraft: {names}. Be more specific."))
    return models[0]


def plan_block(p: engine.Plan, mode: str, rank: int | None = None, lang: str = "id") -> str:
    auto = engine.auto_prices(p.distance, mode, p.ac.type == 2)
    head = f"{rank}. " if rank else ""
    dest = f"{p.dest.icao} {esc(p.dest.name)}, {esc(p.dest.country)}" if p.dest else "-"
    L = lang
    return (
        f"<b>{head}{dest}</b> — {p.distance:,.0f} km\n"
        f"   💰 <b>{money(p.profit_day)}{per_day(L)}</b> · {p.flights_per_day}x "
        f"{tr(L, 'terbang/hari', 'flights/day')} · {hm(p.hours, L)} {tr(L, 'per terbang', 'per flight')}\n"
        f"   💺 {tr(L, 'Kursi', 'Seats')}: Y {p.seats['y']} · J {p.seats['j']} · F {p.seats['f']}\n"
        f"   🎫 {tr(L, 'Harga', 'Prices')}: Y ${p.prices['y']:,} · J ${p.prices['j']:,} · F ${p.prices['f']:,} "
        f"<i>(autoprice {auto['y']:,}/{auto['j']:,}/{auto['f']:,})</i>\n"
        f"   📊 Demand{per_day(L)}: {p.demand['y']:,} / {p.demand['j']:,} / {p.demand['f']:,} · "
        f"{tr(L, 'muat', 'fits')} ±{p.planes_on_route} {tr(L, 'pesawat', 'planes')}"
    )


class Commands:
    def __init__(self, game: GameClient) -> None:
        self.game = game

    async def _routes(self, hub: gamedata.Airport, lang: str, notify=None):
        complete, _ = self.game.cache.scan_state(hub.id)
        if not complete and notify:
            await notify(tr(lang,
                            f"⏳ Hub <b>{hub.icao}</b> baru pertama kali dipakai. Mengambil demand semua "
                            "rute dari game (±2-3 menit, hanya sekali)...",
                            f"⏳ First time using hub <b>{hub.icao}</b>. Fetching demand for every route "
                            "from the game (~2-3 minutes, only once)..."))
        return await self.game.scan_hub(hub.id)

    # ---------- /rute ----------
    async def rute(self, aircraft: str, hub_q: str, s: Settings, top: int = 5, notify=None,
                   fleet: int | None = None) -> Reply:
        L = s.lang
        model = resolve_model(aircraft, L)
        hub = resolve_airport(hub_q, L)
        ac0 = model[0]
        if ac0.type == 1:
            raise UserError(tr(L, "Pesawat kargo belum didukung. Pilih pesawat penumpang/VIP.",
                               "Cargo aircraft are not supported yet. Pick a passenger/VIP aircraft."))
        if s.mode == engine.REALISM and hub.rwy < ac0.rwy:
            raise UserError(tr(L,
                               f"Landasan {hub.icao} ({hub.rwy:,} ft) terlalu pendek untuk {esc(ac0.name)} "
                               f"(butuh {ac0.rwy:,} ft) di mode Realism.",
                               f"{hub.icao} runway ({hub.rwy:,} ft) is too short for {esc(ac0.name)} "
                               f"(needs {ac0.rwy:,} ft) in Realism mode."))
        if fleet is not None and not 1 <= fleet <= MAX_FLEET:
            raise UserError(tr(L, f"Jumlah armada harus 1–{MAX_FLEET}.", f"Fleet size must be 1–{MAX_FLEET}."))
        routes = await self._routes(hub, L, notify)
        if fleet:
            return await self._rute_fleet(model, hub, routes, s, fleet, top)
        plans = await asyncio.to_thread(engine.best_routes, model, hub, routes, s, None)
        if not plans:
            return Reply(tr(L, f"Tidak ada rute menguntungkan untuk {esc(ac0.name)} dari {hub.icao} "
                               "dengan pengaturan ini.",
                            f"No profitable routes for {esc(ac0.name)} from {hub.icao} with these settings."),
                         lang=L)
        header = "\n".join([
            tr(L, f"✈️ <b>Rute terbaik {esc(ac0.name)} dari {hub.icao} ({esc(hub.name)})</b> — "
                  f"{len(plans):,} rute untung",
               f"✈️ <b>Best routes for {esc(ac0.name)} from {hub.icao} ({esc(hub.name)})</b> — "
               f"{len(plans):,} profitable routes"),
            tr(L, f"Mesin terbaik: <b>{esc(plans[0].ac.ename)}</b> · jangkauan {ac0.range:,} km · "
                  f"kapasitas {ac0.capacity} · harga {money(ac0.cost)}",
               f"Best engine: <b>{esc(plans[0].ac.ename)}</b> · range {ac0.range:,} km · "
               f"capacity {ac0.capacity} · price {money(ac0.cost)}"),
            settings_line(s),
        ])
        items = [plan_block(p, s.mode, i + 1, L) for i, p in enumerate(plans)]
        footer = tr(L, f"💡 Punya banyak {esc(ac0.shortname)} di hub ini? Tambahkan <b>armada=jumlah</b> "
                       "untuk membagi pesawat ke rute sesuai sisa demand.",
                    f"💡 Own several {esc(ac0.shortname)} at this hub? Add <b>fleet=number</b> to spread "
                    "them over routes based on remaining demand.")
        data = _csv(["no"] + PLAN_HEADER[L], [[i] + _plan_row(p) for i, p in enumerate(plans, 1)])
        name = tr(L, "rute", "routes")
        reply = Reply("", f"{name}_{ac0.shortname}_{hub.icao}.csv", data, header, items, footer,
                      max(1, min(top, MAX_TOP)), L)
        reply.text = paginate(reply, 3900)[0]
        return reply

    async def _rute_fleet(self, model, hub, routes, s: Settings, fleet: int, per_page: int = 5) -> Reply:
        L = s.lang
        ac0 = model[0]
        planes = await asyncio.to_thread(engine.allocate_fleet, model, hub, routes, s, fleet)
        if not planes:
            return Reply(tr(L, f"Tidak ada rute menguntungkan untuk {esc(ac0.name)} dari {hub.icao}.",
                            f"No profitable routes for {esc(ac0.name)} from {hub.icao}."), lang=L)
        groups: OrderedDict[int, list] = OrderedDict()
        for p in planes:
            groups.setdefault(p.dest.id, []).append(p)
        order = sorted(groups.values(), key=lambda ps: -sum(p.profit_day for p in ps))
        total = sum(p.profit_day for p in planes)
        short = (tr(L, f" · ⚠️ hanya {len(planes)} dari {fleet} pesawat yang masih untung",
                    f" · ⚠️ only {len(planes)} of {fleet} planes are still profitable")
                 if len(planes) < fleet else "")
        header = "\n".join([
            tr(L, f"🛫 <b>Rencana {len(planes)} {esc(ac0.name)} dari {hub.icao} ({esc(hub.name)})</b>",
               f"🛫 <b>Plan for {len(planes)} {esc(ac0.name)} from {hub.icao} ({esc(hub.name)})</b>"),
            tr(L, f"Total perkiraan untung: <b>{money(total)}/hari</b> · {len(groups)} rute",
               f"Estimated total profit: <b>{money(total)}/day</b> · {len(groups)} routes") + short,
            settings_line(s)])
        items = []
        for i, ps in enumerate(order, 1):
            d = ps[0].dest
            block = [f"<b>{i}. {d.icao} {esc(d.name)}, {esc(d.country)}</b> — {ps[0].distance:,.0f} km · "
                     f"<b>{len(ps)} {tr(L, 'pesawat', 'plane' if len(ps) == 1 else 'planes')}</b> · "
                     f"{money(sum(p.profit_day for p in ps))}{per_day(L)}"]
            cfg = Counter((p.flights_per_day, p.seats["y"], p.seats["j"], p.seats["f"],
                           p.prices["y"], p.prices["j"], p.prices["f"], round(p.profit_day)) for p in ps)
            for (fl, y, j, f, hy, hj, hf, pr), cnt in cfg.items():
                block.append(f"   • {cnt}× {fl}x{per_day(L)} · Y{y} J{j} F{f} · ${hy:,}/${hj:,}/${hf:,} · "
                             f"{money(pr)}{per_day(L)} {tr(L, 'per pesawat', 'per plane')}")
            items.append("\n".join(block))
        footer = tr(L, "<i>Pesawat berikutnya di rute yang sama memakai sisa demand, jadi kursinya bisa "
                       "berbeda.</i>",
                    "<i>Each extra plane on the same route uses the remaining demand, so its seats may "
                    "differ.</i>")
        data = _csv([tr(L, "pesawat_ke", "plane_no")] + PLAN_HEADER[L],
                    [[i] + _plan_row(p) for i, p in enumerate(planes, 1)])
        name = tr(L, "armada", "fleet")
        reply = Reply("", f"{name}_{len(planes)}_{ac0.shortname}_{hub.icao}.csv", data,
                      header, items, footer, max(1, min(per_page, MAX_TOP)), L)
        reply.text = paginate(reply, 3900)[0]
        return reply

    # ---------- /beli ----------
    async def beli(self, hub_q: str, budget: float | None, s: Settings, sort: str = "untung",
                   top: int = 10, notify=None) -> str:
        L = s.lang
        hub = resolve_airport(hub_q, L)
        routes = await self._routes(hub, L, notify)
        ranked = await asyncio.to_thread(engine.rank_aircraft, hub, routes, s, budget, True, 1000)
        if sort == "roi":
            ranked.sort(key=lambda p: p.roi_days)
        ranked = ranked[:min(top, MAX_TOP)]
        if not ranked:
            return tr(L, "Tidak ada pesawat yang cocok dengan budget/pengaturan ini.",
                      "No aircraft match this budget/settings.")
        title = (tr(L, "ROI tercepat", "fastest payback") if sort == "roi"
                 else tr(L, "untung/hari terbesar", "highest profit/day"))
        lines = [tr(L, f"🛒 <b>Pesawat terbaik dibeli untuk hub {hub.icao}</b> ({title}",
                    f"🛒 <b>Best aircraft to buy for hub {hub.icao}</b> ({title}")
                 + (f", budget {money(budget)}" if budget else "") + ")",
                 settings_line(s), ""]
        for i, p in enumerate(ranked, 1):
            roi = f"{p.roi_days:.1f} {tr(L, 'hari', 'days')}" if math.isfinite(p.roi_days) else "-"
            lines.append(
                f"<b>{i}. {esc(p.ac.name)}</b> ({esc(p.ac.ename)}) — {money(p.ac.cost)}\n"
                f"   💰 {money(p.profit_day)}{per_day(L)} · {tr(L, 'balik modal', 'payback')} {roi}\n"
                f"   🛫 {tr(L, 'Rute terbaik', 'Best route')}: {p.dest.icao} {esc(p.dest.name)} "
                f"({p.distance:,.0f} km, {p.flights_per_day}x{per_day(L)}) · "
                f"Y{p.seats['y']} J{p.seats['j']} F{p.seats['f']}")
        lines += ["", tr(L, "<i>Dihitung untuk satu pesawat di rute terbaiknya. Pakai /rute &lt;pesawat&gt; "
                            "untuk pilihan rute lain.</i>",
                         "<i>Calculated for one plane on its best route. Use /route &lt;aircraft&gt; "
                         "for other routes.</i>")]
        return "\n".join(lines)

    # ---------- /hub ----------
    async def hub(self, s: Settings, country: str | None = None, continent: str | None = None,
                  budget: float | None = None, aircraft: str | None = None, top: int = 10) -> str:
        L = s.lang
        min_rwy = 0
        ac_note = ""
        if aircraft:
            model = resolve_model(aircraft, L)
            if s.mode == engine.REALISM:
                min_rwy = model[0].rwy
                ac_note = tr(L, f" · landasan ≥ {min_rwy:,} ft untuk {esc(model[0].name)}",
                             f" · runway ≥ {min_rwy:,} ft for {esc(model[0].name)}")
        hubs = engine.rank_hubs(s, country, continent, budget, min_rwy, min(top, MAX_TOP))
        if not hubs:
            return tr(L, "Tidak ada bandara yang cocok dengan filter ini.", "No airports match this filter.")
        where = ", ".join(x for x in [country, continent] if x) or tr(L, "seluruh dunia", "worldwide")
        lines = [tr(L, f"🏢 <b>Rekomendasi hub ({esc(where)})</b>", f"🏢 <b>Hub recommendations ({esc(where)})</b>")
                 + ac_note,
                 tr(L, f"<i>Biaya hub = biaya dasar × (pesawat dimiliki + 1) = × {s.planes_owned + 1}</i>",
                    f"<i>Hub cost = base cost × (planes owned + 1) = × {s.planes_owned + 1}</i>"), ""]
        for i, h in enumerate(hubs, 1):
            a = h.airport
            lines.append(f"<b>{i}. {a.icao}/{a.iata} {esc(a.name)}</b>, {esc(a.country)}\n"
                         f"   {tr(L, 'Biaya hub', 'Hub cost')} {money(h.cost)} · market {a.market}% · "
                         f"{tr(L, 'landasan', 'runway')} {a.rwy:,} ft")
        lines += ["", tr(L, "<i>Biaya hub tinggi = demand rata-rata tinggi (riset komunitas). Cek rute dengan "
                            "/rute &lt;pesawat&gt; &lt;hub&gt; sebelum membeli.</i>",
                         "<i>Higher hub cost = higher average demand (community research). Check routes with "
                         "/route &lt;aircraft&gt; &lt;hub&gt; before buying.</i>")]
        return "\n".join(lines)

    # ---------- /cek ----------
    async def cek(self, dep_q: str, arr_q: str, aircraft: str, s: Settings,
                  seats: dict[str, int] | None = None, prices: dict[str, int] | None = None,
                  flights: int | None = None) -> str:
        L = s.lang
        dep, arr = resolve_airport(dep_q, L), resolve_airport(arr_q, L)
        model = resolve_model(aircraft, L)
        rd = await self.game.route_demand(dep.id, arr.id)
        if not rd:
            raise UserError(tr(L, "Demand rute ini tidak bisa diambil dari game.",
                               "Could not get this route's demand from the game."))
        demand = {"y": rd.y, "j": rd.j, "f": rd.f}
        ac = model[0]
        if rd.distance > ac.range:
            raise UserError(tr(L, f"Jarak {rd.distance:,.0f} km melebihi jangkauan {esc(ac.name)} ({ac.range:,} km).",
                               f"Distance {rd.distance:,.0f} km exceeds the range of {esc(ac.name)} "
                               f"({ac.range:,} km)."))
        if seats and seats["y"] + 2 * seats["j"] + 3 * seats["f"] > ac.capacity:
            used = seats["y"] + 2 * seats["j"] + 3 * seats["f"]
            raise UserError(tr(L, f"Konfigurasi melebihi kapasitas {ac.capacity} (Y×1 + J×2 + F×3 = {used}).",
                               f"Configuration exceeds capacity {ac.capacity} (Y×1 + J×2 + F×3 = {used})."))
        best = engine.best_variant(model, rd.distance, demand, s, arr)
        lines = [tr(L, f"🔍 <b>Audit rute {dep.icao} ⇄ {arr.icao}</b> dengan {esc(ac.name)} — {rd.distance:,.0f} km",
                    f"🔍 <b>Route audit {dep.icao} ⇄ {arr.icao}</b> with {esc(ac.name)} — {rd.distance:,.0f} km"),
                 f"Demand{per_day(L)}: Y {rd.y:,} · J {rd.j:,} · F {rd.f:,}", settings_line(s), ""]
        rec = tr(L, "<b>Rekomendasi:</b>", "<b>Recommended:</b>")
        if seats or prices or flights:
            n = flights or (best.flights_per_day if best else 1)
            cur = engine.evaluate(best.ac if best else ac, rd.distance, demand, s, flights=n,
                                  seats=seats or (best.seats if best else None),
                                  prices=prices or engine.auto_prices(rd.distance, s.mode, ac.type == 2),
                                  dest=arr)
            if cur:
                lines += [tr(L, "<b>Sekarang (perkiraan):</b>", "<b>Current (estimate):</b>"),
                          plan_block(cur, s.mode, lang=L), ""]
                if best:
                    gain = best.profit_day - cur.profit_day
                    lines += [rec, plan_block(best, s.mode, lang=L), "",
                              tr(L, f"📈 Potensi tambahan: <b>{money(gain)}/hari</b>",
                                 f"📈 Potential gain: <b>{money(gain)}/day</b>")
                              + (f" (+{gain / cur.profit_day * 100:.0f}%)" if cur.profit_day > 0 else "")]
        elif best:
            lines += [rec, plan_block(best, s.mode, lang=L)]
        return "\n".join(lines)

    # ---------- /catering ----------
    async def catering(self, pax_per_day: float, sell_rate: float = 1.0, hub_q: str | None = None,
                       lang: str = "id") -> str:
        L = lang
        if pax_per_day <= 0:
            raise UserError(tr(L, "Isi jumlah penumpang yang berangkat dari hub per hari, mis. /catering 5000.",
                               "Enter the number of passengers departing the hub per day, e.g. /catering 5000."))
        hub = resolve_airport(hub_q, L) if hub_q else None
        plans = engine.plan_catering(pax_per_day, sell_rate)
        p1 = plans[0]
        where = (tr(L, f" di {hub.icao}", f" at {hub.icao}")) if hub else ""
        if p1.meals == 0:
            return tr(L, "Penumpang terlalu sedikit untuk paket catering terkecil (200 makanan).",
                      "Too few passengers for the smallest catering package (200 meals).")
        buys = ", ".join(f"{a:,}" for a in p1.purchases)
        lines = [tr(L, f"🍱 <b>Rekomendasi catering{where}</b>", f"🍱 <b>Catering recommendation{where}</b>"),
                 tr(L, f"Penumpang berangkat ±{pax_per_day:,.0f}/hari · tingkat beli {sell_rate * 100:.0f}%",
                    f"Departing passengers ~{pax_per_day:,.0f}/day · buy rate {sell_rate * 100:.0f}%"), "",
                 tr(L, f"✅ <b>Type #1 · durasi 1 Week · {p1.meals:,} makanan</b>",
                    f"✅ <b>Type #1 · duration 1 Week · {p1.meals:,} meals</b>"),
                 f"   {tr(L, 'Beli', 'Buy')}: {buys}",
                 tr(L, f"   Modal {money(p1.cost)} → perkiraan untung <b>{money(p1.expected_profit)}</b>/minggu",
                    f"   Cost {money(p1.cost)} → estimated profit <b>{money(p1.expected_profit)}</b>/week"), "",
                 tr(L, "<b>Perbandingan tipe</b> (jumlah sama):", "<b>Type comparison</b> (same amount):")]
        for p in plans:
            lines.append(tr(L, f"   Type #{p.type}: modal {money(p.cost)} · untung {money(p.expected_profit)} · "
                               f"margin ${p.profit_per_meal}/makanan",
                            f"   Type #{p.type}: cost {money(p.cost)} · profit {money(p.expected_profit)} · "
                            f"margin ${p.profit_per_meal}/meal"))
        lines += ["", tr(L, "<i>Semua tipe margin $2/makanan → Type #1 paling hemat modal & risiko. Harga tidak "
                            "tergantung durasi → pilih 1 Week. Jumlah = 90% perkiraan penumpang seminggu karena "
                            "makanan tak terjual hangus.</i>",
                         "<i>Every type has a $2/meal margin → Type #1 needs the least money and risk. Price "
                         "does not depend on duration → pick 1 Week. Amount = 90% of a week's expected "
                         "passengers because unsold meals expire.</i>")]
        return "\n".join(lines)

    # ---------- /pesawat ----------
    async def pesawat(self, aircraft: str, s: Settings) -> str:
        L = s.lang
        model = resolve_model(aircraft, L)
        a = model[0]
        lines = [f"✈️ <b>{esc(a.name)}</b> ({esc(a.manufacturer)}, {a.kind})",
                 tr(L, f"Harga {money(a.cost)} · kapasitas {a.capacity} · jangkauan {a.range:,} km",
                    f"Price {money(a.cost)} · capacity {a.capacity} · range {a.range:,} km"),
                 tr(L, f"Landasan min {a.rwy:,} ft · A-check {money(a.check_cost)} tiap {a.maint} jam",
                    f"Min runway {a.rwy:,} ft · A-check {money(a.check_cost)} every {a.maint} hours"),
                 tr(L, f"Kru: {a.pilots} pilot, {a.crew} awak, {a.engineers} engineer, {a.technicians} teknisi",
                    f"Crew: {a.pilots} pilots, {a.crew} cabin crew, {a.engineers} engineers, "
                    f"{a.technicians} technicians"),
                 "", tr(L, "<b>Pilihan mesin:</b>", "<b>Engine options:</b>")]
        for v in sorted(model, key=lambda v: -v.speed):
            lines.append(f"   {esc(v.ename)}: {engine.speed_kmh(v, s):,.0f} km/{tr(L, 'j', 'h')} ({s.mode}) · "
                         f"fuel {v.fuel} lbs/km · CO2 {v.co2} kg/pax/km")
        return "\n".join(lines)


HELP = {
    "id": (
        "🤖 <b>AM4 Strategy Bot</b>\n"
        "Bantu cari rute, pesawat, hub & catering paling untung di Airline Manager 4.\n\n"
        "/rute &lt;pesawat&gt; &lt;hub&gt; [armada=N] — rute terbaik + kursi + harga tiket "
        "(semua rute, dengan tombol halaman; armada=N membagi N pesawat ke rute-rute hub)\n"
        "/beli &lt;hub&gt; [budget] — pesawat terbaik untuk dibeli\n"
        "/hub [negara] — rekomendasi hub\n"
        "/cek &lt;asal&gt; &lt;tujuan&gt; &lt;pesawat&gt; [y= j= f=] [hy= hj= hf=] — audit rute\n"
        "/catering &lt;penumpang/hari&gt; [hub] — rekomendasi catering\n"
        "/pesawat &lt;nama&gt; — spesifikasi pesawat\n"
        "/bahasa id|en — ganti bahasa\n"
        "/ping — status bot\n"
        "/setchannel, /unsetchannel — (Discord, admin) batasi bot di channel tertentu\n\n"
        "<b>Pengaturan opsional</b> (tambahkan di akhir): mode=easy|realism, rep=90, fuel=500, co2=120, "
        "berangkat=4, ci=200, pesawat_dimiliki=0\n"
        "Contoh: <code>/rute a388 WIII mode=easy berangkat=2</code>"
    ),
    "en": (
        "🤖 <b>AM4 Strategy Bot</b>\n"
        "Find the most profitable routes, aircraft, hubs & catering in Airline Manager 4.\n\n"
        "/route &lt;aircraft&gt; &lt;hub&gt; [fleet=N] — best routes + seats + ticket prices "
        "(all routes, with page buttons; fleet=N spreads N planes over the hub's routes)\n"
        "/buy &lt;hub&gt; [budget] — best aircraft to buy\n"
        "/hub [country] — hub recommendations\n"
        "/check &lt;from&gt; &lt;to&gt; &lt;aircraft&gt; [y= j= f=] [hy= hj= hf=] — route audit\n"
        "/catering &lt;passengers/day&gt; [hub] — catering recommendation\n"
        "/aircraft &lt;name&gt; — aircraft specs\n"
        "/language id|en — change language\n"
        "/ping — bot status\n"
        "/setchannel, /unsetchannel — (Discord, admin) limit the bot to certain channels\n\n"
        "<b>Optional settings</b> (add at the end): mode=easy|realism, rep=90, fuel=500, co2=120, "
        "departures=4, ci=200, owned=0\n"
        "Example: <code>/route a388 WIII mode=easy departures=2</code>"
    ),
}
