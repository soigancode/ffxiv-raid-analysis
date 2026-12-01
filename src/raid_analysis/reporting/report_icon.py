"""Present job labels and locally packaged Square Enix artwork in offline reports."""

import re
from base64 import b64encode
from functools import cache
from importlib.resources import files


_ASSETS = files("raid_analysis.reporting").joinpath("assets")


@cache
def _png_uri(filename: str) -> str:
    encoded = b64encode(_ASSETS.joinpath(filename).read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def raid_icon_uri() -> str:
    return _png_uri("undertaking-duty.png")


@cache
def _job_names() -> frozenset[str]:
    # The Fan Kit filenames match the FF Logs combatant subtype identifiers.
    return frozenset(asset.name.removeprefix("job-").removesuffix(".png")
                     for asset in _ASSETS.iterdir()
                     if asset.name.startswith("job-") and asset.name.endswith(".png"))


def job_icon_uri(job: str) -> str | None:
    if job in _job_names():
        return _png_uri(f"job-{job}.png")
    return None


def job_label(job: str | None) -> str:
    """Display the FF Logs job subtype in a player-facing label."""
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", job) if job else "Unknown job"
