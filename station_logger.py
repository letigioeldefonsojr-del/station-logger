"""Station logger for the Batangas Infodesk Graphics Maker. Leave it on, even while you sleep.

1. PAGASA automated stations: Tanauan (Ambulong), Lipa, Taal and Mabini, every 10 minutes.
2. OpenWeather: all 34 towns, shared among your keys. Every 10 minutes from 4 to 8 AM for the
   lowest and from 10:30 AM to 3:30 PM for the highest temperature, every 30 minutes otherwise.
   If the computer was asleep or off, the missed morning or noon is filled in afterwards.
3. Ogimet: past reports of Ambulong, when the Graphics Maker asks.
4. Opens the Graphics Maker in the browser, so its buttons can reach this logger.
   Keep "Batangas Infodesk Graphics Maker.html" in this folder or in Downloads.

Run:   double-click start_logger.bat, or: python station_logger.py        Stop:  Ctrl+C
Needs only Python 3.8 or newer. Put your OpenWeather keys in openweather_keys.txt, one per line.
Never share that file. Readings are saved in station_readings.csv and openweather_readings.csv.
"""
import csv, hashlib, html, json, re, socket, sys, threading, time, urllib.error, urllib.request, webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PAGASA = "https://bagong.pagasa.dost.gov.ph/automated-weather-station"
OGIMET = "https://www.ogimet.com/cgi-bin/getsynop?block=98432&begin={}&end={}"
OPENW = "https://api.openweathermap.org/data/3.0/onecall"
STATIONS = {"5113": "tanauan", "5116": "taal", "5117": "lipa", "5118": "mabini"}
EVERY = 600          # seconds between two looks at the PAGASA page
PORTS = (8791, 8792, 8793, 8794)     # the first free one is used. Your Advisory Maps uses 8765
HERE = Path(__file__).resolve().parent
FILE = HERE / "station_readings.csv"
OW_FILE = HERE / "openweather_readings.csv"
KEY_FILE = HERE / "openweather_keys.txt"
COUNT_FILE = HERE / "openweather_count.json"
PH = timezone(timedelta(hours=8))
LOCK = threading.Lock()
READINGS = {}        # (station, time in ms) -> temperature
OW = {}              # (town, time in ms) -> (temperature, humidity, "now" or "past")
OG_CACHE = {}

# Each OpenWeather account gets 1,000 free One Call requests a day and is charged for more. This is the
# most that one key may use in a day (a day starts at 8 AM here, midnight UTC). The rest is left for
# your other pages. If two keys belong to the same account, make this 450.
KEY_LIMIT = 900


def times(first, last, step):
    """Clock times from first to last, in minutes after midnight."""
    return [f"{m // 60 % 24:02d}:{m % 60:02d}" for m in range(first, last + 1, step)]


# Philippine times when all 34 towns are read: every 10 minutes when the lowest and highest
# temperatures happen, every 30 minutes in between
SLOTS = (times(240, 480, 10) + times(510, 600, 30) + times(630, 930, 10) + times(960, 1410, 30) + times(0, 210, 30))
MORNING, NOON = tuple(range(9)), tuple(range(11, 16))     # hours that are filled in later when they were missed

TOWNS = [
    ("Agoncillo", 13.9334, 120.9285), ("Alitagtag", 13.865, 121.0063), ("Balayan", 13.937, 120.7325),
    ("Balete", 14.017, 121.097), ("Batangas City", 13.7565, 121.0583), ("Bauan", 13.7917, 121.0085),
    ("Calaca City", 13.9323, 120.813), ("Calatagan", 13.8317, 120.6322), ("Cuenca", 13.8988, 121.0505),
    ("Ibaan", 13.8176, 121.133), ("Laurel", 14.0504, 120.9323), ("Lemery", 13.881, 120.9127),
    ("Lian", 14.0362, 120.6519), ("Lipa City", 13.9411, 121.1622), ("Lobo", 13.6473, 121.2104),
    ("Mabini", 13.7483, 120.9419), ("Malvar", 14.0417, 121.1583), ("Mataas na Kahoy", 13.9592, 121.1126),
    ("Nasugbu", 14.0722, 120.6331), ("Padre Garcia", 13.8793, 121.2142), ("Rosario", 13.846, 121.206),
    ("San Jose", 13.8772, 121.105), ("San Juan", 13.826, 121.396), ("San Luis", 13.8556, 120.9157),
    ("San Nicolas", 13.9283, 120.951), ("San Pascual", 13.803, 121.023), ("Santa Teresita", 13.8664, 120.9814),
    ("Santo Tomas City", 14.1079, 121.1413), ("Taal", 13.8797, 120.9231), ("Talisay", 14.0935, 121.0216),
    ("Tanauan City", 14.0863, 121.1498), ("Taysan", 13.7833, 121.2), ("Tingloy", 13.6567, 120.8711),
    ("Tuy", 14.019, 120.729)]

MONTHS = "January February March April May June July August September October November December".split()
ROW = re.compile(r"\b(5113|5116|5117|5118)\b((?:(?!\b51\d\d\b).){1,400}?)\b(" + "|".join(MONTHS) +
                 r")\s+(\d{1,2}),?\s+(\d{4}),?\s+(\d{1,2}):(\d\d)\s*([ap])m", re.I | re.S)


def ph_now():
    return datetime.now(PH)


def say(text):
    print(f"{ph_now():%d %b, %I:%M %p}  {text}", flush=True)


def get(url, timeout=40):
    q = urllib.request.Request(url, headers={"User-Agent": "BatangasInfodesk-StationLogger/2.0"})
    with urllib.request.urlopen(q, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


# ---------- PAGASA ----------
def read_page(text):
    """The newest reading of each of the four stations on the PAGASA page."""
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text)))
    out = []
    for m in ROW.finditer(text):
        v = re.search(r"(-?\d+(?:\.\d+)?)\s*°?\s*C\b", m[2])
        if not v or not 5 < float(v[1]) < 48:
            continue
        hour = int(m[6]) % 12 + (12 if m[8].lower() == "p" else 0)
        month = [x.lower() for x in MONTHS].index(m[3].lower()) + 1
        t = datetime(int(m[5]), month, int(m[4]), hour, int(m[7]), tzinfo=PH)
        out.append((STATIONS[m[1]], int(t.timestamp() * 1000), float(v[1])))
    return out


def read_csv(path):
    if not path.exists():
        return
    with path.open(newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                t = datetime.strptime(r["time_ph"], "%Y-%m-%d %H:%M").replace(tzinfo=PH)
                yield r["town"], int(t.timestamp() * 1000), float(r["temp_c"]), r
            except (KeyError, ValueError, TypeError):
                pass     # a damaged line is skipped


def append_csv(path, head, rows):
    start = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if start:
            w.writerow(head)
        w.writerows(rows)


def stamp(ms):
    return datetime.fromtimestamp(ms / 1000, PH).strftime("%Y-%m-%d %H:%M")


def load():
    for town, t, v, _ in read_csv(FILE):
        READINGS[(town, t)] = v
    for town, t, v, r in read_csv(OW_FILE):
        try:
            OW[(town, t)] = (v, float(r["humidity"]), "past" if r.get("kind") == "past" else "now")
        except (KeyError, ValueError, TypeError):
            pass


def save(rows):
    with LOCK:
        fresh = [r for r in rows if (r[0], r[1]) not in READINGS]
        if fresh:
            append_csv(FILE, ["town", "time_ph", "temp_c"], [[a, stamp(t), v] for a, t, v in fresh])
            for a, t, v in fresh:
                READINGS[(a, t)] = v
    return len(fresh)


def watch_pagasa():
    while True:
        try:
            rows = read_page(get(PAGASA))
            n = save(rows)
            if rows:
                say(f"PAGASA, {n} new:  " + ", ".join(f"{a.title()} {v:g}°C" for a, _, v in rows))
            else:
                say("The PAGASA page had no temperature for the four stations.")
        except Exception as e:
            say(f"Could not read the PAGASA page ({e}). Trying again in 10 minutes.")
        time.sleep(EVERY)


# ---------- OpenWeather ----------
class Budget:
    """Counts the calls of each key for the day, also after a restart, so the free calls are never passed."""

    def __init__(self, keys):
        self.lock, self.day, self.used = threading.Lock(), "", {}
        self.id = {k: hashlib.sha256(k.encode()).hexdigest()[:10] for k in keys}      # the keys stay out of the file
        try:
            d = json.loads(COUNT_FILE.read_text())
            u = d["used"]
            if isinstance(u, int):       # the count of the first version was for all keys together
                u = {i: u // max(1, len(keys)) + 1 for i in self.id.values()}
            self.day, self.used = str(d["day"]), {str(a): int(b) for a, b in u.items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass

    def _today(self):
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if day != self.day:
            self.day, self.used = day, {}

    def left(self, key):
        with self.lock:
            self._today()
            return KEY_LIMIT - self.used.get(self.id[key], 0)

    def take(self, key):
        with self.lock:
            self._today()
            n = self.used.get(self.id[key], 0)
            if n >= KEY_LIMIT:
                return False
            self.used[self.id[key]] = n + 1
            COUNT_FILE.write_text(json.dumps({"day": self.day, "used": self.used}))
            return True


def read_keys():
    try:
        return list(dict.fromkeys(re.findall(r"\b[0-9a-fA-F]{32}\b", KEY_FILE.read_text(encoding="utf-8-sig"))))
    except OSError:
        return []


class OpenWeather:
    def __init__(self, keys):
        self.keys, self.budget, self.rest = keys, Budget(keys), {}      # rest: key -> no calls before this time
        self.busy = threading.Lock()

    def awake(self):
        return [k for k in self.keys if self.rest.get(k, 0) < time.time() and self.budget.left(k) > 0]

    def name(self, key):
        return f"key {self.keys.index(key) + 1}"

    def one(self, key, town, lat, lon, dt=None):
        """One reading: now, or at a past time. None when it did not work."""
        if key not in self.awake() or not self.budget.take(key):
            return None
        url = (f"{OPENW}{'/timemachine' if dt else ''}?lat={lat}&lon={lon}&units=metric&appid={key}" +
               (f"&dt={dt}" if dt else "&exclude=minutely,hourly,daily,alerts"))
        try:
            d = json.loads(get(url, 25))
            c = d["data"][0] if dt else d["current"]
            t, v, h = int(c["dt"]), float(c["temp"]), float(c["humidity"])
            if not (5 < v < 48 and 0 <= h <= 100) or abs(t - (dt or time.time())) > 3 * 3600:
                return None
            return town, t // 60 * 60000, round(v, 2), h, "past" if dt else "now"
        except urllib.error.HTTPError as e:
            if e.code in (401, 403) and key in self.awake():
                self.rest[key] = time.time() + 6 * 3600
                say(f"OpenWeather did not accept {self.name(key)}. The other keys take over its towns.")
            elif e.code == 429 and key in self.awake():
                self.rest[key] = time.time() + 3600
                say(f"OpenWeather asked {self.name(key)} to slow down. It rests for an hour.")
        except Exception:
            pass       # no internet for a moment: the second try below handles it
        return None

    def round(self, dt=None, towns=None):
        """Reads the towns once, shared evenly among the keys. Towns that failed are tried once more."""
        todo, got = list(towns or TOWNS), []
        for attempt in range(2):
            keys = self.awake()
            if not todo or not keys:
                break
            if attempt:
                time.sleep(4)

            def share(i):       # one key works through its own towns, one after the other
                return [self.one(keys[i], *t, dt=dt) for t in todo[i::len(keys)]]
            with ThreadPoolExecutor(len(keys)) as ex:
                got += [r for part in ex.map(share, range(len(keys))) for r in part if r]
            done = {r[0] for r in got}
            todo = [t for t in todo if t[0] not in done]
        with LOCK:
            fresh = [r for r in got if (r[0], r[1]) not in OW]
            if fresh:
                append_csv(OW_FILE, ["town", "time_ph", "temp_c", "humidity", "kind"],
                           [[a, stamp(t), v, f"{h:g}", k] for a, t, v, h, k in fresh])
                for a, t, v, h, k in fresh:
                    OW[(a, t)] = (v, h, k)
        return got

    def missed(self):
        """Past hours of the last morning and noon that no reading is near."""
        now, out = ph_now(), []
        for back in (1, 0):
            day = (now - timedelta(days=back)).replace(hour=0, minute=0, second=0, microsecond=0)
            for h in MORNING + NOON:
                t = day + timedelta(hours=h)
                if not timedelta(minutes=50) < now - t < timedelta(hours=26):
                    continue
                ms = t.timestamp() * 1000
                with LOCK:
                    have = {a for a, x in OW if abs(x - ms) <= 40 * 60000}
                lack = [x for x in TOWNS if x[0] not in have]
                if lack:
                    out.append((t, lack))
        return sorted(out, key=lambda x: (x[0].hour not in (5, 6, 7, 12, 13, 14), -x[0].timestamp()))

    def fill(self):
        """Gets the hours that were missed, the newest and most useful first, but keeps enough calls for later today."""
        with self.busy:
            n = 0
            for t, lack in self.missed():
                if self.free() - self.share(len(lack)) < self.needed_later():
                    say("Some missed hours stay empty, to keep today's OpenWeather calls free.")
                    break
                got = self.round(int(t.timestamp()), lack)
                n += len(got)
                if not got:
                    break
                say(f"OpenWeather, missed hour {t:%d %b %I %p}: {len(got)} of {len(lack)} towns filled in.")
            return n

    def share(self, towns):
        return -(-towns // max(1, len(self.awake())))

    def free(self):
        return min((self.budget.left(k) for k in self.awake()), default=0)

    def needed_later(self):
        """The calls that one key still needs for the planned readings of this day."""
        now = ph_now()
        end = (now.astimezone(timezone.utc) + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return sum(self.share(len(TOWNS)) for t in self.next_slots(now) if t.astimezone(timezone.utc) < end)

    @staticmethod
    def next_slots(now):
        out = []
        for add in (0, 1):
            for s in SLOTS:
                h, m = map(int, s.split(":"))
                t = (now + timedelta(days=add)).replace(hour=h, minute=m, second=20, microsecond=0)
                if t > now:
                    out.append(t)
        return sorted(out)

    def watch(self):
        try:
            self.fill()
        except Exception as e:
            say(f"Could not fill in the missed hours ({e}).")
        while True:
            nxt = self.next_slots(ph_now())[0]
            before = time.time()
            while ph_now() < nxt:
                time.sleep(min(30, max(1, (nxt - ph_now()).total_seconds())))
                if time.time() - before > 600:      # the computer was asleep
                    self.safe(self.fill)
                before = time.time()
            if (ph_now() - nxt).total_seconds() > 600:
                self.safe(self.fill)
                continue
            self.safe(self.now)

    def safe(self, f):
        try:
            f()
        except Exception as e:
            say(f"OpenWeather: {e}")

    def now(self):
        with self.busy:
            if not self.awake():
                say("OpenWeather is paused: no key can be used right now. It tries again by itself.")
                return
            got = self.round()
        if got:
            lo, hi = min(got, key=lambda r: r[2]), max(got, key=lambda r: r[2])
            say(f"OpenWeather, {len(got)} of {len(TOWNS)} towns:  lowest {lo[0]} {lo[2]:.1f}°C, highest {hi[0]} {hi[2]:.1f}°C. "
                f"Each key has {self.free()} or more calls left today.")
        else:
            say("OpenWeather gave no readings. Check the internet and openweather_keys.txt.")


# ---------- Ogimet ----------
def ogimet(begin, end):
    f = lambda ms: datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y%m%d%H%M")
    k = (f(begin), f(min(end, int(time.time() * 1000))))
    old = OG_CACHE.get(k[0])
    if old and time.time() - old[0] < 600 and old[1] == k[1][:10]:
        return old[2]
    try:
        text = get(OGIMET.format(*k))
    except Exception as e:
        say(f"Could not read Ogimet ({e}).")
        return ""
    OG_CACHE[k[0]] = (time.time(), k[1][:10], text)
    return text


# ---------- answers for the Graphics Maker, only on this computer ----------
def maker_page():
    """The newest Graphics Maker file in this folder, or in Downloads. None when there is none."""
    found = []
    for folder in dict.fromkeys((HERE, HERE.parent, Path.home() / "Downloads")):
        try:
            found += [(p.stat().st_mtime, p) for p in folder.glob("Batangas Infodesk Graphics Maker*.htm*")]
        except OSError:
            pass
    return max(found)[1] if found else None


class Handler(BaseHTTPRequestHandler):
    def head(self, code):
        self.send_response(code)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def do_OPTIONS(self):
        self.head(204)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            self.page()
            return
        if u.path == "/hello":
            self.head(200)
            self.wfile.write(b"batangas-station-logger")
            return
        q = parse_qs(u.query)
        try:
            a, b = int(q["begin"][0]), int(q["end"][0])
            ok = u.path in ("/readings", "/openweather") and 0 < b - a <= 4 * 864e5
        except (KeyError, ValueError):
            ok = False
        if not ok:
            self.head(400)
            self.wfile.write(b'{"error":"bad request"}')
            return
        if u.path == "/openweather":
            with LOCK:
                r = [[k[0], k[1], *v] for k, v in OW.items() if a <= k[1] <= b]
            out = {"r": sorted(r, key=lambda x: x[1]), "keys": len(self.server.keys)}
        else:
            with LOCK:
                r = [[k[0], k[1], v, "pagasa", ""] for k, v in READINGS.items() if a <= k[1] <= b]
            out = {"r": sorted(r, key=lambda x: x[1]), "synop": ogimet(a, b)}
        self.head(200)
        self.wfile.write(json.dumps(out).encode())

    def page(self):
        p = maker_page()
        try:
            body = p.read_bytes()
        except (AttributeError, OSError):
            body = ("<!DOCTYPE html><meta charset=utf-8><title>Station logger</title><p>The station logger is running. "
                    "Put <b>Batangas Infodesk Graphics Maker.html</b> in the Station logger folder, then reload this page.").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass       # the tab was closed while loading

    def log_message(self, *a):
        pass


class Server(ThreadingHTTPServer):
    allow_reuse_address = False        # on Windows, True would let two programs share one port
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def running(port):
    """Is it another window of this logger that uses the port?"""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/hello", timeout=3) as r:
            return r.read(40) == b"batangas-station-logger"
    except Exception:
        return False


def open_server():
    for port in PORTS:
        if running(port):
            raise SystemExit(f"The station logger is already running in another window. Use http://127.0.0.1:{port} or close that window first.")
    for port in PORTS:
        try:
            return Server(("127.0.0.1", port), Handler), port
        except OSError:
            print(f"Another program uses number {port}. Trying the next one.", flush=True)
    raise SystemExit("All the numbers in PORTS are in use. Close another program, or change PORTS in this file.")


def stay_awake():
    """Asks Windows not to go to sleep by itself while this runs. The screen may still turn off."""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
        except Exception:
            pass


def main():
    load()
    keys = read_keys()
    server, port = open_server()
    server.keys = keys
    stay_awake()
    print(f"Station logger is on, with {len(READINGS)} PAGASA and {len(OW)} OpenWeather readings saved. "
          "Leave this window open. Ctrl+C stops it.", flush=True)
    threading.Thread(target=watch_pagasa, daemon=True).start()
    if keys:
        n = [len(TOWNS[i::len(keys)]) for i in range(len(keys))]
        print(f"OpenWeather: {len(keys)} keys share {len(TOWNS)} towns ({', '.join(map(str, n))}). "
              f"At most {KEY_LIMIT} calls a day for each key.", flush=True)
        threading.Thread(target=OpenWeather(keys).watch, daemon=True).start()
    else:
        print("OpenWeather is off: put your keys in openweather_keys.txt, one per line, beside this file.", flush=True)
    link = f"http://127.0.0.1:{port}"
    p = maker_page()
    if p:
        print(f"Graphics Maker: {link}   (opens by itself, from {p.name})", flush=True)
        threading.Timer(1, webbrowser.open, [link]).start()
    else:
        print(f'Put "Batangas Infodesk Graphics Maker.html" in this folder, then open {link}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopped. The readings are safe.")


if __name__ == "__main__":
    main()
