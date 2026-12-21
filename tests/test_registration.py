import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from bots.raid.config import RAIDS, get_roles
from bots.shared.registration import (
    TZ,
    build_calendar_embed,
    build_event_embed,
    load_events,
    parse_signup,
    save_events,
)


class RegistrationTests(unittest.TestCase):
    def test_persistence_round_trip(self):
        events = {"123": {"raid": "Raid 20", "signups": {}}}
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "events.json"
            save_events(path, events)
            self.assertEqual(load_events(path), events)

    def test_parse_legacy_and_class_signups(self):
        self.assertEqual(parse_signup("tank"), ("tank", None))
        self.assertEqual(
            parse_signup({"role": "heal", "class": "priest"}),
            ("heal", "priest"),
        )

    def test_raid_sizes_have_expected_role_quotas(self):
        expected_quotas = {
            "Les profondeurs des Saisons (10 joueurs)": (2, 2, 6),
            "Sommet d'Hyjal (20 joueurs)": (4, 4, 12),
            "Repaire d'Onyxia (40 joueurs)": (8, 8, 24),
        }
        self.assertEqual(set(RAIDS), set(expected_quotas))
        for raid, quotas in expected_quotas.items():
            roles = get_roles(raid)
            self.assertEqual(
                tuple(roles[role][2] for role in ("tank", "heal", "dps")),
                quotas,
            )
        self.assertEqual(get_roles("Raid 10"), get_roles(RAIDS[0]))
        self.assertEqual(get_roles("Raid 20"), get_roles(RAIDS[1]))
        self.assertEqual(get_roles("Raid 40"), get_roles(RAIDS[2]))

    def test_raid_embed_uses_raid_capacity(self):
        event = {
            "raid": "Sommet d'Hyjal (20 joueurs)",
            "ts": 1_798_000_000,
            "author_id": 10,
            "signups": {"20": {"role": "tank", "class": "warrior"}},
        }
        embed = build_event_embed(
            event,
            event_key="raid",
            event_emoji="⚔️",
            roles=get_roles("Sommet d'Hyjal (20 joueurs)"),
            class_emojis={},
        )

        self.assertEqual(embed.title, "⚔️ Sommet d'Hyjal (20 joueurs)")
        self.assertEqual([field.name for field in embed.fields], [
            "🛡️ Tank (1/4)",
            "💚 Heal (0/4)",
            "⚔️ DPS (0/12)",
        ])

    def test_calendar_shows_raid_name_and_total_capacity(self):
        timestamp = int(datetime(2026, 12, 22, 20, 0, tzinfo=TZ).timestamp())
        events = {
            "456": {
                "raid": "Repaire d'Onyxia (40 joueurs)",
                "ts": timestamp,
                "guild_id": 7,
                "signups": {},
            }
        }
        embed = build_calendar_embed(
            2026,
            12,
            7,
            events=events,
            event_key="raid",
            default_event_name="Raid inconnu",
            roles_for_event=get_roles,
        )

        self.assertIn("Repaire d'Onyxia (40 joueurs)", embed.description)
        self.assertIn("0/40", embed.description)


if __name__ == "__main__":
    unittest.main()
