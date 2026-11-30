# Stream for Hermes

Talk to Hermes from your Stream ring. Stream's iPhone webhook sends what you say to this plugin,
Hermes answers when your channel instruction says so ("only when I say Hermes" by default), and the
answer lands as a note in your Stream **Hermes** folder. Stream reads it back when you ask
"what did Hermes say?", and says "Sent to Hermes" instead of saving what you say to Hermes.

## Set up

1. Install and enable the plugin:

   ```sh
   hermes plugins install elide-interfacees/hermes-stream-plugin --enable
   ```

2. Ask Hermes: **"Connect my Stream ring."** It walks you through it: allowing the plugin to use
   your Stream connection, connecting Stream in your browser, a public HTTPS address for this
   machine that stays the same across restarts (Tailscale Funnel, a Cloudflare named tunnel, ngrok
   with a static domain, or your own server), a gateway restart, and the webhook settings in the
   Stream app.

3. Save Stream's signing secret in a terminal, not in the chat, then restart the gateway:

   ```sh
   hermes stream setup
   hermes gateway restart
   ```

Say "Hermes, …" on your ring and the answer appears in the Hermes folder.

## What it does on your machine

- **Listens locally.** A webhook endpoint on `127.0.0.1:8655`. You choose how it is reached from
  the internet; every request must carry Stream's signature, checked against your signing secret.
- **Talks to Stream.** It reads your last few Stream interactions to show Hermes what Stream
  answered to each thing you said, lists your Stream folders, creates the Hermes folder or updates its
  instruction, saves Hermes' answers as notes there, and saves your webhook address there once during setup. It does this through your Stream MCP
  connection in Hermes, and only after you allow it with
  `hermes config set plugins.entries.stream-platform.mcp_allowlist '["stream"]'`.
- **Keeps a short log of the ring conversation.** What your ring heard and what Hermes answered, in
  `logs/stream-ring.jsonl` under your Hermes home (about the last 1 MB), so `hermes stream watch` can
  show it live. It never leaves your machine.
- **Sends what you say to your model.** With the default `STREAM_FILTER=instruction`, everything you
  say to your ring goes to the model Hermes is configured with, which decides whether it was meant
  for Hermes. `STREAM_FILTER=prefix` or `mention` drops everything without the trigger name on your
  machine first.
- **Stores one secret, with Hermes.** Your Stream webhook signing secret is saved as
  `STREAM_WEBHOOK_SECRET` alongside Hermes' other keys. The plugin holds no Stream sign-in of its
  own. Your webhook address and the time of the last ring request are kept in `stream_session.json`
  under the Hermes home.
- **Two checks during setup.** It posts one empty request to the public address you give it, to
  confirm the address reaches this plugin, and it looks on local ports 20241-20245 for a running
  Cloudflare quick tunnel so it can warn you that its address won't last.
- **No telemetry**, and no other network calls.

## Disconnect

Disabling or removing the plugin does not undo what setup changed elsewhere:

- In the Stream app, turn off Settings → Developer → Webhook.
- In Stream, delete the Hermes folder or clear its instruction. Otherwise Stream keeps answering
  "Sent to Hermes." with nothing listening.
- Remove `STREAM_WEBHOOK_SECRET` from Hermes' keys, and delete `stream_session.json` and
  `logs/stream-ring.jsonl` under the Hermes home.

## Settings

In Hermes Desktop, the plugin's page under Settings → Plugins holds the signing secret and the
settings below. `STREAM_INSTRUCTION` says when Hermes should answer, in your words. `STREAM_FILTER=prefix|mention`
drops utterances without the trigger name before Hermes sees them. See `plugin.yaml` for the rest.
