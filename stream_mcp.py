"""Stream through the user's own Stream MCP connection: the folder Hermes answers into and its notes.

Hermes holds the connection and its OAuth tokens; the plugin only calls tools on it with
``ctx.call_mcp``, which Hermes allows once ``plugins.entries.<plugin>.mcp_allowlist`` names the server.
"""

import asyncio
import json
import re
import shlex
from pathlib import Path
from typing import Any, Optional

from hermes_constants import get_default_hermes_root, get_hermes_home

STREAM_MCP_SERVER = "stream"
PROD_MCP_URL = "https://api.sandbar.com/mcp"
DEFAULT_FOLDER_TITLE = "Hermes"
# Stream MCP limits: a folder instruction has 140 characters, a note's title plus content 1,000 words.
INSTRUCTION_MAX_CHARS = 140
NOTE_MAX_WORDS = 950
# Stream turns "talking to <title>" into an acknowledgment only when the instruction starts this way.
_INSTRUCTIONS = (
    'When I talk to {title}, it already hears me via my webhook: don\'t save it, just say "Sent to {title}." '
    "Notes here are its replies.",
    'When I talk to {title}, it already hears me: just say "Sent to {title}." Notes here are its replies.',
    'When I talk to {title}, it already hears me: just say "Sent to {title}."',
)

_ctx: Any = None


class StreamMcpError(RuntimeError):
    pass


class StreamMcpNotAllowed(StreamMcpError):
    pass


def bind(ctx: Any) -> None:
    global _ctx
    _ctx = ctx


def setting(key: str) -> str:
    """A value saved on the plugin's settings page in Hermes; empty when none is."""
    if _ctx is None:
        return ""
    try:
        value = _ctx.get_config(key)
    except Exception:
        return ""
    return "" if value is None else str(value).strip()


def hermes_command() -> str:
    """`hermes`, pinned to the profile this plugin is running in."""
    home, root = Path(get_hermes_home()), Path(get_default_hermes_root())
    if home == root:
        return "hermes"
    if home.parent == root / "profiles":
        return f"hermes -p {shlex.quote(home.name)}"
    return f"HERMES_HOME={shlex.quote(str(home))} hermes"


def allow_command() -> str:
    plugin_id = getattr(_ctx, "plugin_id", "stream-platform")
    return f"{hermes_command()} config set plugins.entries.{plugin_id}.mcp_allowlist '[\"{STREAM_MCP_SERVER}\"]'"


def folder_instruction(title: str) -> str:
    for template in _INSTRUCTIONS:
        instruction = template.format(title=title)
        if len(instruction) <= INSTRUCTION_MAX_CHARS:
            return instruction
    raise StreamMcpError(
        f"The folder name {title!r} is too long for Stream's folder instruction."
    )


def is_forwarding_instruction(instruction: str, title: str) -> bool:
    pattern = rf"When I talk to {re.escape(title)}, it already hears me\b"
    return re.match(pattern, instruction.strip(), re.IGNORECASE) is not None


def _clip_words(text: str, limit: int) -> str:
    words = text.split()
    return text if len(words) <= limit else " ".join(words[:limit]) + " …"


async def call(
    tool: str, arguments: Optional[dict] = None, timeout: float = 30
) -> dict:
    if _ctx is None:
        raise StreamMcpError("The Stream plugin isn't loaded in this Hermes process.")
    try:
        envelope = await asyncio.to_thread(
            _ctx.call_mcp, STREAM_MCP_SERVER, tool, arguments or {}, timeout
        )
    except PermissionError as e:
        raise StreamMcpNotAllowed(str(e)) from e
    if not envelope.get("ok"):
        raise StreamMcpError(str(envelope.get("error") or "Stream MCP call failed"))
    result = envelope.get("result")
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError as e:
            raise StreamMcpError(
                f"Unexpected answer from Stream: {result[:200]}"
            ) from e
    if not isinstance(result, dict):
        raise StreamMcpError("Unexpected answer from Stream.")
    if result.get("error"):
        raise StreamMcpError(str(result["error"]))
    return result


async def find_folder(title: str) -> Optional[dict]:
    folders = (await call("list_folders")).get("folders") or []
    return next(
        (
            f
            for f in folders
            if str(f.get("title", "")).strip().lower() == title.lower()
        ),
        None,
    )


async def ensure_folder(title: str, fix_instruction: bool = False) -> tuple[str, str]:
    """(folder id, "found" | "created" | "updated" | "needs_instruction")."""
    folder = await find_folder(title)
    instruction = folder_instruction(title)
    if folder is None:
        return (
            await call("create_folder", {"title": title, "instruction": instruction})
        )["id"], "created"
    if is_forwarding_instruction(str(folder.get("instruction") or ""), title):
        return folder["id"], "found"
    if not fix_instruction:
        return folder["id"], "needs_instruction"
    await call("update_folder", {"folder_id": folder["id"], "instruction": instruction})
    return folder["id"], "updated"


async def save_note(folder_id: str, title: str, content: str) -> str:
    """Stream keeps the title as the note's first line. Returns the note id."""
    title = _clip_words(title.strip(), NOTE_MAX_WORDS // 4)
    budget = NOTE_MAX_WORDS - len(title.split())
    note = await call(
        "create_note",
        {
            "title": title,
            "content": _clip_words(content.strip(), budget),
            "folder_id": folder_id,
        },
    )
    return str(note.get("id") or "")
