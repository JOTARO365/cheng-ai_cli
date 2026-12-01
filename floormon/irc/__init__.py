"""
floormon.irc — IRC bot, WS↔IRC gateway, and UTF-8 line splitter.

Modules:
  split    — UTF-8-safe byte splitter (≤400 bytes/line, never mid-char)
  session  — SessionVerifier interface + dev stub (FM_DEV_STUB_AUTH)
  bot      — asyncio IRC bot; posts incidents to #alerts, echoes in #it-help
  gateway  — WebSocket↔IRC bridge; session-verified, rate-limited, channel-allowlisted

Wiring to the event bus (floormon/bus.py, T-07) happens at Gate B.
Until Gate B, the bot uses the BusAdapter stub.
"""
