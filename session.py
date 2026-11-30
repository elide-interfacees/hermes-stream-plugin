"""What the plugin keeps between runs: the user's webhook address, and when the ring last got through."""

import json
import os
import time
from pathlib import Path

from hermes_constants import get_hermes_home

# Left by versions that signed in to Stream or kept the signing secret themselves; dropped on the next save.
_RETIRED_KEYS = ("refresh_token", "email", "webhook_secret")


def session_path() -> Path:
    return Path(get_hermes_home()) / "stream_session.json"


def load_session() -> dict:
    try:
        return json.loads(session_path().read_text())
    except (OSError, ValueError):
        return {}


def save_session(**fields) -> None:
    session = {
        k: v for k, v in {**load_session(), **fields}.items() if k not in _RETIRED_KEYS
    }
    path = session_path()
    scratch = path.with_suffix(f".{os.getpid()}.tmp")
    scratch.write_text(json.dumps(session))
    scratch.chmod(0o600)
    os.replace(scratch, path)


def legacy_secret() -> str:
    return str(load_session().get("webhook_secret") or "")


RING_LOG_MAX_BYTES = 1_000_000


def ring_log_path() -> Path:
    return Path(get_hermes_home()) / "logs" / "stream-ring.jsonl"


def ring_log(who: str, text: str) -> None:
    """One line per thing said on the ring channel, for `hermes stream watch`."""
    path = ring_log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > RING_LOG_MAX_BYTES:
            path.write_text("".join(path.read_text().splitlines(keepends=True)[-200:]))
        with path.open("a") as out:
            out.write(
                json.dumps({"t": int(time.time()), "who": who, "text": text}) + "\n"
            )
        path.chmod(0o600)
    except OSError:
        pass
