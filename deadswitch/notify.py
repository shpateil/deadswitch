import json
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "deadswitch/1.0"


def format_template(text, ctx):
    try:
        return text.format(**ctx)
    except (KeyError, ValueError):
        return text


def build_message(switch, event_type, public_url="", checkin_url="", status_url=""):
    labels = {
        "grace_started": f"GRACE PERIOD: {switch['name']}",
        "triggered": f"SWITCH TRIGGERED: {switch['name']}",
        "reminder": f"STILL TRIGGERED: {switch['name']}",
        "test": f"TEST: {switch['name']}",
    }
    title = labels.get(event_type, f"deadswitch: {event_type}")
    lines = [title]
    if event_type == "test":
        lines.append("This is a test delivery from deadswitch.")
    elif event_type == "grace_started":
        lines.append("The check-in deadline has passed. Grace period is running.")
    else:
        lines.append(switch["message"] or "No pre-written message was left.")
    if switch["note"]:
        lines.append(f"Note: {switch['note']}")
    lines.append(f"Check-in: {checkin_url}")
    lines.append(f"Status: {status_url}")
    if public_url:
        lines.insert(0, "")
    return "\n".join(lines)


def send_channel(kind, config, text, timeout=10):
    # returns (ok, http_status_or_none, response_snippet)
    if kind == "webhook":
        url = config.get("url", "")
        if not url.startswith(("http://", "https://")):
            return False, None, "webhook url must start with http:// or https://"
        raw = config.get("payload_template")
        if raw:
            body = raw.encode("utf-8")
            ctype = config.get("content_type", "application/json")
        elif "discord.com/api/webhooks/" in url or "discordapp.com/api/webhooks/" in url:
            body = json.dumps({"content": text}).encode("utf-8")
            ctype = "application/json"
        else:
            body = json.dumps({"source": "deadswitch", "text": text}).encode("utf-8")
            ctype = "application/json"
        req = urllib.request.Request(
            url,
            data=body,
            method=config.get("method", "POST").upper(),
            headers={"Content-Type": ctype, "User-Agent": USER_AGENT},
        )
        return _do_request(req, timeout)

    if kind == "telegram":
        token = config.get("bot_token", "").strip()
        chat_id = str(config.get("chat_id", "")).strip()
        if not token or not chat_id:
            return False, None, "bot_token and chat_id are required"
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        data = urllib.parse.urlencode({
            "chat_id": chat_id,
            "text": text[:4000],
            "disable_web_page_preview": "true",
        }).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST", headers={"User-Agent": USER_AGENT})
        return _do_request(req, timeout)

    if kind == "ntfy":
        server = config.get("server", "https://ntfy.sh").rstrip("/")
        topic = config.get("topic", "").strip()
        if not topic:
            return False, None, "ntfy topic is required"
        url = f"{server}/{urllib.parse.quote(topic)}"
        headers = {
            "Title": "deadswitch alert",
            "Priority": "urgent",
            "Tags": "rotating_light",
            "User-Agent": USER_AGENT,
        }
        if config.get("token"):
            headers["Authorization"] = f"Bearer {config['token']}"
        req = urllib.request.Request(url, data=text.encode("utf-8"), method="POST", headers=headers)
        return _do_request(req, timeout)

    return False, None, f"unknown channel kind: {kind}"


def _do_request(req, timeout):
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = resp.getcode()
            body = resp.read(2048).decode("utf-8", errors="replace")
            ok = 200 <= code < 300
            # telegram returns 200 only on ok=true, still double check body if json
            if ok and req.full_url.startswith("https://api.telegram.org/"):
                try:
                    if not json.loads(body).get("ok", True):
                        ok = False
                except ValueError:
                    pass
            return ok, code, body[:500]
    except urllib.error.HTTPError as e:
        try:
            body = e.read(1024).decode("utf-8", errors="replace")
        except Exception:
            body = str(e)
        return False, e.code, body[:500]
    except Exception as e:
        return False, None, str(e)[:500]
