RAID_ROLES = {
    "Raid 10": {
        "tank": ("🛡️", "Tank", 2),
        "heal": ("💚", "Heal", 2),
        "dps": ("⚔️", "DPS", 6),
    },
    "Raid 20": {
        "tank": ("🛡️", "Tank", 4),
        "heal": ("💚", "Heal", 4),
        "dps": ("⚔️", "DPS", 12),
    },
    "Raid 40": {
        "tank": ("🛡️", "Tank", 8),
        "heal": ("💚", "Heal", 8),
        "dps": ("⚔️", "DPS", 24),
    },
}

RAIDS = tuple(RAID_ROLES)


def get_roles(raid: str) -> dict[str, tuple[str, str, int]]:
    return RAID_ROLES[raid]
