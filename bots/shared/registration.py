import calendar
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Mapping
from zoneinfo import ZoneInfo

import discord


TZ = ZoneInfo("Europe/Paris")

MONTHS_FR = [
    "Janvier", "Février", "Mars", "Avril", "Mai", "Juin",
    "Juillet", "Août", "Septembre", "Octobre", "Novembre", "Décembre",
]
DAYS_FR = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]

CLASSES_FR = {
    "druid": "Druide",
    "hunter": "Chasseur",
    "mage": "Mage",
    "paladin": "Paladin",
    "priest": "Prêtre",
    "rogue": "Voleur",
    "shaman": "Chaman",
    "warlock": "Démoniste",
    "warrior": "Guerrier",
}


def parse_signup(info: object) -> tuple[str | None, str | None]:
    if isinstance(info, str):
        return info, None
    if isinstance(info, dict):
        role = info.get("role")
        player_class = info.get("class")
        return role if isinstance(role, str) else None, (
            player_class if isinstance(player_class, str) else None
        )
    return None, None


def load_events(data_file: str | Path) -> dict:
    path = Path(data_file)
    if path.exists():
        with path.open(encoding="utf-8") as file:
            return json.load(file)
    return {}


def save_events(data_file: str | Path, events: dict) -> None:
    with Path(data_file).open("w", encoding="utf-8") as file:
        json.dump(events, file, ensure_ascii=False, indent=2)


def get_next_slot(timezone: ZoneInfo = TZ) -> datetime:
    now = datetime.now(timezone)
    rounded = now.replace(
        minute=(now.minute // 30) * 30,
        second=0,
        microsecond=0,
    )
    if rounded < now:
        rounded += timedelta(minutes=30)
    return rounded


def build_event_embed(
    event: dict,
    *,
    event_key: str,
    event_emoji: str,
    roles: Mapping[str, tuple[str, str, int]],
    class_emojis: Mapping[str, str],
) -> discord.Embed:
    embed = discord.Embed(
        title=f"{event_emoji} {event[event_key]}",
        description=(
            f"📅 <t:{event['ts']}:F> "
            f"(<t:{event['ts']}:R>)\n"
            f"Organisé par <@{event['author_id']}>"
        ),
        color=discord.Color.blurple(),
    )

    for role_key, (emoji, label, target) in roles.items():
        members = []
        for user_id, info in event["signups"].items():
            role, player_class = parse_signup(info)
            if role == role_key:
                icon = class_emojis.get(player_class, "") if player_class else ""
                members.append(f"{icon} <@{user_id}>".strip())

        embed.add_field(
            name=f"{emoji} {label} ({len(members)}/{target})",
            value="\n".join(members) or "—",
            inline=True,
        )

    comment = event.get("comment", "").strip()
    if comment:
        embed.add_field(name="💬 Commentaire", value=comment, inline=False)

    return embed


def build_calendar_embed(
    year: int,
    month: int,
    guild_id: int,
    *,
    events: Mapping[str, dict],
    event_key: str,
    default_event_name: str,
    roles_for_event: Callable[[str], Mapping[str, tuple[str, str, int]]],
    timezone: ZoneInfo = TZ,
) -> discord.Embed:
    start = datetime(year, month, 1, tzinfo=timezone)
    end = (
        datetime(year + 1, 1, 1, tzinfo=timezone)
        if month == 12
        else datetime(year, month + 1, 1, tzinfo=timezone)
    )

    items = []
    for message_id, event in events.items():
        timestamp = event.get("ts")
        if timestamp is None or event.get("guild_id") not in (None, guild_id):
            continue
        when = datetime.fromtimestamp(timestamp, timezone)
        if start <= when < end:
            items.append((when, message_id, event))
    items.sort(key=lambda item: item[0])

    days_with_event = {when.day for when, _, _ in items}
    today = datetime.now(timezone).date()
    lines = ["Lu Ma Me Je Ve Sa Di "]
    for week in calendar.Calendar(firstweekday=0).monthdayscalendar(year, month):
        cells = []
        for day in week:
            if day == 0:
                cells.append("   ")
                continue
            is_today = today == datetime(year, month, day).date()
            has_event = day in days_with_event
            if is_today and has_event:
                mark = "◆"
            elif has_event:
                mark = "•"
            elif is_today:
                mark = "*"
            else:
                mark = " "
            cells.append(f"{day:2d}{mark}")
        lines.append("".join(cells))

    grid = "```\n" + "\n".join(lines) + "\n```"
    legend = "• événement   * aujourd'hui   ◆ les deux"
    agenda = []
    current_day = None

    for when, message_id, event in items:
        if when.date() != current_day:
            current_day = when.date()
            agenda.append(
                f"\n**{DAYS_FR[when.weekday()]} {when.day} "
                f"{MONTHS_FR[month - 1].lower()}**"
            )

        name = event.get(event_key, default_event_name)
        roles = roles_for_event(name)
        total = sum(target for _, _, target in roles.values())
        signed = len(event.get("signups", {}))
        channel_id = event.get("channel_id")
        if channel_id:
            url = f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"
            name = f"[{name}]({url})"

        author = f" • <@{event['author_id']}>" if event.get("author_id") else ""
        agenda.append(f"`{when.strftime('%H:%M')}` {name} — {signed}/{total}{author}")

    agenda_text = (
        "\n*Aucun événement prévu ce mois-ci.*"
        if not agenda
        else "\n".join(agenda)
    )
    description = f"{grid}{legend}\n{agenda_text}"
    if len(description) > 4000:
        description = description[:3990] + "\n…"

    return discord.Embed(
        title=f"📅 {MONTHS_FR[month - 1]} {year}",
        description=description,
        color=discord.Color.blurple(),
    )
