RAID_ROLES = {
    "Les profondeurs des Saisons (10 joueurs)": {
        "tank": ("🛡️", "Tank", 2),
        "heal": ("💚", "Heal", 2),
        "dps": ("⚔️", "DPS", 6),
    },
    "Sommet d'Hyjal (20 joueurs)": {
        "tank": ("🛡️", "Tank", 2),
        "heal": ("💚", "Heal", 4),
        "dps": ("⚔️", "DPS", 14),
    },
    "Repaire d'Onyxia (40 joueurs)": {
        "tank": ("🛡️", "Tank", 2),
        "heal": ("💚", "Heal", 8),
        "dps": ("⚔️", "DPS", 30),
    },
}

LEGACY_RAID_LABELS = {
    "Raid 10": "Les profondeurs des Saisons (10 joueurs)",
    "Raid 20": "Sommet d'Hyjal (20 joueurs)",
    "Raid 40": "Repaire d'Onyxia (40 joueurs)",
}

RAIDS = tuple(RAID_ROLES)


def get_roles(raid: str) -> dict[str, tuple[str, str, int]]:
    return RAID_ROLES[LEGACY_RAID_LABELS.get(raid, raid)]
