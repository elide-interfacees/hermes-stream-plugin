"""Stream channel for Hermes: what the user says to their Stream ring reaches Hermes.

Stream's iPhone webhook POSTs every utterance ({"text", "interaction_id"}, signed with
X-Stream-Signature) to this adapter's local endpoint; the user puts their own HTTPS in front of it
(Tailscale Funnel, a Cloudflare tunnel, a reverse proxy). Each utterance becomes a message in one
Hermes conversation, whose system prompt carries the user's channel instruction ("only respond when I
say your name"), so Hermes answers or stays [SILENT]; `prefix`/`mention` instead drop utterances
without a trigger name before Hermes sees them. An answer becomes a note in the user's Stream folder,
saved through their Stream MCP connection, so Stream can read it back.

Optional settings: STREAM_FILTER (instruction | prefix | mention | all, default instruction),
STREAM_INSTRUCTION, STREAM_TRIGGERS (default Hermes), STREAM_WEBHOOK_PORT (default 8655),
STREAM_FOLDER_TITLE (default Hermes).
"""

import asyncio
import dataclasses
import hashlib
import hmac
import logging
import re
import time
from typing import Any, Optional

from aiohttp import web

from gateway.config import Platform, PlatformConfig
from gateway.platforms._shared import coerce_port, get_scoped_secret
from gateway.platforms.base import BasePlatformAdapter, SendResult
from gateway.platforms.event import MessageEvent, MessageType
from gateway.platforms.helpers import MessageDeduplicator
from gateway.response_filters import is_intentional_silence_response

from . import stream_mcp
from .session import legacy_secret, ring_log, save_session
from .stream_mcp import DEFAULT_FOLDER_TITLE

logger = logging.getLogger(__name__)

WEBHOOK_PATH = "/stream/webhook"
DEFAULT_WEBHOOK_PORT = 8655
CHAT_ID = "ring"
SAID_KEPT = 50
# Hermes closes the text of a turn it could not carry out with one of these sentences. There is no
# flag for it on the message an adapter receives.
FAILED_TURN_MARKS = (
    "Your request was not processed.",
    "This turn did not complete.",
    "An automated delivery was interrupted",
)
COULD_NOT_ANSWER = "I couldn't answer just now. Check that Hermes is running and has credit, then ask again."
# Stream's reply is recorded moments around the webhook; look a few times before going without it.
STREAM_REPLY_LOOKS = 3
STREAM_REPLY_WINDOW_S = 180
SIGNATURE_MAX_AGE_S = 300
DEFAULT_INSTRUCTION = (
    'Answer when the message is for you, and only then. Stream answering "Sent to Hermes." means it '
    "passed the message on to you and the user is waiting: always answer those, even if your name looks "
    'wrong or missing (their speech is transcribed, and "Hermes" is often misheard as "Permis", '
    '"Hermies" or another name). "Ask Hermes that" or "ask it" means what they said to Stream just '
    "before, which you heard: answer that. When Stream answered the message itself, it was not for you "
    "unless they were plainly talking to you. When no Stream answer is shown, go by whether they named you."
)
SECRET_ENV = "STREAM_WEBHOOK_SECRET"
# Lets setup tell this listener apart from anything else answering at the user's public address.
LISTENER_HEADER = {"X-Stream-Plugin": "hermes"}


# Also editable on the plugin's settings page in Hermes, which wins over the environment.
SETTINGS = {
    "STREAM_INSTRUCTION": "instruction",
    "STREAM_FILTER": "filter",
    "STREAM_TRIGGERS": "triggers",
}


def _secret(name: str, default: str = "") -> str:
    saved = stream_mcp.setting(SETTINGS[name]) if name in SETTINGS else ""
    return saved or (get_scoped_secret(name, default) or default).strip()


def check_requirements() -> bool:
    return True


# A secret adopted from an earlier version's file, until Hermes serves it from its own keys.
_adopted_secret = ""


def signing_secret() -> str:
    return _secret(SECRET_ENV) or _adopted_secret


def webhook_port() -> int:
    return coerce_port(_secret("STREAM_WEBHOOK_PORT"), DEFAULT_WEBHOOK_PORT)


def _is_silent(text: str) -> bool:
    """Empty, or opening with a silence marker: Hermes can add a one-time tip after the marker."""
    first_line = text.strip().partition("\n")[0].strip()
    return not first_line or is_intentional_silence_response(first_line)


def signature_valid(raw_body: bytes, header: str, secret: str, now: float) -> bool:
    parts = dict(
        (key.strip(), value.strip())
        for key, _, value in (part.partition("=") for part in header.split(","))
    )
    t, v1 = parts.get("t", ""), parts.get("v1", "")
    if not (t.isascii() and t.isdigit()) or abs(now - int(t)) > SIGNATURE_MAX_AGE_S:
        return False
    expected = hmac.new(
        secret.encode(), f"{t}.".encode() + raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected.encode(), v1.encode())


def meant_for_hermes(text: str, mode: str, triggers: list[str]) -> bool:
    """The plugin's own pre-filter; in instruction mode every utterance reaches Hermes, which decides."""
    if mode in ("all", "instruction"):
        return True
    names = "|".join(re.escape(name) for name in triggers)
    pattern = rf"^\W*(?:{names})\b" if mode == "prefix" else rf"\b(?:{names})\b"
    return re.search(pattern, text, re.IGNORECASE) is not None


def _same_words(a: str, b: str) -> bool:
    return " ".join(a.casefold().split()) == " ".join(b.casefold().split())


def platform_hint() -> str:
    hint = (
        "You are hearing the user through their Stream ring. They are talking to Stream, the ring's own "
        "assistant, and everything they say to it reaches you too, each message followed by what Stream "
        "answered when that is known. Your reply is saved as a note in Stream and read aloud: one to "
        "three short plain sentences, no lists, no markdown. Stream looks after their notes, lists and "
        "reminders: a request to save, add, create or remind is Stream's, even when it mentions you. Use "
        "your Stream tools only when they ask you yourself to look something up or change it in Stream."
    )
    if _secret("STREAM_FILTER", "instruction").lower() != "instruction":
        return hint
    return (
        f"{hint} {_secret('STREAM_INSTRUCTION', DEFAULT_INSTRUCTION)} "
        "When a message isn't for you, reply with exactly [SILENT]."
    )


class StreamAdapter(BasePlatformAdapter):
    def __init__(self, config: PlatformConfig):
        super().__init__(config=config, platform=Platform("stream"))
        self._folder_title = _secret("STREAM_FOLDER_TITLE", DEFAULT_FOLDER_TITLE)
        self._port = webhook_port()
        self._filter = _secret("STREAM_FILTER", "instruction").lower()
        self._triggers = [
            name.strip()
            for name in _secret("STREAM_TRIGGERS", "Hermes").split(",")
            if name.strip()
        ]
        self._folder_id: Optional[str] = None
        self._last_said = ""
        self._said: dict[str, str] = {}
        self._stream_said: dict[str, str] = {}
        self._runner: Optional[web.AppRunner] = None
        self._turns: set[asyncio.Task] = set()
        self._replies = 0
        self._replies_before: dict[str, int] = {}
        self._dedup = MessageDeduplicator(max_size=1000, ttl_seconds=3600)

    async def connect(self, *, is_reconnect: bool = False) -> bool:
        _adopt_legacy_secret()
        if not signing_secret():
            logger.warning(
                "[stream] no signing secret yet: run `hermes stream setup`, then restart the gateway"
            )
        app = web.Application()
        app.router.add_post(WEBHOOK_PATH, self._on_webhook)
        app.router.add_post("/", self._on_webhook)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", self._port).start()
        self._mark_connected()
        self._wire_plugin_handlers(None)
        logger.info(
            "[stream] listening on http://127.0.0.1:%d%s; filter=%s; replies go to folder %r",
            self._port,
            WEBHOOK_PATH,
            self._filter,
            self._folder_title,
        )
        return True

    async def disconnect(self) -> None:
        self._running = False
        self._mark_disconnected()
        for task in self._turns:
            task.cancel()
        if self._runner:
            await self._runner.cleanup()
        logger.info("[stream] disconnected")

    async def send(
        self,
        chat_id: str,
        content: str,
        reply_to: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> SendResult:
        """What Hermes says on this channel becomes a note in the folder, under what the user said."""
        # Mid-turn status lines would each become a note; everything else is a delivery.
        if (metadata or {}).get("_interim_send"):
            return SendResult(success=True)
        if _is_silent(content):
            return SendResult(success=True)
        if any(mark in content for mark in FAILED_TURN_MARKS):
            logger.error(
                "[stream] Hermes could not carry out a turn: %s",
                content.strip().partition("\n")[0],
            )
            if not self._was_for_hermes(reply_to or ""):
                ring_log("hermes", "(failed; nothing saved)")
                return SendResult(success=True)
            content = COULD_NOT_ANSWER
        try:
            if not await self._ready():
                return SendResult(success=False, error="Stream isn't connected")
            said = (
                self._said.get(reply_to or "")
                or self._last_said
                or content.strip().partition("\n")[0]
            )
            note_id = await self._save(said, f"{self._folder_title}: {content.strip()}")
        except Exception as e:
            logger.error("[stream] could not save the reply to Stream: %s", e)
            return SendResult(success=False, error=str(e))
        save_session(last_reply_saved_at=int(time.time()))
        ring_log("hermes", content.strip())
        self._replies += 1
        logger.info("[stream] saved Hermes' reply to %r as note %s", said[:60], note_id)
        return SendResult(success=True, message_id=note_id)

    async def _ready(self) -> bool:
        """Finds or creates the folder once Stream is connected (setup can finish after the gateway starts)."""
        if self._folder_id:
            return True
        try:
            self._folder_id, state = await stream_mcp.ensure_folder(self._folder_title)
        except stream_mcp.StreamMcpError as e:
            logger.warning("[stream] could not reach the user's Stream folder: %s", e)
            return False
        if state == "needs_instruction":
            logger.warning(
                "[stream] the %r folder's instruction isn't the one Stream needs to say \"Sent to %s.\"; "
                "ask Hermes to connect your Stream ring to fix it",
                self._folder_title,
                self._folder_title,
            )
        return True

    async def _save(self, title: str, content: str) -> str:
        try:
            return await stream_mcp.save_note(self._folder_id, title, content)
        except stream_mcp.StreamMcpError as e:
            if "not found" not in str(e).lower():
                raise
        # The folder was deleted or archived in Stream since it was cached.
        self._folder_id = None
        if not await self._ready():
            raise stream_mcp.StreamMcpError("Stream isn't connected")
        return await stream_mcp.save_note(self._folder_id, title, content)

    async def on_processing_start(self, event: MessageEvent) -> None:
        self._replies_before[event.message_id or ""] = self._replies

    async def on_processing_complete(self, event: MessageEvent, outcome) -> None:
        """A turn that ended without a saved reply was Hermes staying silent (or failing); show it."""
        before = self._replies_before.pop(event.message_id or "", None)
        if before is not None and self._replies == before:
            ring_log(
                "hermes",
                ""
                if getattr(outcome, "name", "") == "SUCCESS"
                else "(couldn't answer)",
            )

    def _was_for_hermes(self, interaction_id: str) -> bool:
        stream_said = self._stream_said.get(interaction_id, "")
        if stream_said:
            return stream_said.casefold().startswith(
                f"sent to {self._folder_title}".casefold()
            )
        return meant_for_hermes(
            self._said.get(interaction_id, self._last_said), "mention", self._triggers
        )

    async def get_chat_info(self, chat_id: str) -> dict[str, Any]:
        return {"name": self._folder_title, "type": "dm"}

    async def _on_webhook(self, request: web.Request) -> web.Response:
        """Answer the phone at once (it waits 5 s, once); Hermes' turn runs in the background."""
        received = time.time()
        raw = await request.read()
        secret = signing_secret()
        if not secret:
            logger.warning(
                "[stream] got a request before setup finished: run `hermes stream setup`, then restart the gateway"
            )
            return web.Response(status=401, headers=LISTENER_HEADER)
        if not signature_valid(
            raw, request.headers.get("X-Stream-Signature", ""), secret, received
        ):
            logger.warning(
                "[stream] rejected a request with a missing or bad signature"
            )
            return web.Response(status=401, headers=LISTENER_HEADER)
        try:
            payload = await request.json()
        except ValueError:
            return web.Response(status=400)
        if not isinstance(payload, dict):
            return web.Response(status=400)
        save_session(last_request_at=int(received))
        text = str(payload.get("text") or "").strip()
        interaction_id = str(payload.get("interaction_id") or "")
        if not text or (interaction_id and self._dedup.is_duplicate(interaction_id)):
            return web.Response(status=200)
        if not meant_for_hermes(text, self._filter, self._triggers):
            logger.info(
                "[stream] dropped an utterance not meant for Hermes (%d chars)",
                len(text),
            )
            return web.Response(status=200)
        ring_log("you", text)
        # A sender that already knows Stream's reply can include it and save the lookup.
        stream_said = str(payload.get("reply") or "").strip()
        task = asyncio.create_task(
            self._hand_to_hermes(text, interaction_id, received, stream_said)
        )
        self._turns.add(task)
        task.add_done_callback(self._turns.discard)
        return web.Response(status=200)

    async def _what_stream_said(self, text: str, received: float) -> str:
        """Stream's own reply to this utterance, for Hermes to read; empty when it can't be found."""
        for look in range(STREAM_REPLY_LOOKS):
            if look:
                await asyncio.sleep(1)
            try:
                recent = await stream_mcp.call(
                    "get_recent_interactions", {"days": 1, "limit": 5}
                )
            except Exception as e:
                logger.warning("[stream] could not read what Stream answered: %s", e)
                return ""
            for interaction in recent.get("interactions") or []:
                age = received - float(interaction.get("requestReceivedAtUnix") or 0)
                reply = str(interaction.get("outputText") or "").strip()
                if (
                    reply
                    and -5 <= age <= STREAM_REPLY_WINDOW_S
                    and _same_words(str(interaction.get("inputText") or ""), text)
                ):
                    return reply
        return ""

    async def _hand_to_hermes(
        self, text: str, interaction_id: str, received: float, stream_said: str = ""
    ) -> None:
        self._last_said = text
        if interaction_id:
            self._said[interaction_id] = text
            while len(self._said) > SAID_KEPT:
                self._said.pop(next(iter(self._said)))
        source = self.build_source(
            chat_id=CHAT_ID,
            chat_name=self._folder_title,
            chat_type="dm",
            user_id=CHAT_ID,
            user_name="Stream ring",
        )
        # Most of what the user says to Stream isn't for Hermes, so [SILENT] must stand without the
        # gateway's "no reply" notice, and spoken words must never be read as gateway commands.
        stream_said = stream_said or await self._what_stream_said(text, received)
        if interaction_id:
            self._stream_said[interaction_id] = stream_said
            while len(self._stream_said) > SAID_KEPT:
                self._stream_said.pop(next(iter(self._stream_said)))
        event = MessageEvent(
            text=f'{text}\n\n[Stream answered: "{stream_said}"]'
            if stream_said
            else text,
            message_type=MessageType.TEXT,
            source=source,
            message_id=interaction_id or None,
            allow_gateway_control=False,
            reply_expected=False,
        )
        # A long-running conversation keeps the prompt it started with; this one is read on every turn.
        if hasattr(event, "channel_prompt"):
            event.channel_prompt = platform_hint()
        try:
            await self.handle_message(event)
        except Exception as e:
            logger.error("[stream] could not hand the utterance to Hermes: %s", e)


def _adopt_legacy_secret() -> None:
    """Earlier versions kept the signing secret in the plugin's own file; Hermes holds it now."""
    global _adopted_secret
    secret = legacy_secret()
    if not secret:
        return
    if not signing_secret():
        from hermes_cli.config import save_env_value

        save_env_value(SECRET_ENV, secret)
        _adopted_secret = secret
    save_session()


def register(ctx) -> None:
    from pathlib import Path

    from gateway.platform_registry import PlatformEntry

    from . import cli, tools

    stream_mcp.bind(ctx)
    if hasattr(ctx, "register_redaction_patterns"):
        ctx.register_redaction_patterns([r"swh_[A-Za-z0-9_-]{8,}"])
    for name, schema, handler, emoji in tools.TOOLS:
        ctx.register_tool(
            name=name,
            toolset="stream_setup",
            schema=schema,
            handler=handler,
            is_async=True,
            emoji=emoji,
        )
    ctx.register_skill(
        "connect-stream",
        Path(__file__).parent / "skills" / "connect-stream" / "SKILL.md",
        description="Connect the user's Stream ring to Hermes, step by step",
    )
    ctx.register_cli_command(
        name="stream",
        help="Connect Hermes to your Stream ring",
        setup_fn=cli.register_cli,
        handler_fn=cli.dispatch,
    )
    platform = dict(
        name="stream",
        label="Stream",
        adapter_factory=lambda cfg: StreamAdapter(cfg),
        check_fn=check_requirements,
        is_connected=lambda cfg: True,
        env_enablement_fn=lambda: {},
        install_hint="needs aiohttp, which Hermes installs with this plugin",
        dashboard_description="Talk to Hermes from your Stream ring.",
        emoji="💍",
        platform_hint=platform_hint(),
    )
    # Older Hermes versions reject register_platform arguments they don't know.
    known = {field.name for field in dataclasses.fields(PlatformEntry)}
    # trusted_inbound: every request is signed by the user's own Stream app. display_tier minimal: tool
    # progress and interim messages would each become a note.
    for key, value in (("trusted_inbound", True), ("display_tier", "minimal")):
        if key in known:
            platform[key] = value
    ctx.register_platform(**platform)
