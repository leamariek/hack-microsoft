"""Loads SPACERACE_* settings from the process env, falling back to the repo's .env file.

Every service imports this so nobody has to export the team token by hand.
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load() -> dict:
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    return {
        "api": os.environ["SPACERACE_API_URL"].rstrip("/"),
        "token": os.environ["SPACERACE_API_TOKEN"],
        "db": os.environ.get("SPACERACE_DB", str(ROOT / "ground" / "match.db")),
    }
