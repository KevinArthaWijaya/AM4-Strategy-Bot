"""Data statis AM4: bandara dan pesawat (dari dataset komunitas abc8747/am4, MIT)."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"

TYPE_NAMES = {0: "PAX", 1: "CARGO", 2: "VIP"}


@dataclass(frozen=True)
class Airport:
    id: int
    name: str
    fullname: str
    country: str
    continent: str
    iata: str
    icao: str
    lat: float
    lng: float
    rwy: int
    market: int
    hub_cost: int

    @property
    def label(self) -> str:
        return f"{self.icao}/{self.iata} {self.name}, {self.country}"


@dataclass(frozen=True)
class Aircraft:
    id: int
    shortname: str
    manufacturer: str
    name: str
    type: int          # 0 PAX, 1 CARGO, 2 VIP
    eid: int
    ename: str         # mesin
    speed: float       # km/jam (mode Realism)
    fuel: float        # lbs/km
    co2: float         # kg/pax/km
    cost: int
    capacity: int
    rwy: int           # landasan minimum (ft)
    check_cost: int    # biaya A-check
    range: int         # km
    maint: int         # jam antar A-check
    pilots: int
    crew: int
    engineers: int
    technicians: int

    @property
    def label(self) -> str:
        return f"{self.name} ({self.ename})"

    @property
    def kind(self) -> str:
        return TYPE_NAMES.get(self.type, "?")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _load_airports() -> dict[int, Airport]:
    out = {}
    with open(DATA / "airports.csv", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            out[int(r["id"])] = Airport(
                id=int(r["id"]), name=r["name"], fullname=r["fullname"], country=r["country"],
                continent=r["continent"], iata=r["iata"], icao=r["icao"],
                lat=float(r["lat"]), lng=float(r["lng"]), rwy=int(float(r["rwy"])),
                market=int(float(r["market"])), hub_cost=int(float(r["hub_cost"])))
    return out


def _load_aircraft() -> list[Aircraft]:
    out = []
    with open(DATA / "aircrafts.csv", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            out.append(Aircraft(
                id=int(r["id"]), shortname=r["shortname"], manufacturer=r["manufacturer"],
                name=r["name"], type=int(r["type"]), eid=int(r["eid"]), ename=r["ename"].strip(),
                speed=float(r["speed"]), fuel=float(r["fuel"]), co2=float(r["co2"]),
                cost=int(float(r["cost"])), capacity=int(float(r["capacity"])),
                rwy=int(float(r["rwy"])), check_cost=int(float(r["check_cost"])),
                range=int(float(r["range"])), maint=int(float(r["maint"])),
                pilots=int(r["pilots"]), crew=int(r["crew"]),
                engineers=int(r["engineers"]), technicians=int(r["technicians"])))
    return out


AIRPORTS: dict[int, Airport] = _load_airports()
_BY_CODE: dict[str, Airport] = {}
for _a in AIRPORTS.values():
    if _a.icao:
        _BY_CODE[_a.icao.upper()] = _a
    if _a.iata and _a.iata.upper() not in _BY_CODE:
        _BY_CODE[_a.iata.upper()] = _a

AIRCRAFT_VARIANTS: list[Aircraft] = _load_aircraft()
# Model -> daftar varian mesin
MODELS: dict[int, list[Aircraft]] = {}
for _v in AIRCRAFT_VARIANTS:
    MODELS.setdefault(_v.id, []).append(_v)


def find_airport(query: str) -> Airport | None:
    """Cari bandara dari ICAO, IATA, id, atau nama kota."""
    q = query.strip()
    if not q:
        return None
    if q.upper() in _BY_CODE:
        return _BY_CODE[q.upper()]
    if q.isdigit() and int(q) in AIRPORTS:
        return AIRPORTS[int(q)]
    nq = _norm(q)
    matches = [a for a in AIRPORTS.values() if _norm(a.name) == nq]
    if not matches:
        matches = [a for a in AIRPORTS.values()
                   if nq in _norm(a.name) or nq in _norm(a.fullname)]
    # Bandara dengan biaya hub terbesar biasanya bandara utama kota itu
    return max(matches, key=lambda a: a.hub_cost) if matches else None


def search_airports(query: str, limit: int = 25) -> list[Airport]:
    nq = _norm(query)
    if not nq:
        return sorted(AIRPORTS.values(), key=lambda a: -a.hub_cost)[:limit]
    hits = [a for a in AIRPORTS.values()
            if nq in _norm(a.icao) or nq in _norm(a.iata) or nq in _norm(a.name)
            or nq in _norm(a.country)]
    hits.sort(key=lambda a: (not (_norm(a.icao) == nq or _norm(a.iata) == nq), -a.hub_cost))
    return hits[:limit]


def find_models(query: str) -> list[list[Aircraft]]:
    """Cari model pesawat dari nama/shortname. Mengembalikan daftar model (tiap model = varian mesin)."""
    nq = _norm(query)
    if not nq:
        return []
    exact = [vs for vs in MODELS.values()
             if _norm(vs[0].shortname) == nq or _norm(vs[0].name) == nq]
    if exact:
        return exact
    return [vs for vs in MODELS.values()
            if nq in _norm(vs[0].shortname) or nq in _norm(vs[0].name)]


def search_models(query: str, limit: int = 25) -> list[list[Aircraft]]:
    models = find_models(query) if query.strip() else list(MODELS.values())
    return sorted(models, key=lambda vs: vs[0].name)[:limit]
