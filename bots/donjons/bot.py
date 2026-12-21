import os
import re
from datetime import datetime, timedelta
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import tasks

from bots.shared.registration import (
    CLASSES_FR,
    TZ,
    build_calendar_embed as render_calendar_embed,
    build_event_embed,
    get_next_slot,
    load_events,
    parse_signup,
    save_events,
)


# ==================================================
# CONFIGURATION
# ==================================================

TOKEN = os.environ["DISCORD_TOKEN"]
DATA_FILE = os.environ.get("DATA_FILE", "events.json")

GUILD_ID = int(os.environ.get("GUILD_ID", "0") or 0)

# Un événement est supprimé quand sa date est dépassée de plus de ce délai
EXPIRY_DELAY = timedelta(days=2)

# Fréquence de la vérification des événements expirés / orphelins
CLEANUP_INTERVAL_HOURS = 1

# Longueur maximale du commentaire
COMMENT_MAX_LENGTH = 300

# Dossier contenant les icônes de classe (classicon_<classe>.jpg)
ICONS_DIR = Path(__file__).resolve().parents[1] / "shared" / "class_icons"


# ==================================================
# ROLES ET CLASSES
# ==================================================

# Composition d'un groupe de 5 joueurs
ROLES_5 = {
    "tank": ("🛡️", "Tank", 1),
    "heal": ("💚", "Heal", 1),
    "dps": ("⚔️", "DPS", 3),
}

# Composition d'un groupe de 10 joueurs (UBRS)
ROLES_10 = {
    "tank": ("🛡️", "Tank", 2),
    "heal": ("💚", "Heal", 2),
    "dps": ("⚔️", "DPS", 6),
}

# Rempli au démarrage avec les emojis d'application (<:classicon_...:id>)
CLASS_EMOJIS: dict[str, str] = {}


# ==================================================
# DONJONS
# ==================================================

DUNGEONS = [
    "Le Gouffre de Ragefeu (13-18)",
    "Salle des Thanes (13-18) – Alliance",
    "Ruines de Lordaeron (15-20) – Horde",
    "Les Mortemines (15-25)",
    "Cavernes des Lamentations (15-25)",
    "Profondeurs de Brassenoire (20-30)",
    "Donjon d'Ombrecroc (22-30)",
    "Prison de Hurlevent (23-32)",
    "Kraal de Tranchebauge (29-38)",
    "Site de fouilles (24-29)",
    "Monastère écarlate – Cimetière (26-36)",
    "Cité de Dalaran (28-33)",
    "Gnomeregan (29-38)",
    "Monastère écarlate – Bibliothèque (29-39)",
    "Monastère écarlate – Armurerie (32-42)",
    "Cité submergée (35-40)",
    "Monastère écarlate – Cathédrale (35-45)",
    "Souilles de Tranchebauge (35-46)",
    "Bastion de Krol'Dok (40-45)",
    "Uldaman (42-52)",
    "Zul'Farrak (42-54)",
    "Le Temple englouti (45-60)",
    "Maraudon (46-55)",
    "Prison d'Alcaz (48-53)",
    "Profondeurs de Rochenoire – BRD (48-60)",
    "Bas du Pic Rochenoire – LBRS (53-60)",
    "Hache-tripes (54-60)",
    "Stratholme (55-60)",
    "Repaire des Noiregueules (55-60)",
    "Scholomance (57-60)",
    "Pic Rochenoire supérieur – UBRS (58-60) – 10 joueurs",
    "Terrasse du Façonneur (58-60)",
]

# Donjons à 10 joueurs (tous les autres sont à 5 joueurs)
TEN_PLAYER_DUNGEONS = {
    "Pic Rochenoire supérieur – UBRS (58-60) – 10 joueurs",
}


def get_roles(dungeon: str) -> dict:
    """Retourne la composition de groupe adaptée au donjon."""
    return ROLES_10 if dungeon in TEN_PLAYER_DUNGEONS else ROLES_5


# ==================================================
# PERSISTANCE DES EVENEMENTS
# ==================================================

def load() -> dict:
    return load_events(DATA_FILE)


def save(data: dict) -> None:
    save_events(DATA_FILE, data)


events: dict = load()


# ==================================================
# CONSTRUCTION DE L'EMBED
# ==================================================

def build_embed(ev: dict) -> discord.Embed:
    return build_event_embed(
        ev,
        event_key="dungeon",
        event_emoji="🏰",
        roles=get_roles(ev["dungeon"]),
        class_emojis=CLASS_EMOJIS,
    )


# ==================================================
# SELECTION DE CLASSE
# ==================================================

class ClassSelect(discord.ui.Select):

    def __init__(self, event_message_id: int, role: str):
        self.event_message_id = event_message_id
        self.role = role

        options = [
            discord.SelectOption(
                label=label,
                value=key,
                emoji=CLASS_EMOJIS.get(key) or None,
            )
            for key, label in CLASSES_FR.items()
        ]

        super().__init__(
            placeholder="Choisis ta classe...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        ev = events.get(str(self.event_message_id))

        if not ev:
            await interaction.response.edit_message(
                content="❌ Événement introuvable.",
                view=None,
            )
            return

        chosen_class = self.values[0]
        ev["signups"][str(interaction.user.id)] = {
            "role": self.role,
            "class": chosen_class,
        }
        save(events)

        # Mise à jour de l'embed public de l'événement
        channel_id = ev.get("channel_id")
        if channel_id:
            try:
                channel = interaction.client.get_channel(int(channel_id))
                if channel is None:
                    channel = await interaction.client.fetch_channel(int(channel_id))

                event_msg = await channel.fetch_message(self.event_message_id)
                await event_msg.edit(
                    embed=build_embed(ev),
                    view=EventView(),
                )
            except (discord.NotFound, discord.Forbidden, discord.HTTPException) as e:
                print(f"⚠️ Impossible de mettre à jour l'embed {self.event_message_id} : {e}")

        icon = CLASS_EMOJIS.get(chosen_class, "")
        class_label = CLASSES_FR[chosen_class]
        role_label = self.role.upper()

        await interaction.response.edit_message(
            content=f"✅ Inscrit en **{role_label}** ({icon} {class_label})".strip(),
            view=None,
        )


class ClassSelectView(discord.ui.View):

    def __init__(self, event_message_id: int, role: str):
        super().__init__(timeout=60)
        self.add_item(ClassSelect(event_message_id, role))


# ==================================================
# MODIFICATION DU COMMENTAIRE
# ==================================================

class CommentModal(discord.ui.Modal):

    def __init__(self, message_id: int, ev: dict):
        super().__init__(title="Commentaire")

        self.message_id = message_id

        self.comment_input = discord.ui.TextInput(
            label="Commentaire (laisser vide pour effacer)",
            style=discord.TextStyle.paragraph,
            placeholder="Ex : run rapide, on vise le boss final…",
            default=ev.get("comment", ""),
            required=False,
            max_length=COMMENT_MAX_LENGTH,
        )

        self.add_item(self.comment_input)

    async def on_submit(self, interaction: discord.Interaction):

        ev = events.get(str(self.message_id))

        if not ev:
            await interaction.response.send_message(
                "❌ Événement introuvable.",
                ephemeral=True,
            )
            return

        ev["comment"] = self.comment_input.value.strip()

        save(events)

        await interaction.response.edit_message(
            embed=build_embed(ev),
            view=EventView(),
        )


# ==================================================
# MODIFICATION DE LA DATE ET DE L'HEURE
# ==================================================

class DateTimeModal(discord.ui.Modal):

    def __init__(
        self,
        message_id: int,
        channel_id: int,
        ev: dict,
    ):
        super().__init__(title="Modifier date et heure")

        self.message_id = message_id
        self.channel_id = channel_id

        current = datetime.fromtimestamp(ev["ts"], TZ)

        self.date_input = discord.ui.TextInput(
            label="Date (JJ/MM/AAAA)",
            placeholder="09/11/2026",
            default=current.strftime("%d/%m/%Y"),
            max_length=10,
        )

        self.time_input = discord.ui.TextInput(
            label="Heure (HH:MM)",
            placeholder="20:30",
            default=current.strftime("%H:%M"),
            max_length=5,
        )

        self.add_item(self.date_input)
        self.add_item(self.time_input)

    async def on_submit(self, interaction: discord.Interaction):

        # Vérification de la date
        try:
            date = datetime.strptime(
                self.date_input.value.strip(),
                "%d/%m/%Y",
            )

        except ValueError:
            await interaction.response.send_message(
                "❌ Date invalide. Format attendu : JJ/MM/AAAA.",
                ephemeral=True,
            )
            return

        # Vérification de l'heure
        heure_str = self.time_input.value.strip()

        if not re.fullmatch(
            r"(?:[01]\d|2[0-3]):[0-5]\d",
            heure_str,
        ):
            await interaction.response.send_message(
                "❌ Heure invalide. Format attendu : HH:MM.",
                ephemeral=True,
            )
            return

        heure, minute = map(int, heure_str.split(":"))

        # Construction de la nouvelle date
        when = datetime(
            date.year,
            date.month,
            date.day,
            heure,
            minute,
            tzinfo=TZ,
        )

        # Vérification du futur
        if when <= datetime.now(TZ):
            await interaction.response.send_message(
                "❌ La date et l'heure doivent être dans le futur.",
                ephemeral=True,
            )
            return

        # Récupération de l'événement
        ev = events.get(str(self.message_id))

        if not ev:
            await interaction.response.send_message(
                "❌ Événement introuvable.",
                ephemeral=True,
            )
            return

        # Mise à jour du timestamp
        ev["ts"] = int(when.timestamp())

        save(events)

        await interaction.response.defer(ephemeral=True)

        channel = interaction.client.get_channel(self.channel_id)

        try:
            if channel is None:
                channel = await interaction.client.fetch_channel(
                    self.channel_id
                )

            message = await channel.fetch_message(self.message_id)

            await message.edit(
                embed=build_embed(ev),
                view=EventView(),
            )

        except discord.NotFound:
            await interaction.followup.send(
                "❌ Le message de l'événement n'existe plus.",
                ephemeral=True,
            )
            return

        except discord.Forbidden:
            await interaction.followup.send(
                "❌ Le bot n'a pas les permissions nécessaires.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(
            f"✅ Événement modifié : <t:{ev['ts']}:F>",
            ephemeral=True,
        )


# ==================================================
# CONFIRMATION DE SUPPRESSION
# ==================================================

class DeleteConfirmView(discord.ui.View):

    def __init__(self, message_id: int):
        super().__init__(timeout=60)
        self.message_id = message_id

    @discord.ui.button(
        label="Confirmer la suppression",
        emoji="🗑️",
        style=discord.ButtonStyle.danger,
    )
    async def confirm(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):

        ev = events.get(str(self.message_id))

        if not ev:
            await interaction.response.send_message(
                "❌ Événement introuvable.",
                ephemeral=True,
            )
            return

        if interaction.user.id != ev["author_id"]:
            await interaction.response.send_message(
                "❌ Seul l'organisateur peut supprimer cet événement.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        try:
            channel = interaction.client.get_channel(
                int(ev["channel_id"])
            )

            if channel is None:
                channel = await interaction.client.fetch_channel(
                    int(ev["channel_id"])
                )

            message = await channel.fetch_message(self.message_id)
            await message.delete()

        except discord.NotFound:
            pass

        except discord.Forbidden:
            await interaction.followup.send(
                "❌ Le bot n'a pas les permissions nécessaires "
                "pour supprimer cet événement.",
                ephemeral=True,
            )
            return

        except discord.HTTPException as e:
            await interaction.followup.send(
                f"❌ Erreur lors de la suppression : {e}",
                ephemeral=True,
            )
            return

        events.pop(str(self.message_id), None)
        save(events)

        await interaction.followup.send(
            "✅ Événement supprimé avec succès !",
            ephemeral=True,
        )

        self.stop()

    @discord.ui.button(
        label="Annuler",
        emoji="❌",
        style=discord.ButtonStyle.secondary,
    )
    async def cancel(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):

        await interaction.response.edit_message(
            content="Suppression annulée.",
            view=None,
        )

        self.stop()


# ==================================================
# CALENDRIER
# ==================================================

def build_calendar_embed(year: int, month: int, guild_id: int) -> discord.Embed:
    return render_calendar_embed(
        year,
        month,
        guild_id,
        events=events,
        event_key="dungeon",
        default_event_name="Donjon inconnu",
        roles_for_event=get_roles,
    )


class CalendarView(discord.ui.View):

    def __init__(self, year: int, month: int, guild_id: int):
        super().__init__(timeout=120)
        self.year = year
        self.month = month
        self.guild_id = guild_id

    async def _refresh(self, interaction: discord.Interaction):
        await interaction.response.edit_message(
            embed=build_calendar_embed(self.year, self.month, self.guild_id),
            view=self,
        )

    @discord.ui.button(emoji="◀️", style=discord.ButtonStyle.secondary)
    async def previous(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        self.month -= 1
        if self.month == 0:
            self.month, self.year = 12, self.year - 1
        await self._refresh(interaction)

    @discord.ui.button(label="Aujourd'hui", style=discord.ButtonStyle.primary)
    async def today(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        now = datetime.now(TZ)
        self.year, self.month = now.year, now.month
        await self._refresh(interaction)

    @discord.ui.button(emoji="▶️", style=discord.ButtonStyle.secondary)
    async def next(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        self.month += 1
        if self.month == 13:
            self.month, self.year = 1, self.year + 1
        await self._refresh(interaction)


# ==================================================
# BOUTONS DE L'EVENEMENT
# ==================================================

class EventView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)

    async def _prompt_class(
        self,
        interaction: discord.Interaction,
        role: str,
    ):
        ev = events.get(str(interaction.message.id))

        if not ev:
            await interaction.response.send_message(
                "❌ Événement introuvable.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            f"Choisis ta classe pour le rôle **{role.upper()}** :",
            view=ClassSelectView(interaction.message.id, role),
            ephemeral=True,
        )

    @discord.ui.button(
        label="Tank",
        emoji="🛡️",
        style=discord.ButtonStyle.primary,
        custom_id="wow:tank",
    )
    async def tank(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        await self._prompt_class(interaction, "tank")

    @discord.ui.button(
        label="Heal",
        emoji="💚",
        style=discord.ButtonStyle.success,
        custom_id="wow:heal",
    )
    async def heal(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        await self._prompt_class(interaction, "heal")

    @discord.ui.button(
        label="DPS",
        emoji="⚔️",
        style=discord.ButtonStyle.danger,
        custom_id="wow:dps",
    )
    async def dps(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        await self._prompt_class(interaction, "dps")

    @discord.ui.button(
        label="Se désinscrire",
        style=discord.ButtonStyle.secondary,
        custom_id="wow:leave",
    )
    async def leave(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):

        ev = events.get(str(interaction.message.id))

        if not ev:
            await interaction.response.send_message(
                "❌ Événement introuvable.",
                ephemeral=True,
            )
            return

        ev["signups"].pop(str(interaction.user.id), None)

        save(events)

        await interaction.response.edit_message(
            embed=build_embed(ev),
            view=self,
        )

    @discord.ui.button(
        label="Modifier date/heure",
        emoji="📅",
        style=discord.ButtonStyle.secondary,
        custom_id="wow:datetime",
    )
    async def modify_datetime(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):

        ev = events.get(str(interaction.message.id))

        if not ev:
            await interaction.response.send_message(
                "❌ Événement introuvable.",
                ephemeral=True,
            )
            return

        await interaction.response.send_modal(
            DateTimeModal(
                interaction.message.id,
                interaction.channel_id,
                ev,
            )
        )

    @discord.ui.button(
        label="Commentaire",
        emoji="💬",
        style=discord.ButtonStyle.secondary,
        custom_id="wow:comment",
    )
    async def modify_comment(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):

        ev = events.get(str(interaction.message.id))

        if not ev:
            await interaction.response.send_message(
                "❌ Événement introuvable.",
                ephemeral=True,
            )
            return

        await interaction.response.send_modal(
            CommentModal(
                interaction.message.id,
                ev,
            )
        )

    @discord.ui.button(
        label="Supprimer",
        emoji="🗑️",
        style=discord.ButtonStyle.danger,
        custom_id="wow:delete",
    )
    async def delete_event(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):

        ev = events.get(str(interaction.message.id))

        if not ev:
            await interaction.response.send_message(
                "❌ Événement introuvable.",
                ephemeral=True,
            )
            return

        if interaction.user.id != ev["author_id"]:
            await interaction.response.send_message(
                "❌ Seul l'organisateur peut supprimer cet événement.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            "⚠️ Es-tu sûr de vouloir supprimer cet événement ?",
            view=DeleteConfirmView(interaction.message.id),
            ephemeral=True,
        )


# --------------------------------------------------
# Bot Discord
# --------------------------------------------------

class WowBot(discord.Client):

    def __init__(self):
        super().__init__(
            intents=discord.Intents.default()
        )

        self.tree = app_commands.CommandTree(self)

    async def load_class_emojis(self) -> None:
        """
        Charge les emojis de classe de l'application du bot ou les crée
        depuis le dossier class_icons/ s'ils n'existent pas encore.
        """
        CLASS_EMOJIS.clear()

        if not ICONS_DIR.exists():
            print(f"⚠️ Dossier d'icônes introuvable : {ICONS_DIR}")
            return

        try:
            existing = {
                emoji.name: emoji
                for emoji in await self.fetch_application_emojis()
            }
        except discord.HTTPException as e:
            print(f"⚠️ Impossible de récupérer les emojis d'application : {e}")
            return

        for class_key in CLASSES_FR:
            emoji_name = f"classicon_{class_key}"

            if emoji_name in existing:
                CLASS_EMOJIS[class_key] = str(existing[emoji_name])
                continue

            img_path = ICONS_DIR / f"{emoji_name}.jpg"
            if not img_path.exists():
                print(f"⚠️ Fichier manquant : {img_path}")
                continue

            try:
                created = await self.create_application_emoji(
                    name=emoji_name,
                    image=img_path.read_bytes(),
                )
                CLASS_EMOJIS[class_key] = str(created)
                print(f"🎨 Emoji d'application créé : {emoji_name}")
            except discord.HTTPException as e:
                print(f"⚠️ Échec création emoji {emoji_name} : {e}")

    async def setup_hook(self):
        # Chargement / création des icônes de classe de l'application
        await self.load_class_emojis()

        # Enregistrement des boutons persistants
        self.add_view(EventView())

        if GUILD_ID:
            guild = discord.Object(id=GUILD_ID)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            print(f"✅ {len(synced)} commande(s) synchronisée(s) sur le serveur.")
        else:
            synced = await self.tree.sync()
            print(f"✅ {len(synced)} commande(s) synchronisée(s) globalement.")

        # Démarrage du nettoyage automatique
        self.cleanup_loop.start()

    # ----------------------------------------------
    # SUPPRESSION DES EVENEMENTS DONT LE MESSAGE A ETE EFFACE
    # ----------------------------------------------

    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        if events.pop(str(payload.message_id), None) is not None:
            save(events)
            print(f"🗑️ Message {payload.message_id} supprimé : événement retiré.")

    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        removed = 0
        for message_id in payload.message_ids:
            if events.pop(str(message_id), None) is not None:
                removed += 1

        if removed:
            save(events)
            print(f"🗑️ {removed} événement(s) retiré(s) (suppression en masse).")

    # ----------------------------------------------
    # NETTOYAGE DES EVENEMENTS EXPIRES ET ORPHELINS
    # ----------------------------------------------

    @tasks.loop(hours=CLEANUP_INTERVAL_HOURS)
    async def cleanup_loop(self):
        await self.cleanup_expired_events()
        await self.purge_deleted_events()

    @cleanup_loop.before_loop
    async def before_cleanup_loop(self):
        await self.wait_until_ready()

    async def cleanup_expired_events(self) -> int:
        """
        Supprime le message Discord et l'entrée de events.json
        des événements dont la date est dépassée de plus de EXPIRY_DELAY.
        Retourne le nombre d'événements supprimés.
        """

        limit = int((datetime.now(TZ) - EXPIRY_DELAY).timestamp())

        expired = [
            message_id
            for message_id, ev in events.items()
            if ev.get("ts") is not None and ev["ts"] < limit
        ]

        if not expired:
            return 0

        removed = 0

        for message_id in expired:
            ev = events[message_id]
            channel_id = ev.get("channel_id")

            if channel_id:
                try:
                    channel = self.get_channel(channel_id)

                    if channel is None:
                        channel = await self.fetch_channel(channel_id)

                    await channel.get_partial_message(
                        int(message_id)
                    ).delete()

                except discord.NotFound:
                    pass

                except discord.Forbidden:
                    print(
                        f"⚠️ Suppression refusée pour le message "
                        f"{message_id} (permissions manquantes)."
                    )

                except discord.HTTPException as e:
                    print(
                        f"⚠️ Erreur Discord pour le message "
                        f"{message_id} : {e}"
                    )
                    continue

            events.pop(message_id, None)
            removed += 1

        if removed:
            save(events)

        print(f"🧹 {removed} événement(s) expiré(s) supprimé(s).")
        return removed

    async def message_exists(self, message_id: str, ev: dict) -> bool | None:
        """
        True  : le message existe encore
        False : le message (ou le salon) a été supprimé, ou le salon est inconnu
        None  : impossible de savoir (permissions, erreur réseau) -> on ne touche à rien
        """
        channel_id = ev.get("channel_id")
        if not channel_id:
            return False

        try:
            channel = self.get_channel(int(channel_id))
            if channel is None:
                channel = await self.fetch_channel(int(channel_id))

            await channel.fetch_message(int(message_id))
            return True

        except discord.NotFound:
            return False

        except (discord.Forbidden, discord.HTTPException):
            return None

    async def purge_deleted_events(self) -> int:
        """
        Retire de events.json les événements dont le message n'existe plus.
        Retourne le nombre d'événements retirés.
        """
        removed = 0

        for message_id, ev in list(events.items()):
            if await self.message_exists(message_id, ev) is False:
                events.pop(message_id, None)
                removed += 1

        if removed:
            save(events)

        print(f"🧹 {removed} événement(s) orphelin(s) retiré(s).")
        return removed


bot = WowBot()


# ==================================================
# COMMANDE /DONJON
# ==================================================

async def donjon_autocomplete(
    interaction: discord.Interaction,
    current: str,
):
    current = current.lower()
    return [
        app_commands.Choice(name=d, value=d)
        for d in DUNGEONS
        if current in d.lower()
    ][:25]


@bot.tree.command(
    name="donjon",
    description="Proposer un donjon",
)
@app_commands.describe(
    donjon="Instance à organiser (tape pour filtrer, ex. « monastère »)",
)
@app_commands.autocomplete(donjon=donjon_autocomplete)
async def donjon(
    interaction: discord.Interaction,
    donjon: str,
):

    if donjon not in DUNGEONS:
        await interaction.response.send_message(
            "❌ Donjon inconnu : choisis une entrée de la liste.",
            ephemeral=True,
        )
        return

    when = get_next_slot()

    ev = {
        "dungeon": donjon,
        "ts": int(when.timestamp()),
        "author_id": interaction.user.id,
        "channel_id": interaction.channel_id,
        "guild_id": interaction.guild_id,
        "comment": "",
        "signups": {},
    }

    await interaction.response.send_message(
        embed=build_embed(ev),
        view=EventView(),
    )

    message = await interaction.original_response()

    events[str(message.id)] = ev

    save(events)

    print(
        f"Événement créé : {donjon} "
        f"- {when.strftime('%d/%m/%Y %H:%M')}"
    )


# ==================================================
# COMMANDE /DONJON-CALENDRIER
# ==================================================

@bot.tree.command(
    name="donjon-calendrier",
    description="Afficher les donjons prévus sous forme de calendrier",
)
@app_commands.guild_only()
async def calendrier(interaction: discord.Interaction):
    now = datetime.now(TZ)

    await interaction.response.send_message(
        embed=build_calendar_embed(now.year, now.month, interaction.guild_id),
        view=CalendarView(now.year, now.month, interaction.guild_id),
        ephemeral=True,
    )


# ==================================================
# COMMANDE /DONJON-NETTOYAGE (administrateurs)
# ==================================================

@bot.tree.command(
    name="donjon-nettoyage",
    description="Lancer le nettoyage des événements expirés ou supprimés",
)
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
async def nettoyage(interaction: discord.Interaction):

    if not interaction.permissions.manage_guild:
        await interaction.response.send_message(
            "❌ Cette commande est réservée aux administrateurs.",
            ephemeral=True,
        )
        return

    # Le balayage peut prendre plus de 3 secondes : on diffère la réponse
    await interaction.response.defer(ephemeral=True)

    expired = await bot.cleanup_expired_events()
    orphans = await bot.purge_deleted_events()

    await interaction.followup.send(
        f"🧹 Nettoyage terminé :\n"
        f"• {expired} événement(s) expiré(s) supprimé(s)\n"
        f"• {orphans} événement(s) orphelin(s) retiré(s) du calendrier",
        ephemeral=True,
    )


# ==================================================
# DEMARRAGE
# ==================================================

bot.run(TOKEN)
