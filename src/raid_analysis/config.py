"""Read FF Logs client credentials only when an online operation needs them."""

import os
from pathlib import Path


class ConfigurationError(ValueError):
    pass


def credentials(path: Path = Path(".env")) -> tuple[str, str]:
    keys = ("FFLOGS_CLIENT_ID", "FFLOGS_CLIENT_SECRET")
    values: dict[str, str] = {}
    if path.is_file():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, separator, value = line.partition("=")
            if not separator:
                raise ConfigurationError(f"Expected KEY=value in {path} on line {number}.")
            key, value = key.strip(), value.strip()
            if key in keys:
                if value.startswith(('"', "'")):
                    if len(value) < 2 or value[-1] != value[0]:
                        raise ConfigurationError(f"Unclosed quote in {path} on line {number}.")
                    value = value[1:-1]
                values[key] = value
    for key in keys:
        if key in os.environ:
            values[key] = os.environ[key]
        if not values.get(key):
            raise ConfigurationError(f"Set {key} in the environment or {path}.")
    return values[keys[0]], values[keys[1]]
