#!/usr/bin/env python3
"""
bot-craft-orders.py - Bot Discord de commandes d'artisanat pour WoW Forever.

Fonctionnement
  * Une tâche de fond télécharge les tables DB2 (CSV) depuis wago.tools quand un
    nouveau build Forever apparaît, puis alimente une base SQLite locale.
  * /craft : l'utilisateur choisit le métier, puis cherche l'objet craftable
    (autocomplétion filtrée sur le métier) -> un message de commande avec des
    boutons (Je m'en occupe / Livrée / Annuler) est posté dans le channel.
  * /craft-refresh : force la mise à jour de la base (permission "Gérer le serveur").

Variables d'environnement
  DISCORD_TOKEN      (obligatoire) token du bot
  GUILD_ID           (optionnel) ID du serveur : synchro instantanée des commandes
  ORDER_CHANNEL_ID   (optionnel) channel où poster les commandes (sinon channel courant)
  DATA_DIR           dossier de données (défaut /data) -> monter un volume Docker
  REFRESH_HOURS      fréquence de vérification du build (défaut 6)
  BUILD_PREFIX       préfixe des builds Forever (défaut 1.60.)
  WAGO_PRODUCTS      produits wago.tools à surveiller (défaut wowf,wow_classic_beta)
  WAGO_LOCALE        locale des CSV (défaut frFR)
  KEEP_CLOSED_DAYS   purge des commandes livrées/annulées après N jours (défaut 7)
  CREATE_THREAD      1 = crée un thread de discussion par commande (défaut 1)
  ARCHIVE_DONE_DAYS  archive les commandes livrées après N jours (défaut 2)

Mode ligne de commande (sans Discord), utile pour valider l'import :
  python bot-craft-orders.py --import-only --force
  python bot-craft-orders.py --list-skills
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

import discord
import requests
from discord import app_commands
from discord.ext import commands, tasks

log = logging.getLogger("craft-bot")

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "")
GUILD_ID = int(os.getenv("GUILD_ID", "0") or 0)
ORDER_CHANNEL_ID = int(os.getenv("ORDER_CHANNEL_ID", "0") or 0)
DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
DB_PATH = DATA_DIR / "craft.db"
CACHE_DIR = DATA_DIR / "cache"
REFRESH_HOURS = float(os.getenv("REFRESH_HOURS", "6"))
KEEP_CLOSED_DAYS = int(os.getenv("KEEP_CLOSED_DAYS", "7"))
CREATE_THREAD = os.getenv("CREATE_THREAD", "1") == "1"
ARCHIVE_DONE_DAYS = int(os.getenv("ARCHIVE_DONE_DAYS", "2"))

WAGO_API = "https://wago.tools/api/builds"
WAGO_CSV = "https://wago.tools/db2/{table}/csv"
BUILD_PREFIX = os.getenv("BUILD_PREFIX", "1.60.")
WAGO_LOCALE = os.getenv("WAGO_LOCALE", "frFR")
PRODUCTS = [p.strip() for p in os.getenv("WAGO_PRODUCTS", "wowf,wow_classic_beta").split(",") if p.strip()]
HTTP_HEADERS = {"User-Agent": "forever-craft-bot/1.0 (bot Discord perso)"}

TABLES = ["SkillLine", "SkillLineAbility", "SpellName", "SpellEffect", "SpellReagents", "ItemSparse"]

# ID SkillLine -> libellé affiché. IDs issus de Classic : à vérifier avec
#   python bot-craft-orders.py --list-skills
# Un ID absent de SkillLine déclenche un avertissement dans les logs.
PROFESSIONS: dict[int, str] = {
    171: "Alchimie",
    164: "Forge",
    333: "Enchantement",
    202: "Ingénierie",
    165: "Travail du cuir",
    197: "Couture",
    185: "Cuisine",
    129: "Secourisme",
    186: "Fonte (Minage)",
    40: "Poisons",
}

# Effets de sort (SPELL_EFFECT_*) qui définissent une "recette"
CREATE_ITEM_EFFECTS = {24, 157}  # CREATE_ITEM, CREATE_ITEM_2
ENCHANT_EFFECTS = {53, 54}       # ENCHANT_ITEM, ENCHANT_ITEM_TEMPORARY


# --------------------------------------------------------------------------- #
# Utilitaires
# --------------------------------------------------------------------------- #
def norm(text: str) -> str:
    """Minuscule + suppression des accents, pour la recherche."""
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower().strip()


def to_int(value: object) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def _like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# --------------------------------------------------------------------------- #
# Base de données
# --------------------------------------------------------------------------- #
@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with db() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS recipes (
                spell_id  INTEGER PRIMARY KEY,
                skill_id  INTEGER NOT NULL,
                name      TEXT NOT NULL,
                name_norm TEXT NOT NULL,
                item_id   INTEGER,
                reagents  TEXT NOT NULL DEFAULT '[]'
            );
            CREATE INDEX IF NOT EXISTS idx_recipes_skill ON recipes (skill_id, name_norm);
            CREATE TABLE IF NOT EXISTS orders (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id     INTEGER,
                channel_id   INTEGER,
                message_id   INTEGER UNIQUE,
                requester_id INTEGER NOT NULL,
                crafter_id   INTEGER,
                skill_id     INTEGER NOT NULL,
                spell_id     INTEGER NOT NULL,
                qty          INTEGER NOT NULL DEFAULT 1,
                comment      TEXT,
                status       TEXT NOT NULL DEFAULT 'OPEN',
                created_at   INTEGER NOT NULL,
                updated_at   INTEGER NOT NULL
            );
            """
        )


def meta_get(con: sqlite3.Connection, key: str) -> Optional[str]:
    row = con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def meta_set(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def search_recipes(skill_id: int, query: str, limit: int = 25) -> list[tuple[int, str]]:
    tokens = [t for t in norm(query).split() if t]
    sql = "SELECT spell_id, name FROM recipes WHERE skill_id = ?"
    params: list[object] = [skill_id]
    for token in tokens:
        sql += " AND name_norm LIKE ? ESCAPE '\\'"
        params.append(f"%{_like(token)}%")
    first = _like(tokens[0]) if tokens else ""
    sql += " ORDER BY (name_norm LIKE ? ESCAPE '\\') DESC, name_norm LIMIT ?"
    params += [f"{first}%", limit]
    with db() as con:
        return [(r["spell_id"], r["name"]) for r in con.execute(sql, params)]


# --------------------------------------------------------------------------- #
# Import wago.tools -> SQLite
# --------------------------------------------------------------------------- #
def _version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in version.split(".") if x.isdigit())


def find_latest_build() -> tuple[str, str]:
    """Plus haut build BUILD_PREFIX* parmi les produits surveillés -> (version, produit)."""
    data = requests.get(WAGO_API, headers=HTTP_HEADERS, timeout=60).json()
    if isinstance(data, dict):
        entries = [b for lst in data.values() if isinstance(lst, list) for b in lst]
    else:
        entries = list(data)
    candidates = [
        (str(b["version"]), b["product"])
        for b in entries
        if b.get("product") in PRODUCTS and str(b.get("version", "")).startswith(BUILD_PREFIX)
    ]
    if not candidates:
        raise RuntimeError(f"Aucun build {BUILD_PREFIX}* trouvé pour les produits {PRODUCTS}")
    return max(candidates, key=lambda c: (_version_tuple(c[0]), -PRODUCTS.index(c[1])))


def download_table(table: str, build: str, product: str) -> Path:
    """Télécharge une table DB2 en privilégiant la locale configurée (frFR)."""
    dest = CACHE_DIR / build / WAGO_LOCALE / f"{table}.csv"
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    last_error: Exception | None = None

    # On tente d'abord la locale explicitement, puis sans locale si Wago ne la supporte pas.
    attempts = (
        {"build": build, "product": product, "locale": WAGO_LOCALE},
        {"build": build, "locale": WAGO_LOCALE},
        {"build": build, "product": product},
        {"build": build},
    )
    for params in attempts:
        try:
            with requests.get(
                WAGO_CSV.format(table=table), params=params, headers=HTTP_HEADERS,
                stream=True, timeout=180,
            ) as resp:
                resp.raise_for_status()
                with tmp.open("wb") as fh:
                    for chunk in resp.iter_content(1 << 16):
                        if chunk:
                            fh.write(chunk)
            with tmp.open("rb") as fh:
                head = fh.read(512).lstrip()
            if not head or head.startswith(b"<") or b"," not in head.splitlines()[0]:
                raise RuntimeError("réponse non-CSV")
            tmp.replace(dest)
            log.info("Téléchargé %s (%s, locale %s)", table, build, WAGO_LOCALE)
            return dest
        except (requests.RequestException, RuntimeError) as exc:
            last_error = exc
            log.warning("Téléchargement %s avec %s échoué : %s", table, params, exc)
    raise RuntimeError(f"Téléchargement de {table} impossible : {last_error}")


def iter_csv(path: Path, wanted: dict[str, tuple[str, ...]]) -> Iterator[dict[str, str]]:
    """Lit un CSV en ne gardant que les colonnes voulues (noms candidats, insensible à la casse)."""
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        raw_header = next(reader, None)
        if raw_header is None:
            raise RuntimeError(f"{path.name} est vide")
        header = [h.strip().lower() for h in raw_header]
        index: dict[str, int] = {}
        for key, candidates in wanted.items():
            for cand in candidates:
                if cand.lower() in header:
                    index[key] = header.index(cand.lower())
                    break
            else:
                raise RuntimeError(
                    f"{path.name} : colonne '{key}' introuvable (cherché : {candidates}). "
                    f"Colonnes disponibles : {header}"
                )
        for row in reader:
            yield {k: (row[i] if i < len(row) else "") for k, i in index.items()}


def iter_reagents(path: Path) -> Iterator[tuple[int, list[tuple[int, int]]]]:
    """SpellReagents : colonnes Reagent_0..N et ReagentCount_0..N."""
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        raw_header = next(reader, None)
        if raw_header is None:
            raise RuntimeError(f"{path.name} est vide")
        header = [h.strip().lower() for h in raw_header]
        if "spellid" not in header:
            raise RuntimeError(f"{path.name} : colonne SpellID introuvable. Colonnes : {header}")
        spell_idx = header.index("spellid")
        items: dict[int, int] = {}
        counts: dict[int, int] = {}
        for i, name in enumerate(header):
            m = re.fullmatch(r"reagent[_\[]*(\d+)\]?", name)
            if m:
                items[int(m.group(1))] = i
            m = re.fullmatch(r"reagentcount[_\[]*(\d+)\]?", name)
            if m:
                counts[int(m.group(1))] = i
        if not items or not counts:
            raise RuntimeError(f"{path.name} : colonnes Reagent_N / ReagentCount_N introuvables. Colonnes : {header}")
        for row in reader:
            if len(row) <= spell_idx:
                continue
            pairs = []
            for n, i_item in items.items():
                item = to_int(row[i_item]) if i_item < len(row) else 0
                count = to_int(row[counts[n]]) if n in counts and counts[n] < len(row) else 0
                if item > 0 and count > 0:
                    pairs.append((item, count))
            yield to_int(row[spell_idx]), pairs


def build_recipes(build_dir: Path) -> list[tuple]:
    # 1. Vérification des métiers configurés (non bloquant)
    try:
        known = {
            to_int(r["id"]): r["name"]
            for r in iter_csv(build_dir / "SkillLine.csv", {"id": ("id",), "name": ("displayname_lang_frfr", "displayname_lang", "displayname")})
        }
        for skill_id, label in PROFESSIONS.items():
            if skill_id not in known:
                log.warning("SkillLine %s (%s) absent de ce build", skill_id, label)
    except RuntimeError as exc:
        log.warning("Vérification des SkillLine ignorée : %s", exc)

    # 2. Sorts rattachés aux métiers
    spell_skill: dict[int, int] = {}
    for row in iter_csv(build_dir / "SkillLineAbility.csv",
                        {"skill": ("skillline", "skilllineid"), "spell": ("spell", "spellid")}):
        skill, spell = to_int(row["skill"]), to_int(row["spell"])
        if skill in PROFESSIONS and spell:
            spell_skill.setdefault(spell, skill)

    # 3. Noms des sorts
    spell_name: dict[int, str] = {}
    for row in iter_csv(build_dir / "SpellName.csv", {"id": ("id",), "name": ("name_lang_frfr", "name_lang", "name")}):
        sid = to_int(row["id"])
        if sid in spell_skill:
            spell_name[sid] = row["name"]

    # 4. Effets : objet créé ou enchantement
    spell_item: dict[int, int] = {}
    recipe_spells: set[int] = set()
    for row in iter_csv(build_dir / "SpellEffect.csv",
                        {"spell": ("spellid",), "effect": ("effect",), "item": ("effectitemtype",)}):
        spell = to_int(row["spell"])
        if spell not in spell_skill:
            continue
        effect = to_int(row["effect"])
        if effect in CREATE_ITEM_EFFECTS:
            item = to_int(row["item"])
            if item:
                spell_item.setdefault(spell, item)
                recipe_spells.add(spell)
        elif effect in ENCHANT_EFFECTS:
            recipe_spells.add(spell)

    # 5. Composants
    reagents: dict[int, list[tuple[int, int]]] = {}
    for spell, pairs in iter_reagents(build_dir / "SpellReagents.csv"):
        if spell in recipe_spells and pairs:
            reagents.setdefault(spell, pairs)

    # 6. Noms des objets (créés + composants)
    needed = set(spell_item.values()) | {i for pairs in reagents.values() for i, _ in pairs}
    item_name: dict[int, str] = {}
    for row in iter_csv(build_dir / "ItemSparse.csv",
                        {"id": ("id",), "name": ("display_lang_frfr", "display_lang", "name_lang_frfr", "name_lang", "display")}):
        iid = to_int(row["id"])
        if iid in needed:
            item_name[iid] = row["name"]

    # 7. Assemblage
    out: list[tuple] = []
    for spell in recipe_spells:
        item = spell_item.get(spell, 0)
        name = item_name.get(item) or spell_name.get(spell, "")
        if not name:
            continue
        regs = [{"id": i, "name": item_name.get(i, f"#{i}"), "count": c} for i, c in reagents.get(spell, [])]
        out.append((spell, spell_skill[spell], name, norm(name), item or None,
                    json.dumps(regs, ensure_ascii=False)))
    return out


_refresh_lock = threading.Lock()


def refresh_data(force: bool = False) -> str:
    """Vérifie le dernier build ; réimporte seulement s'il a changé (ou si force)."""
    with _refresh_lock:
        build, product = find_latest_build()
        with db() as con:
            current = meta_get(con, "build")
        if current == build and not force:
            return f"Base déjà à jour (build {build})."
        for table in TABLES:
            download_table(table, build, product)
        recipes = build_recipes(CACHE_DIR / build / WAGO_LOCALE)
        if not recipes:
            raise RuntimeError("Aucune recette trouvée : base existante conservée (vérifier les IDs de métiers et les colonnes).")
        with db() as con:
            con.execute("DELETE FROM recipes")
            con.executemany(
                "INSERT INTO recipes (spell_id, skill_id, name, name_norm, item_id, reagents) VALUES (?,?,?,?,?,?)",
                recipes,
            )
            meta_set(con, "build", build)
            meta_set(con, "product", product)
            meta_set(con, "updated_at", str(int(time.time())))
        for old in CACHE_DIR.iterdir():
            if old.is_dir() and old.name != build:
                shutil.rmtree(old, ignore_errors=True)
        return f"Import terminé : {len(recipes)} recettes (build {build}, produit {product})."


# --------------------------------------------------------------------------- #
# Commandes (embed + boutons)
# --------------------------------------------------------------------------- #
STATUS = {
    "OPEN": ("🟢 Ouverte", discord.Color.green()),
    "TAKEN": ("🛠️ En cours", discord.Color.orange()),
    "DONE": ("✅ Livrée", discord.Color.blue()),
    "CANCELLED": ("❌ Annulée", discord.Color.dark_grey()),
    "ARCHIVED": ("📦 Archivée", discord.Color.dark_grey()),
}


def load_order(*, message_id: int | None = None, order_id: int | None = None):
    with db() as con:
        if message_id is not None:
            order = con.execute("SELECT * FROM orders WHERE message_id = ?", (message_id,)).fetchone()
        else:
            order = con.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        recipe = None
        if order:
            recipe = con.execute("SELECT * FROM recipes WHERE spell_id = ?", (order["spell_id"],)).fetchone()
    return order, recipe


def update_order(order_id: int, **fields: object) -> None:
    fields["updated_at"] = int(time.time())
    assignments = ", ".join(f"{k} = ?" for k in fields)  # clés fournies par le code uniquement
    with db() as con:
        con.execute(f"UPDATE orders SET {assignments} WHERE id = ?", [*fields.values(), order_id])


def build_embed(order: sqlite3.Row, recipe: sqlite3.Row | None) -> discord.Embed:
    label, color = STATUS[order["status"]]
    name = recipe["name"] if recipe else f"Recette #{order['spell_id']}"
    profession = PROFESSIONS.get(order["skill_id"], "?")
    embed = discord.Embed(title=f"{name} ×{order['qty']}", description=f"Métier : **{profession}**", color=color)
    embed.add_field(name="Statut", value=label)
    embed.add_field(name="Demandeur", value=f"<@{order['requester_id']}>")
    if order["crafter_id"]:
        embed.add_field(name="Crafteur", value=f"<@{order['crafter_id']}>")

    regs = json.loads(recipe["reagents"] or "[]") if recipe else []
    if regs:
        text = "\n".join(f"{int(r['count']) * int(order['qty'])}× {r['name']}" for r in regs)
        embed.add_field(name="Composants nécessaires", value=text[:1024], inline=False)
    if order["comment"]:
        embed.add_field(name="Commentaire", value=order["comment"][:1024], inline=False)
    embed.set_footer(text=f"Commande #{order['id']}")
    return embed


async def refresh_order_message(order_id: int) -> None:
    order, recipe = load_order(order_id=order_id)
    if not order or not order["message_id"]:
        return
    channel = bot.get_channel(order["channel_id"]) or await bot.fetch_channel(order["channel_id"])
    message = await channel.fetch_message(order["message_id"])
    await message.edit(embed=build_embed(order, recipe), view=OrderView(order["status"]))

def is_staff(interaction: discord.Interaction) -> bool:
    user = interaction.user
    return isinstance(user, discord.Member) and user.guild_permissions.manage_messages


class OrderCommentModal(discord.ui.Modal):
    def __init__(self, order_id: int, current: str = "") -> None:
        super().__init__(title=f"Commentaire de la commande #{order_id}")
        self.order_id = order_id
        self.comment = discord.ui.TextInput(
            label="Commentaire", placeholder="Précisions, délai, consignes…",
            style=discord.TextStyle.paragraph, required=False, max_length=1000,
            default=current[:1000],
        )
        self.add_item(self.comment)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        order, _ = load_order(order_id=self.order_id)
        if not order:
            return await interaction.response.send_message("Commande introuvable.", ephemeral=True)
        if interaction.user.id != order["requester_id"] and not is_staff(interaction):
            return await interaction.response.send_message("Seul le demandeur ou un modérateur peut modifier cette commande.", ephemeral=True)
        if order["status"] in ("DONE", "CANCELLED"):
            return await interaction.response.send_message("Cette commande est clôturée.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        update_order(self.order_id, comment=(str(self.comment.value).strip()[:1000] or None))
        await refresh_order_message(self.order_id)
        await interaction.followup.send("Commentaire mis à jour.", ephemeral=True)


class OrderView(discord.ui.View):
    """Vue persistante : les boutons survivent aux redémarrages du bot."""

    def __init__(self, status: str = "OPEN") -> None:
        super().__init__(timeout=None)
        self.take_btn.disabled = status != "OPEN"
        self.done_btn.disabled = status != "TAKEN"
        self.cancel_btn.disabled = status in ("DONE", "CANCELLED")
        self.comment_btn.disabled = status in ("DONE", "CANCELLED")

    async def _refresh_message(self, interaction: discord.Interaction, order_id: int) -> sqlite3.Row:
        order, recipe = load_order(order_id=order_id)
        await interaction.response.edit_message(embed=build_embed(order, recipe), view=OrderView(order["status"]))
        return order

    async def _editable_order(self, interaction: discord.Interaction):
        order, recipe = load_order(message_id=interaction.message.id)
        if not order:
            await interaction.response.send_message("Commande introuvable.", ephemeral=True)
            return None, None
        if interaction.user.id != order["requester_id"] and not is_staff(interaction):
            await interaction.response.send_message("Seul le demandeur ou un modérateur peut modifier cette commande.", ephemeral=True)
            return None, None
        if order["status"] in ("DONE", "CANCELLED"):
            await interaction.response.send_message("Cette commande est clôturée.", ephemeral=True)
            return None, None
        return order, recipe

    @discord.ui.button(label="Je m'en occupe", style=discord.ButtonStyle.primary, custom_id="craft:take", row=0)
    async def take_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        order, _ = load_order(message_id=interaction.message.id)
        if not order:
            return await interaction.response.send_message("Commande introuvable.", ephemeral=True)
        if order["status"] != "OPEN":
            return await interaction.response.send_message("Cette commande est déjà prise.", ephemeral=True)
        update_order(order["id"], status="TAKEN", crafter_id=interaction.user.id)
        await self._refresh_message(interaction, order["id"])
        await interaction.followup.send(
            f"<@{order['requester_id']}> : {interaction.user.mention} s'occupe de ta commande #{order['id']}.",
            allowed_mentions=discord.AllowedMentions(users=True),
        )

    @discord.ui.button(label="Livrée", style=discord.ButtonStyle.success, custom_id="craft:done", row=0)
    async def done_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        order, _ = load_order(message_id=interaction.message.id)
        if not order:
            return await interaction.response.send_message("Commande introuvable.", ephemeral=True)
        if order["status"] != "TAKEN":
            return await interaction.response.send_message("Commande non en cours.", ephemeral=True)
        if interaction.user.id != order["crafter_id"] and not is_staff(interaction):
            return await interaction.response.send_message("Seul le crafteur peut la marquer livrée.", ephemeral=True)
        update_order(order["id"], status="DONE")
        await self._refresh_message(interaction, order["id"])
        await interaction.followup.send(
            f"<@{order['requester_id']}> : ta commande #{order['id']} est livrée.",
            allowed_mentions=discord.AllowedMentions(users=True),
        )

    @discord.ui.button(label="Annuler", style=discord.ButtonStyle.danger, custom_id="craft:cancel", row=0)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        order, _ = load_order(message_id=interaction.message.id)
        if not order:
            return await interaction.response.send_message("Commande introuvable.", ephemeral=True)
        if order["status"] in ("DONE", "CANCELLED"):
            return await interaction.response.send_message("Commande déjà clôturée.", ephemeral=True)
        allowed = interaction.user.id in (order["requester_id"], order["crafter_id"]) or is_staff(interaction)
        if not allowed:
            return await interaction.response.send_message("Seuls le demandeur, le crafteur ou un modérateur peuvent annuler.", ephemeral=True)
        update_order(order["id"], status="CANCELLED")
        await self._refresh_message(interaction, order["id"])

    @discord.ui.button(label="Ajouter / modifier un commentaire", style=discord.ButtonStyle.secondary, emoji="📝", custom_id="craft:comment", row=1)
    async def comment_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        order, _ = await self._editable_order(interaction)
        if order:
            await interaction.response.send_modal(OrderCommentModal(order["id"], order["comment"] or ""))


class CraftBot(commands.Bot):
    def __init__(self) -> None:
        super().__init__(command_prefix=commands.when_mentioned, intents=discord.Intents.default())

    async def setup_hook(self) -> None:
        init_db()
        self.add_view(OrderView())
        if GUILD_ID:
            guild = discord.Object(id=GUILD_ID)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()
        self.refresh_loop.start()
        self.cleanup_loop.start()

    @tasks.loop(hours=REFRESH_HOURS)
    async def refresh_loop(self) -> None:
        try:
            log.info(await asyncio.to_thread(refresh_data))
        except Exception:
            log.exception("Échec de la mise à jour des recettes")

    @tasks.loop(hours=24)
    async def cleanup_loop(self) -> None:
        try:
            archived, purged = await archive_and_purge_orders()
            log.info("Archivage : %s commande(s) livrée(s) archivée(s)", archived)
            log.info("Purge : %s commande(s) archivée(s) supprimée(s)", purged)
        except Exception:
            log.exception("Échec de l'archivage/purge des commandes")


bot = CraftBot()


@bot.tree.command(name="craft", description="Créer une commande d'artisanat")
@app_commands.guild_only()
@app_commands.describe(
    metier="Métier concerné",
    objet="Tape pour chercher l'objet à crafter",
    quantite="Nombre d'exemplaires",
)
@app_commands.choices(metier=[app_commands.Choice(name=n, value=i) for i, n in PROFESSIONS.items()])
async def craft(
    interaction: discord.Interaction,
    metier: app_commands.Choice[int],
    objet: str,
    quantite: app_commands.Range[int, 1, 999] = 1,
) -> None:
    try:
        spell_id = int(objet)
    except ValueError:
        return await interaction.response.send_message("Choisis un objet dans la liste de suggestions.", ephemeral=True)
    with db() as con:
        recipe = con.execute("SELECT * FROM recipes WHERE spell_id = ?", (spell_id,)).fetchone()
    if not recipe or recipe["skill_id"] != metier.value:
        return await interaction.response.send_message("Objet inconnu pour ce métier.", ephemeral=True)

    await interaction.response.defer(ephemeral=True)
    channel = (bot.get_channel(ORDER_CHANNEL_ID) if ORDER_CHANNEL_ID else None) or interaction.channel
    now = int(time.time())
    with db() as con:
        cur = con.execute(
            "INSERT INTO orders (guild_id, channel_id, requester_id, skill_id, spell_id, qty, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,'OPEN',?,?)",
            (interaction.guild_id, channel.id, interaction.user.id, metier.value, spell_id, quantite, now, now),
        )
        order_id = cur.lastrowid
    order, recipe = load_order(order_id=order_id)
    try:
        message = await channel.send(embed=build_embed(order, recipe), view=OrderView("OPEN"))
    except discord.HTTPException as exc:
        with db() as con:
            con.execute("DELETE FROM orders WHERE id = ?", (order_id,))
        return await interaction.followup.send(f"Impossible de poster la commande : {exc}", ephemeral=True)
    update_order(order_id, message_id=message.id)

    if CREATE_THREAD:
        try:
            title = f"#{order_id} {recipe['name']} ×{quantite}"[:100]
            await message.create_thread(name=title, auto_archive_duration=1440)
        except discord.HTTPException:
            log.info("Création du thread impossible (permissions ?)")
    await interaction.followup.send(f"Commande créée : {message.jump_url}", ephemeral=True)


@craft.autocomplete("objet")
async def craft_autocomplete(
    interaction: discord.Interaction,
    current: str
) -> list[app_commands.Choice[str]]:
    try:
        metier = interaction.namespace.metier

        # Selon le contexte Discord, récupérer la valeur du métier.
        skill_id = int(getattr(metier, "value", metier))

        log.info(
            "Autocomplete craft : user=%s, metier=%s, recherche=%r",
            interaction.user.id,
            skill_id,
            current
        )

        recipes = search_recipes(skill_id, current)

        choices = [
            app_commands.Choice(name=name[:100], value=str(spell_id))
            for spell_id, name in recipes
        ]

        log.info("Autocomplete craft : %s résultat(s)", len(choices))
        return choices

    except Exception:
        log.exception("Erreur dans craft_autocomplete")
        return []


@bot.tree.command(name="craft-refresh", description="Force la mise à jour de la base des recettes")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
async def craft_refresh(interaction: discord.Interaction) -> None:
    await interaction.response.defer(ephemeral=True)
    try:
        message = await asyncio.to_thread(refresh_data, True)
    except Exception as exc:
        log.exception("Mise à jour forcée échouée")
        message = f"Échec : {exc}"
    await interaction.followup.send(message[:1900], ephemeral=True)


@bot.tree.command(name="craft-list", description="Lister les commandes par métier")
@app_commands.guild_only()
@app_commands.describe(metier="Métier à lister")
@app_commands.choices(metier=[app_commands.Choice(name=n, value=i) for i, n in PROFESSIONS.items()])
async def craft_list(
    interaction: discord.Interaction,
    metier: app_commands.Choice[int],
) -> None:
    with db() as con:
        orders = con.execute(
            "SELECT * FROM orders WHERE skill_id = ? AND status IN ('OPEN','TAKEN') "
            "ORDER BY CASE status WHEN 'OPEN' THEN 0 ELSE 1 END, created_at ASC",
            (metier.value,),
        ).fetchall()
    if not orders:
        return await interaction.response.send_message("Aucune commande en cours pour ce métier.", ephemeral=True)

    embed = discord.Embed(
        title=f"Commandes en cours - {PROFESSIONS[metier.value]}",
        color=discord.Color.blue(),
    )
    with db() as con:
        for order in orders:
            recipe = con.execute("SELECT * FROM recipes WHERE spell_id = ?", (order["spell_id"],)).fetchone()
            name = recipe["name"] if recipe else f"Recette #{order['spell_id']}"
            label, _ = STATUS[order["status"]]
            value = f"Statut : {label}\nDemandeur : <@{order['requester_id']}>"
            if order["crafter_id"]:
                value += f"\nCrafteur : <@{order['crafter_id']}>"
            if order["channel_id"] and order["message_id"]:
                value += f"\n[Lien vers la commande](https://discord.com/channels/{interaction.guild_id}/{order['channel_id']}/{order['message_id']})"
            embed.add_field(
                name=f"Commande #{order['id']} - {name} ×{order['qty']}",
                value=value,
                inline=False,
            )
    await interaction.response.send_message(embed=embed, ephemeral=True)


async def archive_and_purge_orders() -> tuple[int, int]:
    """Archive les livrées anciennes, puis purge les anciennes commandes archivées."""
    now = int(time.time())
    archive_limit = now - ARCHIVE_DONE_DAYS * 86400

    with db() as con:
        candidates = con.execute(
            "SELECT id, channel_id, message_id FROM orders "
            "WHERE status = 'DONE' AND updated_at < ?",
            (archive_limit,),
        ).fetchall()

    archived = 0
    for row in candidates:
        with db() as con:
            con.execute("UPDATE orders SET status = 'ARCHIVED', updated_at = ? WHERE id = ?", (now, row["id"]))
        archived += 1

        if row["channel_id"] and row["message_id"]:
            try:
                channel = bot.get_channel(row["channel_id"])
                if channel is None:
                    channel = await bot.fetch_channel(row["channel_id"])
                message = await channel.fetch_message(row["message_id"])
                await message.delete()
            except (discord.HTTPException, discord.Forbidden, discord.NotFound):
                log.info("Impossible de supprimer le message Discord de la commande #%s", row["id"])

    purge_limit = now - KEEP_CLOSED_DAYS * 86400
    with db() as con:
        cur = con.execute(
            "DELETE FROM orders WHERE status = 'ARCHIVED' AND updated_at < ?",
            (purge_limit,),
        )
    return archived, cur.rowcount


# --------------------------------------------------------------------------- #
# Point d'entrée
# --------------------------------------------------------------------------- #
def main() -> None:
    parser = argparse.ArgumentParser(description="Bot Discord de commandes d'artisanat WoW Forever")
    parser.add_argument("--import-only", action="store_true", help="importe les CSV puis quitte (sans Discord)")
    parser.add_argument("--force", action="store_true", help="réimporte même si le build est inchangé")
    parser.add_argument("--list-skills", action="store_true", help="affiche les SkillLine du dernier build")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    init_db()

    if args.list_skills:
        build, product = find_latest_build()
        path = download_table("SkillLine", build, product)
        for row in iter_csv(path, {"id": ("id",), "name": ("displayname_lang_frfr", "displayname_lang", "displayname")}):
            print(f"{row['id']}\t{row['name']}")
        return
    if args.import_only:
        print(refresh_data(args.force))
        return
    if not DISCORD_TOKEN:
        sys.exit("DISCORD_TOKEN manquant")
    bot.run(DISCORD_TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
