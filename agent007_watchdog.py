"""GitHub-side Agent 007 watchdog. Sends OFFLINE only; never sends ONLINE."""
import json
import os
import time
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

HEALTH_MARKER = "Agent 007 | System Health Monitor"
OFFLINE = "Agent 007 | Reservation Watchdog | OFFLINE"
ONLINE = "Agent 007 | Reservation Watchdog | ONLINE"


def api(path, payload=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request("https://discord.com/api/v10" + path, data=data,
        headers={"Authorization": "Bot " + os.environ["DISCORD_BOT_TOKEN"],
                 "Content-Type": "application/json",
                 "User-Agent": "Agent007-CallReport/1.0"})
    for attempt in range(4):
        try:
            with urlopen(request, timeout=20) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code != 429 or attempt == 3:
                raise RuntimeError(f"Discord API HTTP {exc.code}") from None
            try:
                delay = float(exc.headers.get("Retry-After", "1"))
            except ValueError:
                delay = 1
            time.sleep(max(1, delay))


def history(channel_id):
    before = None
    for _ in range(10):
        params = {"limit": 100}
        if before:
            params["before"] = before
        page = api(f"/channels/{channel_id}/messages?{urlencode(params)}")
        for message in page:
            yield message
        if len(page) < 100:
            return
        before = page[-1]["id"]
    raise RuntimeError("Watchdog history scan limit reached; review channel")


def markers(message):
    return {e.get("footer", {}).get("text") for e in message.get("embeds", [])}


def find_health(channel_id, bot_id):
    return next((message for message in history(channel_id)
        if message.get("author", {}).get("id") == bot_id and HEALTH_MARKER in markers(message)), None)


def latest_state(channel_id, bot_id):
    for message in history(channel_id):
        if message.get("author", {}).get("id") != bot_id:
            continue
        found = markers(message)
        if OFFLINE in found or any(e.get("title") == "⚠️ ВНИМАНИЕ! Agent 007 е OFFLINE" for e in message.get("embeds", [])):
            return OFFLINE
        if ONLINE in found or any(e.get("title") == "🟢 Agent 007 е ONLINE" for e in message.get("embeds", [])):
            return ONLINE
    return None


def fresh(timestamp, now, max_age):
    try:
        dt = datetime.fromisoformat(timestamp)
        age = (now - dt).total_seconds()
        return -30 <= age <= max_age
    except (ValueError, TypeError):
        return False


def assess(message, now, max_age=180):
    if message is None or not fresh(message.get("edited_timestamp") or message.get("timestamp"), now, max_age):
        return "offline"
    for embed in message.get("embeds", []):
        if embed.get("footer", {}).get("text") != HEALTH_MARKER:
            continue
        for field in embed.get("fields", []):
            if field.get("name") != "RESERVATION MONITOR":
                continue
            lines = field.get("value", "").splitlines()
            if not lines or not lines[0].startswith("🟢"):
                return "reservation"
            parsed = dict(line.split(": ", 1) for line in lines[1:] if ": " in line)
            if parsed.get("Parse errors") != "0" or parsed.get("Backlog") != "CLEAR":
                return "reservation"
            if not fresh(parsed.get("Last fully processed UTC"), now, max_age):
                return "reservation"
            return "healthy"
    return "reservation"


def check(health_id, bot_id, max_age):
    return assess(find_health(health_id, bot_id), datetime.now(timezone.utc), max_age)


def main():
    health_id = os.environ["DISCORD_HEALTH_CHANNEL_ID"].strip()
    channel_id = os.environ["DISCORD_RESERVATIONS_CHANNEL_ID"].strip()
    if not health_id.isdigit() or not channel_id.isdigit() or health_id == channel_id:
        raise RuntimeError("Invalid channel configuration")
    bot_id = api("/users/@me")["id"]
    max_age = int(os.getenv("WATCHDOG_STALE_SECONDS", "180"))
    state = check(health_id, bot_id, max_age)
    if state == "healthy":
        print("Watchdog: healthy; no alert.")
        return
    if latest_state(channel_id, bot_id) == OFFLINE:
        print("Watchdog: warning already present; no duplicate.")
        return
    # Recheck just before posting: avoid alerting on a stale first snapshot.
    state = check(health_id, bot_id, max_age)
    if state == "healthy":
        print("Watchdog: recovered during check; no alert.")
        return
    api(f"/channels/{channel_id}/messages", {
        "allowed_mentions": {"parse": []},
        "embeds": [{"title": "⚠️ ВНИМАНИЕ! Agent 007 е OFFLINE",
                    "description": "Моля, следете за текущи резервации ръчно!\n\n*Това съобщение ще се ъпдейтне при следваща връзка с агента.*",
                    "color": 0xED4245}]
    })
    print("Watchdog: OFFLINE warning published.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Keep customer records and credentials out of GitHub logs.
        print("Watchdog check failed:", type(exc).__name__)
        raise SystemExit(1) from None
