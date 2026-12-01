"""Party roles and FF Logs marker colours for offline reports."""

# The .<job>-bg rules in FF Logs' global-ff.d2914e74bc168f13.css
# supply the solid fills used for map dots and roster swatches.

_ROLE_COLOURS = {
    "Tank": {"Paladin": "#a8d2e6", "Warrior": "#cf2621", "DarkKnight": "#d126cc", "Gunbreaker": "#796d30"},
    "Healer": {"WhiteMage": "#fff0dc", "Scholar": "#8657ff", "Astrologian": "#ffe74a", "Sage": "#80a0f0"},
    "Melee": {"Monk": "#d69c00", "Dragoon": "#4164cd", "Ninja": "#af1964", "Samurai": "#e46d04",
              "Reaper": "#965a90", "Viper": "#108210", "Beastmaster": "#91d8e0"},
    "Physical ranged": {"Bard": "#91ba5e", "Machinist": "#6ee1d6", "Dancer": "#e2b0af"},
    "Caster": {"BlackMage": "#a579d6", "Summoner": "#2d9b78", "RedMage": "#e87b7b",
               "Pictomancer": "#fc92e1", "BlueMage": "#2459ff"},
}
PARTY_ROLE_ORDER = (*_ROLE_COLOURS, "Unknown role")
_JOBS = {job: (role, colour) for role, jobs in _ROLE_COLOURS.items() for job, colour in jobs.items()}

_CLASS_JOBS = {
    "Arcanist": "Summoner",
    "Archer": "Bard",
    "Conjurer": "WhiteMage",
    "Gladiator": "Paladin",
    "Lancer": "Dragoon",
    "Marauder": "Warrior",
    "Pugilist": "Monk",
    "Rogue": "Ninja",
    "Thaumaturge": "BlackMage",
}


def _job(job: str | None) -> tuple[str, str]:
    subtype = job or ""
    return _JOBS.get(_CLASS_JOBS.get(subtype, subtype), ("Unknown role", "#a3adb8"))


def job_colour(job: str | None) -> str:
    return _job(job)[1]


def job_role(job: str | None) -> str:
    return _job(job)[0]
