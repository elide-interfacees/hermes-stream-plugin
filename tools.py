"""Tools Hermes uses to connect the user's Stream ring, following the connect-stream skill."""

import asyncio
import json
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from . import stream_mcp
from .adapter import LISTENER_HEADER, WEBHOOK_PATH, _secret, signing_secret, webhook_port
from .session import load_session, save_session
from .stream_mcp import DEFAULT_FOLDER_TITLE, PROD_MCP_URL, STREAM_MCP_SERVER

# A Cloudflare quick tunnel reports its address on the first free local metrics port in this range.
QUICK_TUNNEL_METRICS_PORTS = range(20241, 20246)
QUICK_TUNNEL_WARNING = (
    "A Cloudflare quick tunnel is running. Its address changes whenever it restarts, and the ring "
    "stops reaching Hermes until the new address is pasted into Stream. Use a permanent address."
)


def _schema(
    name: str, description: str, properties: dict[str, Any], required=None
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


async def _quick_tunnel_running(http: httpx.AsyncClient) -> bool:
    for port in QUICK_TUNNEL_METRICS_PORTS:
        try:
            if (
                (await http.get(f"http://127.0.0.1:{port}/quicktunnel", timeout=1.0))
                .json()
                .get("hostname")
            ):
                return True
        except (httpx.HTTPError, ValueError):
            continue
    return False


def _ago(unix_ts) -> str:
    if not unix_ts:
        return "never"
    seconds = max(0, int(time.time()) - int(unix_ts))
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            return f"{seconds // size} {unit}{'s' if seconds // size != 1 else ''} ago"
    return "just now"


async def _listening(port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", port), 1.0
        )
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    return True


def _folder_title() -> str:
    return _secret("STREAM_FOLDER_TITLE", DEFAULT_FOLDER_TITLE)


# `hermes mcp add` counts the user's time on Stream's approval page against its connect timeout.
CONNECT_TIMEOUT_S = 300


def connect_command() -> str:
    url = _secret("STREAM_MCP_URL", PROD_MCP_URL)
    return (
        f"{stream_mcp.hermes_command()} mcp add {STREAM_MCP_SERVER} --url {url} --auth oauth "
        f"--connect-timeout {CONNECT_TIMEOUT_S}"
    )


def reconnect_command() -> str:
    return f"{stream_mcp.hermes_command()} mcp login {STREAM_MCP_SERVER}"


def restart_command() -> str:
    return f"{stream_mcp.hermes_command()} gateway restart"


def save_secret_command() -> str:
    return f"{stream_mcp.hermes_command()} stream setup"


async def _stream_state() -> dict[str, Any]:
    """Whether the plugin may use the user's Stream connection, whether it works, and the folder."""
    title = _folder_title()
    try:
        folder = await stream_mcp.find_folder(title)
    except stream_mcp.StreamMcpNotAllowed:
        return {
            "plugin_may_use_stream": False,
            "allow_command": stream_mcp.allow_command(),
            "connect_command": connect_command(),
            "mcp_list_command": f"{stream_mcp.hermes_command()} mcp list",
        }
    except stream_mcp.StreamMcpError as e:
        return {
            "plugin_may_use_stream": True,
            "stream_connected": False,
            "stream_error": str(e),
            "connect_command": connect_command(),
            "reconnect_command": reconnect_command(),
        }
    ready = bool(folder) and stream_mcp.is_forwarding_instruction(
        str(folder.get("instruction") or ""), title
    )
    return {
        "plugin_may_use_stream": True,
        "stream_connected": True,
        "folder_exists": bool(folder),
        "folder_ready": ready,
    }


STATUS_SCHEMA = _schema(
    "stream_setup_status",
    "Where the Stream ring connection stands: whether this plugin may use the user's Stream connection "
    "and whether Stream is connected to Hermes (with the commands the user runs in a terminal for "
    "each), whether the Hermes folder exists and is set up, the public address saved for Stream's "
    "webhook, whether Stream's signing secret is saved (with the command the user runs in a terminal to "
    "save it), the local port the address must reach, whether "
    "the plugin is listening on it, and when the ring last got through and a reply was last saved. A "
    "chat with the user cannot see ring traffic; this is how to tell whether it is arriving.",
    {},
)


async def handle_status(args: dict[str, Any], **_kw) -> str:
    async with httpx.AsyncClient(timeout=30.0) as http:
        quick_tunnel = await _quick_tunnel_running(http)
    port = webhook_port()
    listening = await _listening(port)
    session = load_session()
    secret_saved = bool(signing_secret())
    status: dict[str, Any] = {
        **await _stream_state(),
        "folder": _folder_title(),
        "public_address": session.get("public_address", ""),
        "signing_secret_saved": secret_saved,
        "local_port": port,
        "webhook_listener_running": listening,
        "ring_last_got_through": _ago(session.get("last_request_at")),
        "reply_last_saved": _ago(session.get("last_reply_saved_at")),
    }
    if not secret_saved:
        status["save_secret_command"] = save_secret_command()
        status["secret_takes_effect_after"] = restart_command()
    if not listening:
        status["listener_starts_after"] = restart_command()
    if quick_tunnel:
        status["warning"] = QUICK_TUNNEL_WARNING
    return json.dumps(status)


ADDRESS_SCHEMA = _schema(
    "stream_check_address",
    "Check that the user's permanent public HTTPS address reaches this plugin's listener, and save the "
    "full webhook URL (returned as webhook_url) that goes into the Stream app. Run it once the listener "
    "is running. Refuses trycloudflare.com quick-tunnel addresses, which change on every restart.",
    {
        "address": {
            "type": "string",
            "description": "The https:// address. Without a path, the plugin's own webhook path is added.",
        }
    },
    required=["address"],
)


def webhook_url(address: str) -> str:
    """The one URL that is checked, saved and pasted into Stream; empty when it isn't an https address."""
    parts = urlsplit(address.strip())
    if parts.scheme.lower() != "https" or not parts.hostname:
        return ""
    path = parts.path.rstrip("/") or WEBHOOK_PATH
    return urlunsplit(("https", parts.netloc.lower(), path, "", ""))


async def handle_check_address(args: dict[str, Any], **_kw) -> str:
    address = webhook_url(str(args.get("address") or ""))
    if not address:
        return json.dumps(
            {"ok": False, "error": "Stream only posts to https:// addresses."}
        )
    if (urlsplit(address).hostname or "").endswith(".trycloudflare.com"):
        return json.dumps({"ok": False, "error": QUICK_TUNNEL_WARNING})
    port = webhook_port()
    if not await _listening(port):
        return json.dumps(
            {
                "ok": False,
                "error": "The plugin isn't listening yet.",
                "run_first": restart_command(),
            }
        )
    name, value = next(iter(LISTENER_HEADER.items()))
    try:
        async with httpx.AsyncClient(timeout=15.0) as http:
            response = await http.post(address, content=b"{}")
    except httpx.HTTPError as e:
        return json.dumps({"ok": False, "error": f"Nothing answered at {address}: {e}"})
    if response.headers.get(name) != value:
        return json.dumps(
            {
                "ok": False,
                "error": f"{address} answered (HTTP {response.status_code}), but not from this plugin. "
                f"It must forward to local port {port}.",
            }
        )
    save_session(public_address=address)
    return json.dumps(
        {
            "ok": True,
            "webhook_url": address,
            "saved_as_note_in_stream": await _note_address(address),
        }
    )


async def _note_address(address: str) -> bool:
    """Files the address in the user's folder, so they can copy it on the phone that needs it."""
    try:
        folder_id, _ = await stream_mcp.ensure_folder(_folder_title())
        await stream_mcp.save_note(
            folder_id,
            "Webhook URL for Hermes (Settings → Developer → Webhook)",
            address,
        )
    except stream_mcp.StreamMcpError:
        return False
    return True


FOLDER_SCHEMA = _schema(
    "stream_setup_folder",
    "Create the Stream folder Hermes' replies go to, or fix its instruction so Stream answers "
    '"Sent to Hermes." when the user talks to Hermes. Needs Stream connected and this plugin allowed '
    "to use the connection; stream_setup_status says which is missing.",
    {},
)


async def handle_folder(args: dict[str, Any], **_kw) -> str:
    title = _folder_title()
    try:
        _, state = await stream_mcp.ensure_folder(title, fix_instruction=True)
    except stream_mcp.StreamMcpNotAllowed:
        return json.dumps(
            {
                "ok": False,
                "needs_permission": True,
                "allow_command": stream_mcp.allow_command(),
            }
        )
    except stream_mcp.StreamMcpError as e:
        return json.dumps(
            {"ok": False, "error": str(e), "connect_command": connect_command()}
        )
    return json.dumps({"ok": True, "folder": title, "folder_state": state})


TOOLS = (
    ("stream_setup_status", STATUS_SCHEMA, handle_status, "💍"),
    ("stream_setup_folder", FOLDER_SCHEMA, handle_folder, "📁"),
    ("stream_check_address", ADDRESS_SCHEMA, handle_check_address, "🌐"),
)
