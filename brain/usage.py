"""Spoken summary of the Claude plan's usage limits ("limitim ne kadar kaldı?").

Reads the Claude login of this machine (the same one `claude` uses) and asks Anthropic's usage endpoint,
the one behind Claude Code's /usage screen. The endpoint is not a documented API: if it changes or the
login has expired, we say so instead of failing. The access token is sent only to api.anthropic.com.
"""
import datetime
import json
import os
import urllib.request

URL = "https://api.anthropic.com/api/oauth/usage"
UNAVAILABLE = "Limit bilgisine şu an ulaşamıyorum. Bilgisayardaki Claude girişi yenilenince tekrar dene."
_DAYS = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]
_TZ = "Europe/Istanbul"


def credentials_file():
    return os.environ.get("BRAIN_CLAUDE_CREDENTIALS", os.path.expanduser("~/.claude/.credentials.json"))


def fetch(timeout=15):
    with open(credentials_file()) as f:
        token = json.load(f)["claudeAiOauth"]["accessToken"]
    req = urllib.request.Request(URL, headers={"Authorization": "Bearer " + token,
                                               "anthropic-beta": "oauth-2025-04-20"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _local(ts):
    from zoneinfo import ZoneInfo
    return datetime.datetime.fromisoformat(ts).astimezone(ZoneInfo(_TZ))


def _when(ts, now):
    t = _local(ts)
    mins = round((t - now).total_seconds() / 60)
    if mins <= 0:
        return "şimdi sıfırlanıyor"
    if mins < 60:
        return f"{mins} dakika sonra sıfırlanıyor"
    if mins < 24 * 60:
        h, m = divmod(mins, 60)
        return f"{h} saat{f' {m} dakika' if m else ''} sonra sıfırlanıyor"
    return f"{_DAYS[t.weekday()]} saat {t:%H:%M}'de sıfırlanıyor"


def speak(data, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc).astimezone()
    parts = []
    for key, name in (("five_hour", "5 saatlik limit"), ("seven_day", "Haftalık limit")):
        w = data.get(key)
        if not w or w.get("utilization") is None:
            continue
        s = f"{name}: yüzde {round(w['utilization'])} dolu"
        if w.get("resets_at"):
            s += ", " + _when(w["resets_at"], now)
        parts.append(s + ".")
    return " ".join(parts) or UNAVAILABLE


def reply():
    try:
        return speak(fetch())
    except Exception:
        return UNAVAILABLE
