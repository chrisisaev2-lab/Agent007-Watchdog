"""GitHub-side Agent 007 watchdog. Sends OFFLINE only; never sends ONLINE."""
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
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


# Persist only the run number and first failed-check time; no customer data.
MIN_CONFIRM_SECONDS = 120
MAX_CONFIRM_SECONDS = 1800


def timestamp_age(timestamp, now):
    try:
        dt = datetime.fromisoformat(timestamp)
        if dt.tzinfo is None:
            return None
        return (now - dt).total_seconds()
    except (ValueError, TypeError):
        return None


def age_info(label, timestamp, now, max_age):
    age = timestamp_age(timestamp, now)
    if age is None:
        return False, f"{label}: missing or invalid timestamp"
    if age < -30:
        return False, f"{label}: timestamp in future (age {age:.0f}s)"
    if age > max_age:
        return False, f"{label}: stale ({age:.0f}s > {max_age}s)"
    return True, f"{label}: {age:.0f}s"


def assess(message, now, max_age=300):
    if message is None:
        return "offline", "Health panel not found"
    valid, health_reason = age_info("Health heartbeat",
        message.get("edited_timestamp") or message.get("timestamp"), now, max_age)
    if not valid:
        return "offline", health_reason
    for embed in message.get("embeds", []):
        if embed.get("footer", {}).get("text") != HEALTH_MARKER:
            continue
        for field in embed.get("fields", []):
            if field.get("name") != "RESERVATION MONITOR":
                continue
            lines = field.get("value", "").splitlines()
            parsed = dict(line.split(": ", 1) for line in lines[1:] if ": " in line)
            reasons = []
            if not lines or not lines[0].startswith("🟢"):
                reasons.append("Reservation Monitor not green")
            if parsed.get("Parse errors") != "0":
                reasons.append("Parse errors nonzero or missing")
            if parsed.get("Backlog") != "CLEAR":
                reasons.append("Backlog is not CLEAR")
            valid, reservation_reason = age_info("Last fully processed UTC",
                parsed.get("Last fully processed UTC"), now, max_age)
            if not valid:
                reasons.append(reservation_reason)
            if reasons:
                return "reservation", health_reason + "; " + "; ".join(reasons)
            return "healthy", health_reason + "; " + reservation_reason
    return "reservation", health_reason + "; Reservation Monitor field missing"


def check(health_id, bot_id, max_age):
    result = assess(find_health(health_id, bot_id), datetime.now(timezone.utc), max_age)
    print(f"Watchdog check: {result[0]} | {result[1]}", flush=True)
    return result[0]


def read_state(path):
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or type(state.get("run_number")) is not int:
            return {}
        return state
    except (OSError, ValueError):
        return {}


def write_state(path, run_number, pending_since=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps({"run_number": run_number,
                                "pending_since": pending_since}), encoding="utf-8")
    temp.replace(path)


def confirmation(previous, run_number, now):
    """Two distinct, consecutive workflow runs, separated by >= 2 minutes."""
    prior = previous.get("run_number")
    if prior not in (run_number - 1, run_number):
        return False, now.isoformat()
    first = previous.get("pending_since")
    age = timestamp_age(first, now)
    if age is None or not 0 <= age <= MAX_CONFIRM_SECONDS:
        return False, now.isoformat()
    if prior == run_number or age < MIN_CONFIRM_SECONDS:
        return False, first
    return True, first


def main():
    path = Path(os.environ["WATCHDOG_STATE_FILE"])
    run = int(os.environ["GITHUB_RUN_NUMBER"])
    previous = read_state(path)
    # Do not let a failed/unverified execution count as a failed health check.
    write_state(path, run)
    health_id = os.environ["DISCORD_HEALTH_CHANNEL_ID"].strip()
    channel_id = os.environ["DISCORD_RESERVATIONS_CHANNEL_ID"].strip()
    if not health_id.isdigit() or not channel_id.isdigit() or health_id == channel_id:
        raise RuntimeError("Invalid channel configuration")
    bot_id = api("/users/@me")["id"]
    max_age = int(os.getenv("WATCHDOG_STALE_SECONDS", "300"))
    state = check(health_id, bot_id, max_age)
    if state == "healthy":
        print("Watchdog: healthy; failure streak reset. No alert.")
        return

    now = datetime.now(timezone.utc)
    confirmed, first = confirmation(previous, run, now)
    if not confirmed:
        write_state(path, run, first)
        print("Watchdog: preliminary failure; waiting for a distinct, consecutive check. No alert.")
        return

    if latest_state(channel_id, bot_id) == OFFLINE:
        write_state(path, run, first)
        print("Watchdog: warning already present; no duplicate.")
        return
    # Fresh read immediately before sending, not a second confirmation run.
    if check(health_id, bot_id, max_age) == "healthy":
        print("Watchdog: recovered during confirmation; failure streak reset. No alert.")
        return

    # Keep the existing title so the local reservation module can
    # recognise the message, publish ONLINE and clean it up exactly as before.
    api(f"/channels/{channel_id}/messages", {
        "allowed_mentions": {"parse": []},
        "embeds": [{"title": "⚠️ ВНИМАНИЕ! Agent 007 е OFFLINE",
                    "description": "Моля, следете за текущи резервации ръчно!\n\n*Това съобщение ще се ъпдейтне при следваща връзка с агента.*",
                    "color": 0xED4245}]
    })
    write_state(path, run, first)
    print("Watchdog: confirmed failure; OFFLINE warning published.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Never log raw API responses, credentials or email contents.
        if isinstance(exc, RuntimeError) and str(exc).startswith("Discord API HTTP "):
            print("Watchdog check failed:", str(exc))
        else:
            print("Watchdog check failed:", type(exc).__name__)
        raise SystemExit(1) from None
