"""Mesin perhitungan strategi AM4.

Rumus dari dokumentasi komunitas abc8747/am4 (formulae & configuration guide):
- harga tiket (autoprice & pengali optimal), urutan kelas kursi
- fuel, CO2, cost index, wear/repair, A-check
Kecepatan mode Easy = 1,5x Realism (diverifikasi dari waktu terbang di game).

Semua angka untung adalah PERKIRAAN untuk membandingkan pilihan, bukan angka pasti.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from gamedata import AIRPORTS, MODELS, Aircraft, Airport

EASY, REALISM = "easy", "realism"
SPEED_MULT = {EASY: 1.5, REALISM: 1.0}
SEAT_UNITS = {"y": 1, "j": 2, "f": 3}
OPT_MULT = {"y": 1.10, "j": 1.08, "f": 1.06}
OPT_MULT_VIP = {"y": 1.22, "j": 1.195, "f": 1.175}
VIP_FACTOR = 1.7489
PRICE_SAFETY = 2           # kurangi beberapa dolar agar penerbangan tidak kosong (pembulatan server)
EXPECTED_WEAR = 0.75       # % wear rata-rata per keberangkatan

# Catering (diamati langsung di game): pendapatan & biaya per makanan
CATERING = {1: (6, 4), 2: (10, 8), 3: (14, 12)}
CATERING_AMOUNTS = [200, 500, 1000, 2000, 3000, 4000, 5000, 10000, 15000,
                    20000, 50000, 100000, 200000]


@dataclass
class Settings:
    """Input pemain (semuanya opsional, ada nilai default)."""
    mode: str = EASY
    reputation: float = 90.0      # %
    fuel_price: float = 500.0     # $ / 1000 lbs (harga beli rata-rata)
    co2_price: float = 120.0      # $ / 1000 quota
    max_departures: int = 4       # berapa kali Anda bisa memberangkatkan pesawat per hari
    ci: int = 200                 # cost index
    fuel_training: int = 0        # 0-3
    co2_training: int = 0         # 0-5
    repair_training: int = 0      # 0-5
    planes_owned: int = 0         # pesawat yang pernah dibeli (biaya hub)
    lang: str = "id"              # bahasa balasan: "id" atau "en"


# ---------- Rumus dasar ----------

def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def ceil2(x: float) -> float:
    return math.ceil(x * 100) / 100


def auto_prices(d: float, mode: str, vip: bool = False) -> dict[str, int]:
    d = ceil2(d)
    if mode == REALISM:
        p = {"y": 0.3 * d + 150, "j": 0.6 * d + 500, "f": 0.9 * d + 1000}
    else:
        p = {"y": 0.4 * d + 170, "j": 0.8 * d + 560, "f": 1.2 * d + 1200}
    k = VIP_FACTOR if vip else 1.0
    # Game menampilkan floor(rumus) + 1 (dicek: WIII-ZJHK 2927,5 km -> 1342/2903/4714)
    return {c: int(v * k) + 1 for c, v in p.items()}


def optimal_prices(d: float, mode: str, vip: bool = False) -> dict[str, int]:
    mult = OPT_MULT_VIP if vip else OPT_MULT
    return {c: int(v * mult[c]) - PRICE_SAFETY for c, v in auto_prices(d, mode, vip).items()}


def seat_order(d: float, mode: str) -> list[str]:
    """Urutan kelas paling bernilai per unit kapasitas (dari guide konfigurasi)."""
    if mode == REALISM:
        if d < 13888.89:
            return ["f", "j", "y"]
        if d < 15694.44:
            return ["j", "f", "y"]
        if d < 17500:
            return ["j", "y", "f"]
        return ["y", "j", "f"]
    if d < 14425:
        return ["f", "j", "y"]
    if d < 14812.5:
        return ["f", "y", "j"]
    if d < 15200:
        return ["y", "f", "j"]
    return ["y", "j", "f"]


def speed_kmh(ac: Aircraft, s: Settings) -> float:
    return ac.speed * SPEED_MULT[s.mode] * (0.0035 * s.ci + 0.3)


def flight_hours(ac: Aircraft, d: float, s: Settings) -> float:
    return d / speed_kmh(ac, s)


def load_factor(s: Settings, priced_above_auto: bool = True) -> float:
    """Perkiraan keterisian kursi saat demand masih tersedia (dari guide, tanpa stopover)."""
    r = max(0.0, min(100.0, s.reputation))
    return min(1.0, 0.0090435 * r if priced_above_auto else 0.0095265 * r)


# ---------- Konfigurasi & untung ----------

@dataclass
class Plan:
    ac: Aircraft
    dest: Airport | None
    distance: float
    flights_per_day: int
    hours: float                       # waktu terbang satu kali
    seats: dict[str, int]
    prices: dict[str, int]
    revenue_leg: float
    fuel_leg: float
    co2_leg: float
    repair_leg: float
    check_day: float
    profit_day: float
    demand: dict[str, int] = field(default_factory=dict)
    planes_on_route: int = 1           # berapa pesawat bisa di rute ini sebelum demand habis

    @property
    def roi_days(self) -> float:
        return self.ac.cost / self.profit_day if self.profit_day > 0 else math.inf


def configure(capacity: int, demand: dict[str, int], flights: int, d: float,
              mode: str) -> dict[str, int]:
    """Isi kelas paling bernilai dulu, sebanyak demand harian / jumlah penerbangan."""
    remaining = capacity
    seats = {"y": 0, "j": 0, "f": 0}
    for c in seat_order(d, mode):
        want = demand[c] // flights
        n = min(want, remaining // SEAT_UNITS[c])
        seats[c] = n
        remaining -= n * SEAT_UNITS[c]
    seats["y"] += remaining   # sisa kapasitas jadi kursi Y (tidak terjual kalau demand habis)
    return seats


def evaluate(ac: Aircraft, d: float, demand: dict[str, int], s: Settings,
             flights: int | None = None, seats: dict[str, int] | None = None,
             prices: dict[str, int] | None = None, dest: Airport | None = None) -> Plan | None:
    """Hitung untung/hari untuk satu pesawat di satu rute."""
    if d > ac.range or d <= 0:
        return None
    vip = ac.type == 2
    hours = flight_hours(ac, d, s)
    max_flights = max(0, min(int(24 // hours), s.max_departures))
    if max_flights < 1:
        return None
    candidates = [flights] if flights else range(1, max_flights + 1)
    best: Plan | None = None
    auto = auto_prices(d, s.mode, vip)
    for n in candidates:
        sc = seats or configure(ac.capacity, demand, n, d, s.mode)
        pr = prices or optimal_prices(d, s.mode, vip)
        above = all(pr[c] > auto[c] for c in pr)
        lf = load_factor(s, above)
        sold = {c: lf * min(sc[c], demand[c] / n) for c in sc}
        revenue = sum(sold[c] * pr[c] for c in sc)
        dd = ceil2(d)
        fuel_lbs = ac.fuel * dd * (s.ci / 500 + 0.6) * (1 - 0.01 * s.fuel_training)
        fuel_cost = fuel_lbs / 1000 * s.fuel_price
        pax_units = sold["y"] + 2 * sold["j"] + 3 * sold["f"] + sc["y"] + sc["j"] + sc["f"]
        co2_kg = (ac.co2 * dd * pax_units * (s.co2_training * -0.01 + 1)
                  * (s.ci / 2000 + 0.9))
        co2_cost = co2_kg / 1000 * s.co2_price
        repair = 0.001 * ac.cost * EXPECTED_WEAR * (1 - 0.02 * s.repair_training)
        check_mult = 2 if s.mode == REALISM else 1
        check_day = ac.check_cost * check_mult / max(ac.maint, 1) * hours * n
        profit = n * (revenue - fuel_cost - co2_cost - repair) - check_day
        plan = Plan(ac, dest, d, n, hours, sc, pr, revenue, fuel_cost, co2_cost, repair,
                    check_day, profit, dict(demand))
        if best is None or plan.profit_day > best.profit_day:
            best = plan
    if best:
        # Total demand (dalam unit kapasitas) dibanding kapasitas satu pesawat per hari
        demand_units = sum(demand[c] * SEAT_UNITS[c] for c in demand)
        plane_units = ac.capacity * best.flights_per_day
        best.planes_on_route = max(1, int(demand_units // plane_units)) if plane_units else 1
    return best


def runway_ok(ac: Aircraft, hub: Airport, dest_rwy: int, s: Settings) -> bool:
    if s.mode != REALISM:
        return True
    return hub.rwy >= ac.rwy and dest_rwy >= ac.rwy


def best_variant(model: list[Aircraft], d: float, demand: dict[str, int], s: Settings,
                 dest: Airport | None = None) -> Plan | None:
    plans = [evaluate(v, d, demand, s, dest=dest) for v in model]
    plans = [p for p in plans if p]
    return max(plans, key=lambda p: p.profit_day) if plans else None


def best_routes(model: list[Aircraft], hub: Airport, routes, s: Settings,
                top: int | None = 5) -> list[Plan]:
    """Rute paling untung untuk satu model pesawat dari hub."""
    ac0 = model[0]
    plans = []
    for r in routes:
        if r.distance > ac0.range or r.arr == hub.id:
            continue
        dest = AIRPORTS.get(r.arr)
        if not dest or not runway_ok(ac0, hub, dest.rwy, s):
            continue
        p = best_variant(model, r.distance, {"y": r.y, "j": r.j, "f": r.f}, s, dest)
        if p and p.profit_day > 0:
            plans.append(p)
    plans.sort(key=lambda p: -p.profit_day)
    return plans if top is None else plans[:top]


def allocate_fleet(model: list[Aircraft], hub: Airport, routes, s: Settings, n: int) -> list[Plan]:
    """Bagi n pesawat ke rute-rute terbaik, memperhitungkan sisa demand.

    Rakus (greedy): tiap pesawat ditaruh di rute yang memberi untung tambahan terbesar
    saat itu. Setelah dipasang, demand rute dikurangi kursi pesawat itu × jumlah terbang,
    lalu rute dihitung ulang untuk pesawat berikutnya (konfigurasi bisa beda).
    """
    import heapq
    ac0 = model[0]
    state: dict[int, tuple[Airport, float, dict[str, int]]] = {}
    heap: list[tuple[float, int, Plan]] = []
    for r in routes:
        if r.distance > ac0.range or r.arr == hub.id:
            continue
        dest = AIRPORTS.get(r.arr)
        if not dest or not runway_ok(ac0, hub, dest.rwy, s):
            continue
        dem = {"y": r.y, "j": r.j, "f": r.f}
        p = best_variant(model, r.distance, dem, s, dest)
        if p and p.profit_day > 0:
            state[r.arr] = (dest, r.distance, dem)
            heapq.heappush(heap, (-p.profit_day, r.arr, p))
    out: list[Plan] = []
    while heap and len(out) < n:
        _, arr, p = heapq.heappop(heap)
        out.append(p)
        dest, d, dem = state[arr]
        for c in dem:
            dem[c] = max(0, dem[c] - p.seats[c] * p.flights_per_day)
        nxt = best_variant(model, d, dict(dem), s, dest)
        if nxt and nxt.profit_day > 0:
            heapq.heappush(heap, (-nxt.profit_day, arr, nxt))
    return out


def rank_aircraft(hub: Airport, routes, s: Settings, budget: float | None = None,
                  include_vip: bool = True, top: int = 10) -> list[Plan]:
    """Peringkat model pesawat berdasarkan untung/hari di rute terbaiknya dari hub."""
    results = []
    # Pra-filter rute: urutkan berdasar jarak supaya bisa dipangkas per jangkauan
    routes = sorted(routes, key=lambda r: r.distance)
    for model in MODELS.values():
        ac0 = model[0]
        if ac0.type == 1 or (ac0.type == 2 and not include_vip):
            continue  # kargo belum didukung
        if budget is not None and ac0.cost > budget:
            continue
        plans = best_routes(model, hub, routes, s, top=1)
        if plans:
            results.append(plans[0])
    results.sort(key=lambda p: -p.profit_day)
    return results[:top]


@dataclass
class HubOption:
    airport: Airport
    cost: int
    score: float


def rank_hubs(s: Settings, country: str | None = None, continent: str | None = None,
              budget: float | None = None, min_rwy: int = 0, top: int = 10) -> list[HubOption]:
    """Biaya hub tinggi = demand rata-rata tinggi (guide demand). Skor: demand x market."""
    out = []
    for a in AIRPORTS.values():
        if country and country.lower() not in a.country.lower():
            continue
        if continent and continent.lower() not in a.continent.lower():
            continue
        if a.rwy < min_rwy:
            continue
        cost = a.hub_cost * (s.planes_owned + 1)
        if budget is not None and cost > budget:
            continue
        expected_demand = 0.0016346 * a.hub_cost + 243.24880
        out.append(HubOption(a, cost, expected_demand * (0.5 + a.market / 100)))
    out.sort(key=lambda h: -h.score)
    return out[:top]


@dataclass
class CateringPlan:
    type: int
    meals: int
    purchases: list[int]
    cost: int
    expected_profit: float
    profit_per_meal: int


def plan_catering(pax_per_day: float, sell_rate: float = 1.0, days: int = 7,
                  safety: float = 0.9) -> list[CateringPlan]:
    """Rekomendasi catering: jumlah makanan sesuai penumpang berangkat selama durasi."""
    target = int(pax_per_day * days * sell_rate * safety)
    # Pecah ke kombinasi jumlah yang tersedia di game (greedy, tidak melebihi target)
    purchases, left = [], target
    for amt in sorted(CATERING_AMOUNTS, reverse=True):
        while left >= amt:
            purchases.append(amt)
            left -= amt
    meals = sum(purchases)
    plans = []
    for t, (income, cost) in CATERING.items():
        sold = min(meals, pax_per_day * days * sell_rate)
        profit = sold * income - meals * cost
        plans.append(CateringPlan(t, meals, purchases, meals * cost, profit, income - cost))
    return plans
