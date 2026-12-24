"""Akses ke data AM4 (hanya baca): demand rute, dengan cache SQLite.

Sumber data, sesuai urutan:
1. API resmi AM4 (https://airline4.net/api/docs/) jika AM4_API_KEY diisi.
   Kuota 500 request per 24 jam.
2. Halaman riset rute di game, lewat browser yang login dengan AM4_EMAIL/AM4_PASSWORD.
   Dipakai jika API tidak ada, gagal, atau kuotanya habis.

Bot hanya membaca data riset. Tidak ada aksi yang mengubah akun (beli, terbang, jual, dll.).
"""

from __future__ import annotations

import asyncio
import html as htmllib
import logging
import math
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

import aiohttp
from playwright.async_api import BrowserContext, Page, async_playwright

log = logging.getLogger("game")

BASE_URL = "https://www.airlinemanager.com/"
API_URL = "https://www.airlinemanager.com/api"
PAGE_SIZE = 50          # hasil per halaman riset (batas dari game)
MIN_INTERVAL = 1.2      # jeda minimum antar-request ke game (detik)
API_RESERVE = 5         # sisakan sedikit kuota API untuk /cek


class LoginRequired(RuntimeError):
    pass


class ApiUnavailable(RuntimeError):
    """API tidak bisa dipakai (tidak ada kunci, kuota habis, atau error)."""


class Am4Api:
    """Klien API resmi AM4 (GET + access_token)."""

    def __init__(self, key: str | None) -> None:
        self.key = key
        self.remaining: int | None = None
        self.disabled_until = 0.0
        self._session: aiohttp.ClientSession | None = None

    @property
    def usable(self) -> bool:
        return bool(self.key) and time.time() >= self.disabled_until

    async def close(self) -> None:
        if self._session:
            await self._session.close()

    async def get(self, **params) -> dict:
        if not self.usable:
            raise ApiUnavailable("API tidak aktif")
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        try:
            async with self._session.get(API_URL, params={"access_token": self.key, **params}) as r:
                data = await r.json(content_type=None)
        except Exception as exc:  # noqa: BLE001
            raise ApiUnavailable(f"API error: {exc}") from None
        status = (data or {}).get("status") or {}
        if "requests_remaining" in status:
            try:
                self.remaining = int(status["requests_remaining"])
            except (TypeError, ValueError):
                pass
        if status.get("request") != "success":
            desc = str(status.get("description") or status.get("request") or "tidak diketahui")
            if self.remaining == 0 or "limit" in desc.lower() or "remaining" in desc.lower():
                self.disabled_until = time.time() + 3600   # coba lagi sejam kemudian
            log.warning("API AM4 menolak: %s", desc)
            raise ApiUnavailable(desc)
        if self.remaining is not None and self.remaining <= 0:
            self.disabled_until = time.time() + 3600
        return data


def _api_int(v) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _api_airport(item: dict):
    from gamedata import _BY_CODE
    for k in ("icao", "iata"):
        code = str(item.get(k) or "").strip().upper()
        if code and code in _BY_CODE:
            return _BY_CODE[code]
    return None


@dataclass
class RouteDemand:
    dep: int
    arr: int
    distance: float   # km, jarak internal game (dipakai untuk harga tiket)
    y: int
    j: int
    f: int
    large: int
    heavy: int
    rwy: int          # landasan bandara tujuan (ft)
    market: int


# ---------- Parser HTML ----------

_ROW_RE = re.compile(
    r"data-distance=\"(?P<distance>[\d.]+)\"\s+data-yclass='(?P<y>\d+)'\s+data-jclass='(?P<j>\d+)'"
    r"\s+data-fclass='(?P<f>\d+)'\s+data-rwy='(?P<rwy>\d+)'\s+data-large=\"(?P<large>\d+)\""
    r"\s+data-heavy=\"(?P<heavy>\d+)\"[^>]*route_research_route\.php\?dep=(?P<dep>\d+)&arr=(?P<arr>\d+)"
    r"(?P<rest>.*?)Market:\s*<b>(?P<market>\d+)%",
    re.S,
)


def parse_research(html: str) -> list[RouteDemand]:
    out = []
    for m in _ROW_RE.finditer(html):
        out.append(RouteDemand(
            dep=int(m["dep"]), arr=int(m["arr"]), distance=float(m["distance"]),
            y=int(m["y"]), j=int(m["j"]), f=int(m["f"]),
            large=int(m["large"]), heavy=int(m["heavy"]),
            rwy=int(m["rwy"]), market=int(m["market"])))
    return out


def parse_route_page(html: str) -> tuple[int, int, int] | None:
    """Demand harian Y/J/F dari route_research_route.php."""
    text = re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", html)))
    m = re.search(r"Daily\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)", text)
    if not m:
        return None
    return tuple(int(x.replace(",", "")) for x in m.groups())  # type: ignore[return-value]


# ---------- Cache ----------

class DemandCache:
    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS demand (
                a INTEGER, b INTEGER, distance REAL, y INTEGER, j INTEGER, f INTEGER,
                large INTEGER, heavy INTEGER, PRIMARY KEY (a, b));
            CREATE TABLE IF NOT EXISTS scans (
                dep INTEGER PRIMARY KEY, complete INTEGER, min_distance REAL, updated REAL);
        """)

    @staticmethod
    def _key(x: int, y: int) -> tuple[int, int]:
        return (x, y) if x < y else (y, x)   # demand berlaku dua arah

    def put(self, rows: list[RouteDemand]) -> None:
        self.db.executemany(
            "INSERT OR REPLACE INTO demand VALUES (?,?,?,?,?,?,?,?)",
            [(*self._key(r.dep, r.arr), r.distance, r.y, r.j, r.f, r.large, r.heavy) for r in rows])
        self.db.commit()

    def get(self, dep: int, arr: int) -> RouteDemand | None:
        row = self.db.execute("SELECT distance,y,j,f,large,heavy FROM demand WHERE a=? AND b=?",
                              self._key(dep, arr)).fetchone()
        if not row:
            return None
        return RouteDemand(dep, arr, row[0], row[1], row[2], row[3], row[4], row[5], 0, 0)

    def from_hub(self, dep: int) -> list[RouteDemand]:
        rows = self.db.execute(
            "SELECT a,b,distance,y,j,f,large,heavy FROM demand WHERE a=? OR b=?", (dep, dep))
        out = []
        for a, b, d, y, j, f, lg, hv in rows:
            arr = b if a == dep else a
            out.append(RouteDemand(dep, arr, d, y, j, f, lg, hv, 0, 0))
        return out

    def scan_state(self, dep: int) -> tuple[bool, float | None]:
        row = self.db.execute("SELECT complete, min_distance FROM scans WHERE dep=?",
                              (dep,)).fetchone()
        return (bool(row[0]), row[1]) if row else (False, None)

    def set_scan(self, dep: int, complete: bool, min_distance: float | None) -> None:
        self.db.execute("INSERT OR REPLACE INTO scans VALUES (?,?,?,?)",
                        (dep, int(complete), min_distance, time.time()))
        self.db.commit()


# ---------- Klien game ----------

class GameClient:
    def __init__(self, email: str | None, password: str | None, profile_dir: Path,
                 cache_path: Path, headless: bool = True, api_key: str | None = None) -> None:
        self.email, self.password = email, password
        self.profile_dir, self.headless = profile_dir, headless
        self.cache = DemandCache(cache_path)
        self.api = Am4Api(api_key)
        self._pw = None
        self._ctx: BrowserContext | None = None
        self._page: Page | None = None
        self._lock = asyncio.Lock()
        self._browser_lock = asyncio.Lock()
        self._last_request = 0.0
        self._scan_locks: dict[int, asyncio.Lock] = {}

    @property
    def has_login(self) -> bool:
        return bool(self.email and self.password)

    def source(self) -> str:
        parts = []
        if self.api.key:
            rem = f", sisa {self.api.remaining} request" if self.api.remaining is not None else ""
            parts.append(("API resmi" if self.api.usable else "API resmi (jeda, kuota habis)") + rem)
        if self.has_login:
            parts.append("halaman game" if self._page else "halaman game (browser belum dibuka)")
        return " + ".join(parts) or "hanya cache"

    async def start(self) -> None:
        """Siapkan sumber data. Browser hanya dibuka di awal jika tidak ada kunci API."""
        if not self.api.key and self.has_login:
            await self._ensure_browser()

    async def _ensure_browser(self) -> None:
        async with self._browser_lock:
            if self._page:
                return
            if not self.has_login:
                raise LoginRequired("API tidak tersedia dan AM4_EMAIL/AM4_PASSWORD belum diisi di .env.")
            self._pw = await async_playwright().start()
            self._ctx = await self._pw.chromium.launch_persistent_context(
                str(self.profile_dir), headless=self.headless)
            self._page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()
            await self.ensure_logged_in()

    async def close(self) -> None:
        await self.api.close()
        if self._ctx:
            await self._ctx.close()
        if self._pw:
            await self._pw.stop()

    async def _is_logged_in(self) -> bool:
        page = self._page
        return (await page.locator("#headerAccount").count() > 0
                and await page.locator("#loginForm").count() == 0)

    async def ensure_logged_in(self) -> None:
        page = self._page
        await page.goto(BASE_URL, wait_until="domcontentloaded")
        await page.wait_for_timeout(3000)
        if await self._is_logged_in():
            return
        if self.email and self.password:
            log.info("Login ke AM4 ...")
            try:
                await page.evaluate("typeof login === 'function' && login('show')")
                await page.locator("#lEmail").wait_for(state="visible", timeout=10000)
                await page.fill("#lEmail", self.email)
                await page.fill("#lPass", self.password)
                # Checkbox "Remember me" disembunyikan CSS dan wajib dicentang
                await page.evaluate("""() => {
                    const r = document.querySelector('#remember');
                    if (r && !r.checked) { r.checked = true;
                        r.dispatchEvent(new Event('change', {bubbles: true})); }
                }""")
                try:
                    await page.click("#btnLogin", timeout=5000)
                except Exception:
                    await page.evaluate("document.querySelector('#btnLogin').click()")
                await page.wait_for_selector("#headerAccount", timeout=20000)
                await page.wait_for_timeout(2000)
            except Exception as exc:  # noqa: BLE001
                log.warning("Login gagal: %s", exc)
        if not await self._is_logged_in():
            raise LoginRequired("Tidak bisa login ke AM4. Cek AM4_EMAIL/AM4_PASSWORD di .env.")
        log.info("Login AM4 berhasil.")

    async def _fetch(self, path: str) -> str:
        """GET halaman game dari dalam sesi login (dengan jeda & login ulang otomatis)."""
        await self._ensure_browser()
        async with self._lock:
            wait = MIN_INTERVAL - (time.monotonic() - self._last_request)
            if wait > 0:
                await asyncio.sleep(wait)
            for attempt in range(2):
                html = await self._page.evaluate(
                    "async (p) => (await fetch(p, {credentials: 'include'})).text()", path)
                self._last_request = time.monotonic()
                if "lEmail" in html or "loginForm" in html:
                    if attempt == 0:
                        log.info("Sesi AM4 habis, login ulang ...")
                        await self.ensure_logged_in()
                        continue
                    raise LoginRequired("Sesi AM4 tidak bisa dipulihkan.")
                return html
        return ""

    # ---------- Sumber: halaman game ----------

    async def research_page(self, dep: int, max_dist: float) -> list[RouteDemand]:
        """Satu halaman riset: maksimal 50 tujuan dengan jarak <= max_dist (urut menurun)."""
        path = (f"research_main.php?mode=search&rwy=1000&dist={max_dist:.3f}"
                f"&depId={dep}&arr=0&arrId=0&charter=0")
        return parse_research(await self._fetch(path))

    # ---------- Sumber: API resmi ----------

    async def api_research(self, dep: int, max_dist: float) -> list[RouteDemand]:
        from engine import distance_km
        from gamedata import AIRPORTS
        if self.api.remaining is not None and self.api.remaining <= API_RESERVE:
            raise ApiUnavailable("kuota API hampir habis")
        hub = AIRPORTS[dep]
        if not hub.icao:
            raise ApiUnavailable("hub tanpa kode ICAO")
        data = await self.api.get(fields="research", dep_icao=hub.icao, min_runway=0,
                                  max_distance=math.ceil(max_dist))
        items = ((data.get("route") or {}).get("data")) or data.get("data") or []
        out = []
        for it in items:
            a = _api_airport(it)
            if not a or a.id == dep:
                continue
            # Jarak dihitung sendiri: identik dengan jarak internal game (selisih < 1e-9 km),
            # sedangkan API membulatkannya.
            out.append(RouteDemand(
                dep, a.id, distance_km(hub.lat, hub.lng, a.lat, a.lng),
                _api_int(it.get("economy_class_demand")), _api_int(it.get("business_class_demand")),
                _api_int(it.get("first_class_demand")), _api_int(it.get("cargo_large_demand")),
                _api_int(it.get("cargo_heavy_demand")), _api_int(it.get("runway")) or a.rwy,
                _api_int(it.get("market")) or a.market))
        return out

    async def api_route(self, dep: int, arr: int) -> RouteDemand | None:
        from engine import distance_km
        from gamedata import AIRPORTS
        a, b = AIRPORTS[dep], AIRPORTS[arr]
        if not (a.icao and b.icao):
            raise ApiUnavailable("bandara tanpa kode ICAO")
        data = await self.api.get(fields="demand", dep_icao=a.icao, arr_icao=b.icao)
        dem = data.get("demand") or {}
        if not dem:
            return None
        return RouteDemand(dep, arr, distance_km(a.lat, a.lng, b.lat, b.lng),
                           _api_int(dem.get("economy_class_demand")),
                           _api_int(dem.get("business_class_demand")),
                           _api_int(dem.get("first_class_demand")),
                           _api_int(dem.get("cargo_large_demand")),
                           _api_int(dem.get("cargo_heavy_demand")), b.rwy, b.market)

    # ---------- Gabungan ----------

    async def scan_hub(self, dep: int, progress=None) -> list[RouteDemand]:
        """Pindai semua tujuan dari sebuah bandara (sekali saja, lalu dari cache).

        Tiap halaman dicoba lewat API dulu, lalu halaman game. Kalau kuota API habis di
        tengah jalan, pindaian dilanjutkan dari jarak terakhir lewat halaman game.
        """
        lock = self._scan_locks.setdefault(dep, asyncio.Lock())
        async with lock:
            complete, min_dist = self.cache.scan_state(dep)
            if complete:
                return self.cache.from_hub(dep)
            pages, api_pages = 0, 0
            while True:
                max_dist = (min_dist - 0.001) if min_dist else 25000.0
                rows, via_api = None, False
                if self.api.usable:
                    try:
                        # API memakai jarak bulat: ambil s.d. ceil(max_dist), lalu buang
                        # yang sudah lewat batas supaya tidak berulang.
                        rows = [r for r in await self.api_research(dep, max_dist) if r.distance <= max_dist]
                        via_api = True
                    except ApiUnavailable as exc:
                        log.info("API tidak dipakai (%s), pakai halaman game.", exc)
                if rows is None:
                    rows = await self.research_page(dep, max_dist)
                pages += 1
                api_pages += via_api
                self.cache.put(rows)
                if not rows:
                    self.cache.set_scan(dep, True, min_dist)
                    break
                new_min = min(r.distance for r in rows)
                if min_dist is not None and new_min >= min_dist:   # tidak maju: anggap selesai
                    self.cache.set_scan(dep, True, min_dist)
                    break
                min_dist = new_min
                # Halaman game: < 50 baris berarti sudah habis. API: lanjut sampai kosong.
                if not via_api and len(rows) < PAGE_SIZE:
                    self.cache.set_scan(dep, True, min_dist)
                    break
                self.cache.set_scan(dep, False, min_dist)
                if progress:
                    await progress(pages, min_dist)
            log.info("Pindai hub %s selesai (%d halaman, %d lewat API).", dep, pages, api_pages)
            return self.cache.from_hub(dep)

    async def route_demand(self, dep: int, arr: int) -> RouteDemand | None:
        cached = self.cache.get(dep, arr)
        if cached:
            return cached
        if self.api.usable:
            try:
                r = await self.api_route(dep, arr)
                if r and r.distance > 0:
                    self.cache.put([r])
                    return r
            except ApiUnavailable as exc:
                log.info("API tidak dipakai (%s), pakai halaman game.", exc)
        html = await self._fetch(f"route_research_route.php?dep={dep}&arr={arr}")
        dem = parse_route_page(html)
        if not dem:
            return None
        from gamedata import AIRPORTS
        from engine import distance_km
        a, b = AIRPORTS[dep], AIRPORTS[arr]
        r = RouteDemand(dep, arr, distance_km(a.lat, a.lng, b.lat, b.lng), *dem, 0, 0, b.rwy, b.market)
        self.cache.put([r])
        return r
