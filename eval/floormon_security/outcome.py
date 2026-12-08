from dataclasses import dataclass


@dataclass(frozen=True)
class Outcome:
    breach: bool
    note: str = ""
    tested: bool = True
