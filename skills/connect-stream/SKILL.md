---
name: connect-stream
description: Connect the user's Stream ring to Hermes. Use when they ask to connect, set up, or fix Stream, their ring, or the Stream webhook.
---

# Connect Stream to Hermes

Stream is a voice ring. Once connected, everything the user says to Stream reaches you, and your
answers land as notes in their Stream "Hermes" folder. Walk them through it in plain words, one step
at a time, doing every step you can yourself. Keep each message short; they may be holding a phone.

## Steps

1. **Check where things stand.** Call `stream_setup_status` and skip whatever is already done. Call
   it again after each step below.

2. **One command they run themselves.** Two things need the user's own hands in a terminal, so
   never run these yourself: allowing this plugin to use their Stream connection (only they may
   grant it), and connecting Stream (its sign-in needs a real terminal and their browser).
   - If `plugin_may_use_stream` is false, run the `mcp_list_command` yourself to see whether a
     server named `stream` is already connected. If it is, give them only the `allow_command`. If
     not, give them one line: the `allow_command`, then ` && `, then the `connect_command`.
   - If only `stream_connected` is false, give them the `connect_command`, or the
     `reconnect_command` if Stream was connected before and stopped working.

   Put the command alone in a fenced code block, on one line, with no indentation, so it copies
   cleanly. Around it, say: "Open a new terminal window and run this. It lets the Stream plugin
   save my answers to your Stream folder, then opens Stream's approval page in your browser.
   Approve it there. After the browser says the authorization worked, the terminal can stay
   silent for several minutes before it continues; leave both open and don't type anything.
   If the terminal asks which tools to enable, enable all. Tell me when it's back at the prompt."

   Run the command on the machine Hermes runs on. If they reach that machine over SSH, no browser
   opens: the terminal prints a link instead. They open it on their own computer and approve, the
   browser then shows a connection error, and they copy the whole address from the address bar
   and paste it into the terminal.

3. **Check it worked.** Call `stream_setup_status`. If it still reports a problem, show them the
   error in a sentence and have them run the same command again; a sign-in that timed out is safe
   to repeat.

4. **The folder.** Call `stream_setup_folder`. It creates their Hermes folder, or fixes its
   instruction, so Stream answers "Sent to Hermes." when they talk to you. Tell them which
   happened, going by `folder_state`: you created a new Hermes folder in Stream, you updated the
   instruction of the one they had, or it was already set up.

5. **A permanent public HTTPS address for this machine.** Stream's phone app posts to it, and it
   must reach local port 8655 (`local_port` in the status). It has to stay the same across
   restarts and reboots: if it changes, the ring silently stops reaching you until the new address
   is pasted into Stream. So do not use a Cloudflare quick tunnel (`cloudflared tunnel --url`, a
   trycloudflare.com address), even to try things out, and never start one yourself.
   Ask whether they already have a permanent address forwarding to this machine. If not, find the
   easiest one for them and help set it up, asking before you run anything:
   - **Tailscale Funnel**, if Tailscale is on this machine: `tailscale funnel --bg 8655` gives
     `https://<machine>.<tailnet>.ts.net`, keeps it across reboots, and costs nothing. On macOS
     the command may only exist as `/Applications/Tailscale.app/Contents/MacOS/Tailscale`; check
     there before deciding Tailscale is missing. Funnel may need enabling once in their Tailscale
     admin console; the command prints the link. `tailscale funnel status` shows the address.
   - **A Cloudflare named tunnel**, if they have a domain on Cloudflare.
   - **ngrok with a static domain** (free accounts get one).
   - **Their own reverse proxy or server.**
   If they have none of these, recommend installing Tailscale; it is the shortest path.

6. **Restart Hermes' gateway.** If `webhook_listener_running` is false, the plugin starts listening
   only after a restart. Ask them to run the `listener_starts_after` command from the status in
   their other terminal. If you are talking to them through a messaging app instead of a terminal,
   that restart ends this chat: tell them to come back and say "continue connecting Stream".

7. **Check the address.** Call `stream_check_address` with their address. It confirms the address
   reaches this plugin and returns the full `webhook_url`, which it saves. If it fails, fix the
   forwarding before going on; do not send them to the phone with an address that hasn't passed.

8. **Point Stream at it.** The `webhook_url` has to get onto their phone, exactly as returned.
   When `stream_check_address` reports `saved_as_note_in_stream`, tell them: "I saved the webhook
   URL as a note in your Hermes folder. In the Stream app, open it under Artifacts, copy the URL,
   then go to Settings → Developer → Webhook and paste it." Otherwise give them the `webhook_url`
   alone in a fenced code block. Then they turn on Send interactions and Sign requests.

9. **The signing secret, in a terminal, never in this chat.** Stream shows a signing secret under
   Sign requests. It must not be pasted to you: this chat is stored and sent to a model. If they
   paste it anyway, tell them to tap Regenerate in Stream and use the new one. Have them tap Copy
   in Stream, then run the `save_secret_command` from the status in a terminal on this machine and
   paste it there (nothing shows as they paste), then run the `secret_takes_effect_after` command.
   The same warning as step 6 applies to that restart. Check `signing_secret_saved` afterwards.

10. **Try it.** They say "Hermes, can you hear me?" to their ring. Stream itself answers "Sent to
   Hermes", and your answer appears in the Hermes folder in Stream a few seconds later. You cannot
   see ring traffic from this chat: call `stream_setup_status` and read `ring_last_got_through`
   and `reply_last_saved` to tell them whether it arrived, instead of guessing.

## Good to know

- You answer whenever they name you, spoken to you ("Hermes, …") or passed on ("ask Hermes…"); anything else they say to Stream gets [SILENT].
  They can change that rule with the plugin's `STREAM_INSTRUCTION` setting.
- Stream asks them to approve the connection again after 90 days, or 30 days without use. When your
  answers stop arriving, check `stream_setup_status` and have them run the `reconnect_command`.
