"""Runs the station logger on GitHub, so your computer can stay off.

It uses station_logger.py for the readings, then saves them in data/day, one file for each date.
Each file covers noon of the day before up to midnight of its date, in Philippine time, so one
file is enough for the lowest and the highest temperatures of that date.
The OpenWeather keys come from the secret OPENWEATHER_KEYS. They are never printed or saved.
"""
import json, os, re, subprocess, threading, time
from datetime import timedelta
from pathlib import Path

import station_logger as L

HERE = Path(__file__).resolve().parent
DAYS = HERE / "data" / "day"
RUN = int(os.environ.get("RUN_SECONDS", 20400))      # 5 hours 40 minutes. GitHub stops a job after 6 hours
TMP = Path(os.environ.get("RUNNER_TEMP", HERE / "tmp"))
SYNOP = {}           # date -> Ogimet text
SYNOP_AT = {}        # date -> when it was asked


def day0(date):
    return L.datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=L.PH)


def span(date):
    a = day0(date)
    return int((a - timedelta(hours=12)).timestamp() * 1000), int((a + timedelta(hours=24)).timestamp() * 1000)


def load_days():
    """The readings of the last days, so a new run knows what is saved and what is missing."""
    now = L.ph_now()
    for n in range(-1, 4):
        date = (now - timedelta(days=n)).strftime("%Y-%m-%d")
        try:
            d = json.loads((DAYS / f"{date}.json").read_text(encoding="utf-8"))
            for a, t, v, h, k in d["r"]:
                L.OW[(a, t)] = (v, h, k)
            for a, t, v, *_ in d["readings"]:
                L.READINGS[(a, t)] = v
            SYNOP[date] = str(d.get("synop", ""))
        except (OSError, ValueError, KeyError, TypeError):
            pass


def synop(date):
    """Reports of Ambulong from Ogimet. Asked at most once an hour, and an old answer stays when it fails."""
    a, b = span(date)
    if time.time() - SYNOP_AT.get(date, 0) > 3300 and a < time.time() * 1000:
        SYNOP_AT[date] = time.time()
        text = L.ogimet(a, b)
        if "98432," in text:
            SYNOP[date] = "\n".join(x for x in text.splitlines() if x.startswith("98432,"))
    return SYNOP.get(date, "")


def write_days():
    now = L.ph_now()
    dates = [(now - timedelta(days=n)).strftime("%Y-%m-%d") for n in (1, 0)]
    if now.hour >= 12:
        dates.append((now + timedelta(days=1)).strftime("%Y-%m-%d"))
    DAYS.mkdir(parents=True, exist_ok=True)
    for date in dates:
        a, b = span(date)
        with L.LOCK:
            ow = sorted(([k[0], k[1], *v] for k, v in L.OW.items() if a <= k[1] <= b), key=lambda x: (x[1], x[0]))
            st = sorted(([k[0], k[1], v, "pagasa", ""] for k, v in L.READINGS.items() if a <= k[1] <= b), key=lambda x: (x[1], x[0]))
        rows = lambda q: "[" + ",\n".join(json.dumps(x, separators=(",", ":")) for x in q) + "]"
        s = synop(date)
        if not ow and not st and not s:
            continue
        text = f'{{"logger":"github","date":"{date}",\n"readings":{rows(st)},\n"synop":{json.dumps(s)},\n"r":{rows(ow)}}}\n'
        p = DAYS / f"{date}.json"
        part = p.with_suffix(".part")
        part.write_text(text, encoding="utf-8")
        part.replace(p)          # a file is never half written


def git(*a):
    return subprocess.run(["git", *a], cwd=HERE, capture_output=True, text=True, timeout=120)


def push():
    """Saves the new readings in the repository. What could not be sent goes with the next save."""
    git("add", "data")
    if git("diff", "--cached", "--quiet").returncode:
        git("commit", "-m", f"Readings up to {L.ph_now():%d %b %Y, %I:%M %p}")
    if git("rev-list", "--count", "@{u}..HEAD").stdout.strip() == "0":
        return True
    for n in range(4):
        r = git("push")
        if not r.returncode:
            return True
        if git("pull", "--rebase", "--autostash", "-X", "theirs").returncode:
            git("rebase", "--abort")
        time.sleep(3 + 5 * n)
    L.say("Could not save to GitHub yet. Trying again at the next save. " + (r.stderr.strip().splitlines() or [""])[-1][:200])
    return False


def guess_used(keys):
    """On the first day the calls that your computer already made are not known, so a safe number is taken."""
    if L.COUNT_FILE.exists():
        return
    now = L.datetime.now(L.timezone.utc)
    done = 84 * (now.hour * 60 + now.minute) / 1440 * -(-len(L.TOWNS) // len(keys))
    b = L.Budget(keys)
    L.COUNT_FILE.write_text(json.dumps({"day": now.strftime("%Y-%m-%d"), "used": {i: int(done) + 120 for i in b.id.values()}}))


def busy_hours(now):
    m = now.hour * 60 + now.minute
    return 240 <= m <= 495 or 630 <= m <= 945


def main():
    start = time.time()
    (HERE / "data").mkdir(exist_ok=True)
    TMP.mkdir(parents=True, exist_ok=True)
    L.FILE, L.OW_FILE = TMP / "station.csv", TMP / "openweather.csv"       # not kept, data/day is
    L.COUNT_FILE = HERE / "data" / "calls.json"
    load_days()
    keys = list(dict.fromkeys(re.findall(r"\b[0-9a-fA-F]{32}\b", os.environ.get("OPENWEATHER_KEYS", ""))))
    L.say(f"Started with {len(L.READINGS)} PAGASA and {len(L.OW)} OpenWeather readings of the last days, and {len(keys)} OpenWeather keys.")
    threading.Thread(target=L.watch_pagasa, daemon=True).start()
    if keys:
        guess_used(keys)
        threading.Thread(target=L.OpenWeather(keys).watch, daemon=True).start()
    else:
        print("::warning::OpenWeather is off. Add the secret OPENWEATHER_KEYS, with one key per line.", flush=True)
    last = time.time() - 1700          # the first save comes soon after the start
    while time.time() - start < RUN:
        time.sleep(min(20, max(1, RUN / 20)))
        now = L.ph_now()
        if time.time() - last >= (560 if busy_hours(now) else 1760) and now.minute % 10 in (1, 2, 3, 4):
            last = time.time()
            try:
                write_days()
                if push():
                    L.say("Saved to GitHub.")
            except Exception as e:
                L.say(f"Could not save ({type(e).__name__}). Trying again at the next save.")
    write_days()
    if not push():
        raise SystemExit(1)
    L.say("This run is done. The next one starts by itself.")


if __name__ == "__main__":
    main()
