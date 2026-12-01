"""Presentation of pull-relative combat log timestamps."""


def elapsed_clock(milliseconds: int, *, precise: bool = False) -> str:
    minutes, remainder = divmod(abs(milliseconds), 60_000)
    seconds, fraction = divmod(remainder, 1_000)
    sign = "−" if milliseconds < 0 else ""
    duration = f"{sign}{minutes}:{seconds:02d}"
    return f"{duration}.{fraction:03d}" if precise else duration
