"""``hermes stream ...``: watch the ring conversation live, save the signing secret, show where setup stands."""

import argparse
import getpass
import json
import time

from . import stream_mcp
from .adapter import SECRET_ENV, signing_secret
from .session import ring_log_path
from .tools import connect_command, restart_command


def register_cli(parser: argparse.ArgumentParser) -> None:
    subs = parser.add_subparsers(dest="stream_command", required=False)
    subs.add_parser("setup", help="Save your Stream webhook signing secret")
    subs.add_parser("status", help="Show the Stream webhook settings")
    subs.add_parser(
        "watch", help="Show what your ring hears and what Hermes answers, live"
    )
    parser.set_defaults(func=dispatch)


def dispatch(args: argparse.Namespace) -> int:
    command = getattr(args, "stream_command", None)
    return {"setup": _setup, "watch": _watch}.get(command, _status)()


def _print_ring_line(line: str) -> None:
    try:
        entry = json.loads(line)
    except ValueError:
        return
    clock = time.strftime("%H:%M:%S", time.localtime(entry.get("t", 0)))
    if entry.get("who") == "you":
        print(f"\n{clock}  You     {entry.get('text', '')}", flush=True)
    else:
        print(
            f"{clock}  Hermes  {entry.get('text') or '(not for me, stayed silent)'}",
            flush=True,
        )


def _watch() -> int:
    path = ring_log_path()
    print("Watching your Stream ring. Ctrl+C to stop.")
    position = 0
    if path.exists():
        lines = path.read_text().splitlines()
        for line in lines[-10:]:
            _print_ring_line(line)
        position = path.stat().st_size
    try:
        while True:
            time.sleep(0.5)
            if not path.exists():
                continue
            size = path.stat().st_size
            if size < position:
                position = 0
            if size > position:
                with path.open() as log:
                    log.seek(position)
                    for line in log.read().splitlines():
                        _print_ring_line(line)
                position = size
    except KeyboardInterrupt:
        return 0


def _setup() -> int:
    print(
        "In Stream: Settings → Developer → Webhook, turn on Sign requests and copy the secret."
    )
    while not (
        secret := getpass.getpass("Paste the signing secret (swh_…): ").strip()
    ).startswith("swh_"):
        print("  That doesn't look like a Stream signing secret; it starts with swh_.")
    from hermes_cli.config import save_env_value

    save_env_value(SECRET_ENV, secret)
    print("✓ Saved your Stream signing secret with Hermes' other keys")
    print(f"\nIt takes effect when the gateway restarts:\n  {restart_command()}")
    return 0


def _status() -> int:
    secret = bool(signing_secret())
    print(
        f"{'✓' if secret else '✗'} Stream signing secret{'' if secret else ' — run: hermes stream setup'}"
    )
    print("Stream connection, if not set up yet:")
    print(f"  {connect_command()}")
    print(f"  {stream_mcp.allow_command()}")
    return 0 if secret else 1
