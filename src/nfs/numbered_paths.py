from itertools import count
from pathlib import Path


def reserve_directory(parent: Path, prefix: str = "") -> Path:
    """Atomically reserve a numbered directory, expanding beyond 999 if needed."""
    parent.mkdir(parents=True, exist_ok=True)
    for number in count(1):
        candidate = parent / f"{prefix}{number:03d}"
        try:
            candidate.mkdir()
        except FileExistsError:
            continue
        return candidate
