"""AM4 Strategy Bot: rute, pesawat, hub & catering terbaik untuk Airline Manager 4.

Satu program menjalankan bot Discord (slash command) dan Telegram (long polling).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import html
import io
import json
import logging
import os
import re
import secrets
import time
from collections import OrderedDict
from pathlib import Path

import aiohttp
import discord
from discord import app_commands
from dotenv import load_dotenv

import engine
import gamedata
from commands import HELP, Commands, Reply, UserError, paginate
from engine import Settings
from game import GameClient, LoginRequired

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bot")

game = GameClient(os.getenv("AM4_EMAIL") or None, os.getenv("AM4_PASSWORD") or None,
                  ROOT / "browser-profile", ROOT / "demand.db",
                  headless=os.getenv("HEADLESS", "true").lower() != "false",
                  api_key=os.getenv("AM4_API_KEY", "").strip() or None)
cmds = Commands(game)
started_at = dt.datetime.now(dt.timezone.utc)


def default_settings() -> Settings:
    return Settings(mode=os.getenv("DEFAULT_MODE", "easy").lower())


def chunks(text: str, limit: int) -> list[str]:
    """Pecah pesan panjang per baris supaya tidak melebihi batas platform."""
    out, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > limit and cur:
            out.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        out.append(cur)
    return out


def html_to_md(text: str) -> str:
    text = (text.replace("<b>", "**").replace("</b>", "**").replace("<i>", "*").replace("</i>", "*")
            .replace("<code>", "`").replace("</code>", "`"))
    return html.unescape(text)


def uptime() -> str:
    secs = int((dt.datetime.now(dt.timezone.utc) - started_at).total_seconds())
    return f"{secs // 3600}h {secs % 3600 // 60}m"


async def start_game() -> None:
    if not game.api.key and not game.has_login:
        log.warning("AM4_API_KEY dan AM4_EMAIL/AM4_PASSWORD kosong: hanya hub yang sudah ada di cache "
                    "yang bisa dipakai.")
    try:
        await game.start()
    except LoginRequired as exc:
        log.error("%s", exc)
    log.info("Sumber data AM4: %s", game.source())


async def run_command(coro) -> str | Reply:
    try:
        return await coro
    except UserError as exc:
        return f"⚠️ {exc}"
    except LoginRequired:
        log.exception("Login AM4 gagal")
        return "❌ Bot tidak bisa login ke game saat ini. Coba lagi nanti."
    except Exception:  # noqa: BLE001
        log.exception("Error command")
        return "❌ Terjadi error. Coba lagi atau hubungi pemilik bot."


# =====================================================================
# Discord
# =====================================================================

CHANNELS_FILE = ROOT / "discord_channels.json"


def load_channels() -> dict[str, list[int]]:
    try:
        return {k: [int(x) for x in v] for k, v in json.loads(CHANNELS_FILE.read_text("utf-8")).items()}
    except FileNotFoundError:
        return {}
    except Exception:  # noqa: BLE001
        log.exception("Gagal membaca %s", CHANNELS_FILE.name)
        return {}


def save_channels() -> None:
    CHANNELS_FILE.write_text(json.dumps(allowed_channels, indent=2), "utf-8")


allowed_channels = load_channels()   # guild_id -> daftar channel yang diizinkan
ADMIN_COMMANDS = {"setchannel", "unsetchannel"}


class GuardedTree(app_commands.CommandTree):
    """Tolak command di luar channel yang sudah diatur (kalau server sudah mengatur channel)."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id is None or interaction.type == discord.InteractionType.autocomplete:
            return True
        if interaction.command and interaction.command.name in ADMIN_COMMANDS:
            return True
        allowed = allowed_channels.get(str(interaction.guild_id))
        if not allowed:
            return True
        ch = interaction.channel
        ids = {interaction.channel_id, getattr(ch, "parent_id", None)}   # thread ikut channel induknya
        if ids & set(allowed):
            return True
        where = ", ".join(f"<#{c}>" for c in allowed)
        await interaction.response.send_message(f"🚫 Bot ini hanya bisa dipakai di {where}.", ephemeral=True)
        return False


intents = discord.Intents.default()
client = discord.Client(intents=intents)
tree = GuardedTree(client)

MODE_CHOICES = [app_commands.Choice(name="Easy", value="easy"),
                app_commands.Choice(name="Realism", value="realism")]


def d_settings(mode, reputasi, berangkat, fuel, co2, ci=None, pesawat_dimiliki=None) -> Settings:
    s = default_settings()
    if mode:
        s.mode = mode.value
    if reputasi is not None:
        s.reputation = reputasi
    if berangkat is not None:
        s.max_departures = berangkat
    if fuel is not None:
        s.fuel_price = fuel
    if co2 is not None:
        s.co2_price = co2
    if ci is not None:
        s.ci = ci
    if pesawat_dimiliki is not None:
        s.planes_owned = pesawat_dimiliki
    return s


async def ac_aircraft(_: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    return [app_commands.Choice(name=f"{m[0].name} ({gamedata.TYPE_NAMES[m[0].type]}, "
                                     f"{m[0].range:,} km)"[:100], value=m[0].shortname)
            for m in gamedata.search_models(current, 25)]


async def ac_airport(_: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    return [app_commands.Choice(name=a.label[:100], value=a.icao or a.iata)
            for a in gamedata.search_airports(current, 25)]


async def d_reply(interaction: discord.Interaction, coro_factory) -> None:
    await interaction.response.defer(thinking=True, ephemeral=True)

    async def notify(msg: str) -> None:
        await interaction.followup.send(html_to_md(msg), ephemeral=True)

    res = await run_command(coro_factory(notify))
    reply = res if isinstance(res, Reply) else Reply(res)
    if reply.items:
        pages = [html_to_md(p) for p in paginate(reply, 1850)]
        view = Pager(pages, interaction.user.id, reply.filename, reply.data)
        view.message = await interaction.followup.send(pages[0], view=view, wait=True, ephemeral=True)
        return
    for part in chunks(html_to_md(reply.text), 1900):
        await interaction.followup.send(part, ephemeral=True)


class Pager(discord.ui.View):
    """Tombol halaman ⏮ ◀ ▶ ⏭ + CSV untuk hasil panjang."""

    def __init__(self, pages: list[str], owner_id: int, filename: str | None, data: bytes | None):
        # Pesan ephemeral hanya bisa diedit selama token interaksi berlaku (15 menit)
        super().__init__(timeout=840)
        self.pages, self.owner_id, self.page = pages, owner_id, 0
        self.filename, self.data = filename, data
        self.message: discord.WebhookMessage | None = None
        if len(pages) <= 1:
            for b in (self.first, self.prev, self.counter, self.next, self.last):
                self.remove_item(b)
        if not data:
            self.remove_item(self.csv)
        self._sync()

    def _sync(self) -> None:
        n = len(self.pages)
        self.counter.label = f"{self.page + 1}/{n}"
        self.first.disabled = self.prev.disabled = self.page == 0
        self.next.disabled = self.last.disabled = self.page >= n - 1

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await interaction.response.send_message(
            "Tombol ini milik orang yang memanggil command. Jalankan command sendiri untuk melihat hasil Anda.",
            ephemeral=True)
        return False

    async def _go(self, interaction: discord.Interaction, page: int) -> None:
        self.page = max(0, min(len(self.pages) - 1, page))
        self._sync()
        await interaction.response.edit_message(content=self.pages[self.page], view=self)

    @discord.ui.button(emoji="⏮", style=discord.ButtonStyle.secondary)
    async def first(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self._go(interaction, 0)

    @discord.ui.button(emoji="◀", style=discord.ButtonStyle.primary)
    async def prev(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self._go(interaction, self.page - 1)

    @discord.ui.button(label="1/1", style=discord.ButtonStyle.secondary, disabled=True)
    async def counter(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        pass

    @discord.ui.button(emoji="▶", style=discord.ButtonStyle.primary)
    async def next(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self._go(interaction, self.page + 1)

    @discord.ui.button(emoji="⏭", style=discord.ButtonStyle.secondary)
    async def last(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self._go(interaction, len(self.pages) - 1)

    @discord.ui.button(label="CSV", emoji="📎", style=discord.ButtonStyle.success, row=1)
    async def csv(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.send_message(
            "Semua data dalam CSV (buka di Excel):",
            file=discord.File(io.BytesIO(self.data), filename=self.filename), ephemeral=True)

    async def on_timeout(self) -> None:
        if self.message:
            try:
                await self.message.edit(view=None)   # tombol hilang setelah 14 menit
            except discord.HTTPException:
                pass


COMMON_DESC = dict(mode="Easy atau Realism", reputasi="Reputasi maskapai (%)",
                   berangkat="Berapa kali Anda bisa memberangkatkan pesawat per hari",
                   fuel="Harga beli fuel ($/1000 lbs)", co2="Harga beli CO2 ($/1000)")


@tree.command(name="rute", description="Rute paling untung untuk sebuah pesawat dari hub Anda")
@app_commands.describe(pesawat="Nama pesawat", hub="Bandara hub (ICAO/IATA)",
                       jumlah="Jumlah rute per halaman (maks 20)",
                       armada="Jumlah pesawat ini yang mau dipasang di hub (dibagi ke rute sesuai sisa demand)",
                       ci="Cost index (0-200)", **COMMON_DESC)
@app_commands.autocomplete(pesawat=ac_aircraft, hub=ac_airport)
@app_commands.choices(mode=MODE_CHOICES)
async def d_rute(interaction: discord.Interaction, pesawat: str, hub: str,
                 mode: app_commands.Choice[str] | None = None,
                 reputasi: app_commands.Range[float, 1, 100] | None = None,
                 berangkat: app_commands.Range[int, 1, 24] | None = None,
                 fuel: app_commands.Range[float, 0, 3000] | None = None,
                 co2: app_commands.Range[float, 0, 200] | None = None,
                 ci: app_commands.Range[int, 0, 200] | None = None,
                 jumlah: app_commands.Range[int, 1, 20] = 5,
                 armada: app_commands.Range[int, 1, 1000] | None = None) -> None:
    s = d_settings(mode, reputasi, berangkat, fuel, co2, ci)
    await d_reply(interaction, lambda n: cmds.rute(pesawat, hub, s, jumlah, n, armada))


@tree.command(name="beli", description="Pesawat terbaik untuk dibeli dari hub Anda")
@app_commands.describe(hub="Bandara hub (ICAO/IATA)", budget="Budget maksimal ($)",
                       urut="Urutkan berdasarkan untung/hari atau balik modal tercepat", **COMMON_DESC)
@app_commands.autocomplete(hub=ac_airport)
@app_commands.choices(mode=MODE_CHOICES, urut=[app_commands.Choice(name="Untung/hari", value="untung"),
                                               app_commands.Choice(name="Balik modal (ROI)", value="roi")])
async def d_beli(interaction: discord.Interaction, hub: str, budget: float | None = None,
                 urut: app_commands.Choice[str] | None = None,
                 mode: app_commands.Choice[str] | None = None,
                 reputasi: app_commands.Range[float, 1, 100] | None = None,
                 berangkat: app_commands.Range[int, 1, 24] | None = None,
                 fuel: app_commands.Range[float, 0, 3000] | None = None,
                 co2: app_commands.Range[float, 0, 200] | None = None) -> None:
    s = d_settings(mode, reputasi, berangkat, fuel, co2)
    await d_reply(interaction, lambda n: cmds.beli(hub, budget, s, urut.value if urut else "untung", 10, n))


@tree.command(name="hub", description="Rekomendasi bandara untuk hub baru")
@app_commands.describe(negara="Filter negara (mis. Indonesia)", benua="Filter benua (mis. Asia)",
                       budget="Budget maksimal ($)", pesawat="Pesawat yang akan dipakai (cek landasan di Realism)",
                       pesawat_dimiliki="Jumlah pesawat yang pernah Anda beli (memengaruhi biaya hub)",
                       mode="Easy atau Realism")
@app_commands.autocomplete(pesawat=ac_aircraft)
@app_commands.choices(mode=MODE_CHOICES)
async def d_hub(interaction: discord.Interaction, negara: str | None = None, benua: str | None = None,
                budget: float | None = None, pesawat: str | None = None,
                pesawat_dimiliki: app_commands.Range[int, 0, 100000] | None = None,
                mode: app_commands.Choice[str] | None = None) -> None:
    s = d_settings(mode, None, None, None, None, pesawat_dimiliki=pesawat_dimiliki)
    await d_reply(interaction, lambda n: cmds.hub(s, negara, benua, budget, pesawat))


@tree.command(name="cek", description="Audit rute: bandingkan konfigurasi & harga Anda dengan yang optimal")
@app_commands.describe(asal="Bandara asal", tujuan="Bandara tujuan", pesawat="Pesawat di rute ini",
                       kursi_y="Kursi Y sekarang", kursi_j="Kursi J sekarang", kursi_f="Kursi F sekarang",
                       harga_y="Harga Y sekarang", harga_j="Harga J sekarang", harga_f="Harga F sekarang",
                       terbang="Berapa kali terbang per hari", **COMMON_DESC)
@app_commands.autocomplete(asal=ac_airport, tujuan=ac_airport, pesawat=ac_aircraft)
@app_commands.choices(mode=MODE_CHOICES)
async def d_cek(interaction: discord.Interaction, asal: str, tujuan: str, pesawat: str,
                kursi_y: int | None = None, kursi_j: int | None = None, kursi_f: int | None = None,
                harga_y: int | None = None, harga_j: int | None = None, harga_f: int | None = None,
                terbang: app_commands.Range[int, 1, 24] | None = None,
                mode: app_commands.Choice[str] | None = None,
                reputasi: app_commands.Range[float, 1, 100] | None = None,
                berangkat: app_commands.Range[int, 1, 24] | None = None,
                fuel: app_commands.Range[float, 0, 3000] | None = None,
                co2: app_commands.Range[float, 0, 200] | None = None) -> None:
    s = d_settings(mode, reputasi, berangkat, fuel, co2)
    seats = ({"y": kursi_y or 0, "j": kursi_j or 0, "f": kursi_f or 0}
             if any(v is not None for v in (kursi_y, kursi_j, kursi_f)) else None)
    prices = ({"y": harga_y, "j": harga_j, "f": harga_f}
              if all(v is not None for v in (harga_y, harga_j, harga_f)) else None)
    await d_reply(interaction, lambda n: cmds.cek(asal, tujuan, pesawat, s, seats, prices, terbang))


@tree.command(name="catering", description="Rekomendasi catering untuk hub Anda")
@app_commands.describe(penumpang_per_hari="Perkiraan penumpang berangkat dari hub per hari",
                       hub="Bandara hub (opsional)", tingkat_beli="% penumpang yang membeli makanan (default 100)")
@app_commands.autocomplete(hub=ac_airport)
async def d_catering(interaction: discord.Interaction, penumpang_per_hari: app_commands.Range[int, 1, 10**8],
                     hub: str | None = None, tingkat_beli: app_commands.Range[float, 1, 100] = 100.0) -> None:
    await d_reply(interaction, lambda n: cmds.catering(penumpang_per_hari, tingkat_beli / 100, hub))


@tree.command(name="pesawat", description="Spesifikasi pesawat dan pilihan mesin")
@app_commands.describe(nama="Nama pesawat", mode="Easy atau Realism")
@app_commands.autocomplete(nama=ac_aircraft)
@app_commands.choices(mode=MODE_CHOICES)
async def d_pesawat(interaction: discord.Interaction, nama: str,
                    mode: app_commands.Choice[str] | None = None) -> None:
    s = d_settings(mode, None, None, None, None)
    await d_reply(interaction, lambda n: cmds.pesawat(nama, s))


@tree.command(name="setchannel", description="Batasi bot hanya di channel ini (atau channel yang dipilih)")
@app_commands.describe(channel="Channel yang diizinkan (kosong = channel ini)")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
async def d_setchannel(interaction: discord.Interaction,
                       channel: discord.TextChannel | None = None) -> None:
    target = channel.id if channel else interaction.channel_id
    lst = allowed_channels.setdefault(str(interaction.guild_id), [])
    if target not in lst:
        lst.append(target)
        save_channels()
    where = ", ".join(f"<#{c}>" for c in lst)
    await interaction.response.send_message(
        f"✅ Bot sekarang hanya menjawab di: {where}\nTambah channel lain dengan /setchannel lagi, "
        "hapus dengan /unsetchannel.", ephemeral=True)


@tree.command(name="unsetchannel", description="Hapus batasan channel bot")
@app_commands.describe(channel="Channel yang dihapus dari daftar (kosong = hapus semua batasan)")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
async def d_unsetchannel(interaction: discord.Interaction,
                         channel: discord.TextChannel | None = None) -> None:
    key = str(interaction.guild_id)
    lst = allowed_channels.get(key, [])
    if channel:
        if channel.id in lst:
            lst.remove(channel.id)
    else:
        lst.clear()
    if not lst:
        allowed_channels.pop(key, None)
        msg = "✅ Batasan dihapus. Bot bisa dipakai di semua channel."
    else:
        msg = "✅ Bot sekarang hanya menjawab di: " + ", ".join(f"<#{c}>" for c in lst)
    save_channels()
    await interaction.response.send_message(msg, ephemeral=True)


@tree.command(name="bantuan", description="Daftar command AM4 Strategy Bot")
async def d_help(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(html_to_md(HELP), ephemeral=True)


@tree.command(name="ping", description="Cek status bot")
async def d_ping(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(
        f"🏓 **Pong!** Bot online.\n\n"
        f"**Latency:** {round(client.latency * 1000)} ms\n"
        f"**Uptime:** {uptime()}", ephemeral=True)


@client.event
async def setup_hook() -> None:
    await start_game()
    guild_id = os.getenv("GUILD_ID", "").strip()
    if guild_id:
        guild = discord.Object(id=int(guild_id))
        tree.copy_global_to(guild=guild)
        await tree.sync(guild=guild)
    else:
        await tree.sync()
    if os.getenv("TELEGRAM_BOT_TOKEN", "").strip():
        client.telegram_task = asyncio.create_task(telegram_poll())


@client.event
async def on_ready() -> None:
    log.info("Discord online sebagai %s (%d server)", client.user, len(client.guilds))


# =====================================================================
# Telegram
# =====================================================================

TG_API = "https://api.telegram.org/bot{token}/{method}"
TG_PAGES: OrderedDict[str, dict] = OrderedDict()   # hasil berhalaman yang masih bisa dibuka
TG_PAGES_MAX = 300
TG_COMMANDS = [
    ("rute", "Rute terbaik: /rute a388 WIII armada=10"), ("beli", "Pesawat terbaik dibeli: /beli WIII 50000000"),
    ("hub", "Rekomendasi hub: /hub Indonesia"), ("cek", "Audit rute: /cek WIII ZJHK b721 y=96 j=4 f=9"),
    ("catering", "Catering: /catering 5000 WIII"), ("pesawat", "Spesifikasi: /pesawat b744"),
    ("ping", "Status bot"), ("help", "Daftar command"),
]
SETTING_KEYS = {"mode": "mode", "rep": "reputation", "reputasi": "reputation", "fuel": "fuel_price",
                "co2": "co2_price", "berangkat": "max_departures", "ci": "ci",
                "pesawat_dimiliki": "planes_owned", "dimiliki": "planes_owned"}


def tg_parse(args: list[str]) -> tuple[list[str], dict[str, str], Settings]:
    """Pisahkan argumen posisi, opsi kunci=nilai, dan pengaturan."""
    pos, opts, s = [], {}, default_settings()
    for a in args:
        if "=" in a:
            k, v = a.split("=", 1)
            opts[k.lower()] = v
        else:
            pos.append(a)
    for k, attr in SETTING_KEYS.items():
        if k in opts:
            v = opts[k]
            try:
                if attr == "mode":
                    if v.lower() not in (engine.EASY, engine.REALISM):
                        raise UserError("mode harus easy atau realism")
                    s.mode = v.lower()
                elif attr in ("max_departures", "ci", "planes_owned"):
                    setattr(s, attr, int(v))
                else:
                    setattr(s, attr, float(v))
            except ValueError:
                raise UserError(f"Nilai '{html.escape(k)}={html.escape(v)}' tidak valid.") from None
    s.max_departures = max(1, min(24, s.max_departures))
    s.ci = max(0, min(200, s.ci))
    return pos, opts, s


def parse_money(v: str) -> float:
    """'50000000', '50.000.000', '50,000,000', '50m', '1.5m', '50jt', '500k', '2b'."""
    v = v.lower().replace("$", "").strip()
    mult = 1
    for suffix, m in (("jt", 1e6), ("rb", 1e3), ("m", 1e6), ("k", 1e3), ("b", 1e9)):
        if v.endswith(suffix):
            mult, v = m, v[: -len(suffix)]
            break
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", v):
        v = re.sub(r"[.,]", "", v)        # pemisah ribuan
    else:
        v = v.replace(",", ".")
    try:
        return float(v) * mult
    except ValueError:
        raise UserError(f"Budget '{html.escape(v)}' tidak valid. Contoh: 50000000, 50m, 50jt.") from None


def to_int(v: str, name: str) -> int:
    try:
        return int(str(v).replace(".", "").replace(",", ""))
    except ValueError:
        raise UserError(f"Nilai '{html.escape(name)}={html.escape(str(v))}' harus angka.") from None


def to_float(v: str, name: str) -> float:
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        raise UserError(f"Nilai '{html.escape(name)}' harus angka, bukan '{html.escape(str(v))}'.") from None


async def tg_handle(cmd: str, args: list[str], notify) -> str:
    pos, opts, s = tg_parse(args)
    if cmd in ("start", "help", "bantuan"):
        return HELP
    if cmd == "ping":
        return f"🏓 <b>Pong!</b> Bot online.\n\n<b>Uptime:</b> {uptime()}"
    if cmd == "rute":
        if len(pos) < 2:
            raise UserError("Format: <code>/rute &lt;pesawat&gt; &lt;hub&gt;</code>, mis. <code>/rute a388 WIII</code>")
        fleet = to_int(opts["armada"], "armada") if "armada" in opts else None
        return await cmds.rute(pos[0], pos[1], s, max(1, to_int(opts.get("jumlah", 5), "jumlah")),
                               notify, fleet)
    if cmd == "beli":
        if not pos:
            raise UserError("Format: <code>/beli &lt;hub&gt; [budget]</code>, mis. <code>/beli WIII 50m</code>")
        budget = parse_money(pos[1]) if len(pos) > 1 else None
        return await cmds.beli(pos[0], budget, s, opts.get("urut", "untung"), 10, notify)
    if cmd == "hub":
        budget = parse_money(opts["budget"]) if "budget" in opts else None
        return await cmds.hub(s, " ".join(pos) or opts.get("negara"), opts.get("benua"), budget,
                              opts.get("pesawat"))
    if cmd == "cek":
        if len(pos) < 3:
            raise UserError("Format: <code>/cek &lt;asal&gt; &lt;tujuan&gt; &lt;pesawat&gt; [y= j= f=] "
                            "[hy= hj= hf=] [terbang=]</code>")
        seats = ({c: to_int(opts.get(c, 0), c) for c in "yjf"} if any(c in opts for c in "yjf") else None)
        prices = ({c: to_int(opts[f"h{c}"], f"h{c}") for c in "yjf"}
                  if all(f"h{c}" in opts for c in "yjf") else None)
        flights = max(1, min(24, to_int(opts["terbang"], "terbang"))) if "terbang" in opts else None
        return await cmds.cek(pos[0], pos[1], pos[2], s, seats, prices, flights)
    if cmd == "catering":
        if not pos:
            raise UserError("Format: <code>/catering &lt;penumpang/hari&gt; [hub]</code>")
        rate = max(1.0, min(100.0, to_float(opts.get("beli", 100), "beli"))) / 100
        return await cmds.catering(to_int(pos[0], "penumpang"), rate, pos[1] if len(pos) > 1 else None)
    if cmd == "pesawat":
        if not pos:
            raise UserError("Format: <code>/pesawat &lt;nama&gt;</code>")
        return await cmds.pesawat(" ".join(pos), s)
    return "Command tidak dikenal. Ketik /help."


async def telegram_poll() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    offset = 0

    async def call(session, method, payload=None, timeout=20):
        async with session.post(TG_API.format(token=token, method=method), json=payload or {},
                                timeout=aiohttp.ClientTimeout(total=timeout)) as r:
            return await r.json(content_type=None)

    async def send(session, chat_id, text):
        for part in chunks(text, 3900):
            data = await call(session, "sendMessage", {"chat_id": chat_id, "text": part,
                                                       "parse_mode": "HTML",
                                                       "disable_web_page_preview": True})
            if not data.get("ok"):
                log.warning("Telegram menolak: %s", data.get("description"))

    async def send_file(session, chat_id, filename, data):
        form = aiohttp.FormData()
        form.add_field("chat_id", str(chat_id))
        form.add_field("document", data, filename=filename, content_type="text/csv")
        async with session.post(TG_API.format(token=token, method="sendDocument"), data=form,
                                timeout=aiohttp.ClientTimeout(total=60)) as r:
            res = await r.json(content_type=None)
        if not res.get("ok"):
            log.warning("Telegram menolak file: %s", res.get("description"))

    def keyboard(key: str, page: int, n: int, has_csv: bool) -> dict:
        def b(text, data):
            return {"text": text, "callback_data": data}
        rows = []
        if n > 1:
            rows.append([b("⏮", f"p:{key}:0"), b("◀", f"p:{key}:{max(0, page - 1)}"),
                         b(f"{page + 1}/{n}", "noop"),
                         b("▶", f"p:{key}:{min(n - 1, page + 1)}"), b("⏭", f"p:{key}:{n - 1}")])
        if has_csv:
            rows.append([b("📎 CSV", f"c:{key}")])
        return {"inline_keyboard": rows}

    async def handle(session, chat_id, user_id, cmd, args):
        async def notify(msg):
            await send(session, chat_id, msg)
        res = await run_command(tg_handle(cmd, args, notify))
        reply = res if isinstance(res, Reply) else Reply(res)
        if not reply.items:
            await send(session, chat_id, reply.text)
            return
        pages = paginate(reply, 3900)
        key = secrets.token_hex(4)
        TG_PAGES[key] = {"pages": pages, "user": user_id, "filename": reply.filename,
                         "data": reply.data, "ts": time.time()}
        while len(TG_PAGES) > TG_PAGES_MAX:
            TG_PAGES.popitem(last=False)
        res = await call(session, "sendMessage", {
            "chat_id": chat_id, "text": pages[0], "parse_mode": "HTML", "disable_web_page_preview": True,
            "reply_markup": keyboard(key, 0, len(pages), bool(reply.data))})
        if not res.get("ok"):
            log.warning("Telegram menolak: %s", res.get("description"))

    async def on_button(session, cq):
        data, cq_id = cq.get("data") or "", cq["id"]
        msg = cq.get("message") or {}
        parts = data.split(":")
        entry = TG_PAGES.get(parts[1]) if len(parts) > 1 else None
        if data == "noop":
            await call(session, "answerCallbackQuery", {"callback_query_id": cq_id})
            return
        if not entry:
            await call(session, "answerCallbackQuery", {"callback_query_id": cq_id, "show_alert": True,
                                                        "text": "Hasil ini sudah kedaluwarsa. Jalankan command lagi."})
            return
        if cq["from"]["id"] != entry["user"]:
            await call(session, "answerCallbackQuery", {"callback_query_id": cq_id, "show_alert": True,
                                                        "text": "Tombol ini milik orang yang memanggil command."})
            return
        if parts[0] == "p":
            pages = entry["pages"]
            page = max(0, min(len(pages) - 1, int(parts[2])))
            await call(session, "editMessageText", {
                "chat_id": msg["chat"]["id"], "message_id": msg["message_id"], "text": pages[page],
                "parse_mode": "HTML", "disable_web_page_preview": True,
                "reply_markup": keyboard(parts[1], page, len(pages), bool(entry["data"]))})
            await call(session, "answerCallbackQuery", {"callback_query_id": cq_id})
        elif parts[0] == "c":
            await call(session, "answerCallbackQuery", {"callback_query_id": cq_id, "text": "Mengirim CSV..."})
            await send_file(session, msg["chat"]["id"], entry["filename"], entry["data"])

    async with aiohttp.ClientSession() as session:
        me = await call(session, "getMe")
        if not me.get("ok"):
            log.error("TELEGRAM_BOT_TOKEN ditolak: %s", me.get("description"))
            return
        await call(session, "setMyCommands",
                   {"commands": [{"command": c, "description": d} for c, d in TG_COMMANDS]})
        old = await call(session, "getUpdates", {"offset": -1})
        if old.get("result"):
            offset = old["result"][-1]["update_id"] + 1
        log.info("Telegram @%s siap.", me["result"]["username"])
        tasks: set[asyncio.Task] = set()
        while True:
            try:
                data = await call(session, "getUpdates", {"offset": offset, "timeout": 50,
                                                          "allowed_updates": ["message", "callback_query"]},
                                  timeout=65)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("Polling Telegram error: %s", exc)
                await asyncio.sleep(10)
                continue
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                if "callback_query" in upd:
                    t = asyncio.create_task(on_button(session, upd["callback_query"]))
                    tasks.add(t)
                    t.add_done_callback(tasks.discard)
                    continue
                msg = upd.get("message") or {}
                text = (msg.get("text") or "").strip()
                if not text.startswith("/"):
                    continue
                parts = text.split()
                cmd = re.sub(r"@.*$", "", parts[0][1:]).lower()
                # Jalankan paralel supaya command lama (scan hub) tidak menahan yang lain
                user_id = (msg.get("from") or {}).get("id")
                t = asyncio.create_task(handle(session, msg["chat"]["id"], user_id, cmd, parts[1:]))
                tasks.add(t)
                t.add_done_callback(tasks.discard)


# =====================================================================

async def main() -> None:
    token = os.getenv("DISCORD_TOKEN", "").strip()
    try:
        if token:
            await client.start(token)
        elif os.getenv("TELEGRAM_BOT_TOKEN", "").strip():
            # Mode Telegram saja
            await start_game()
            await telegram_poll()
        else:
            raise SystemExit("Isi DISCORD_TOKEN dan/atau TELEGRAM_BOT_TOKEN di file .env")
    finally:
        await game.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
