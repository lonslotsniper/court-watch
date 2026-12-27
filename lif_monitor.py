#!/usr/bin/env python3
"""Court monitor: Lincoln's Inn Fields (3 courts) and The Regent's Park (12 courts).

Reads the public calendar of each Lincoln's Inn Fields court on Camden Active
(clicking "Next Week" until there are no more weeks), then the Regent's Park
times from the Royal Parks booking system, and writes availability.json,
which the Court Watch dashboard loads.

Usage:
    python lif_monitor.py                 # fetch once
    python lif_monitor.py --every 60      # fetch every 60 minutes
    python lif_monitor.py --dump          # also save the first raw pages (court1_week0.html ...)

Needs Python 3.8+ and nothing else (standard library only).
A full run makes about 40 requests (a pause between each), so please don't
run it more often than every 30 minutes.
"""
import argparse, http.cookiejar, json, re, sys, time, urllib.parse, urllib.request
from datetime import date, datetime, timedelta
from html.parser import HTMLParser

COURTS = [
    "https://camdenactive.camden.gov.uk/courses/detail/171/lincoln-s-inn-fields-tennis-court-1/",
    "https://camdenactive.camden.gov.uk/courses/detail/176/lincoln-s-inn-fields-tennis-court-2/",
    "https://camdenactive.camden.gov.uk/courses/detail/177/lincoln-s-inn-fields-tennis-court-3/",
]
RP = "https://flow.onl/api/activities/venue/the-regents-park-courts"
NEXT_ID = "btnNextWeek"
NEXT_TARGET = "ctl00$PageContent$btnNextWeek"
MAX_WEEKS = 30          # safety limit (1 Dec to 1 Mar is about 13 weeks)
PAUSE = 1.5             # seconds between requests
UA = "Mozilla/5.0 (personal court availability check)"
DAY = re.compile(r"^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*\s+(\d{1,2})/(\d{1,2})$")
TIME = re.compile(r"^(\d{1,2}):00\s*(.*)$")
NO_SLOT = ("unavail", "closed", "past", "not available")


class Text(HTMLParser):
    """Collects visible text pieces in page order."""
    def __init__(self):
        super().__init__()
        self.t, self.skip = [], 0
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
    def handle_data(self, data):
        s = " ".join(data.split())
        if s and not self.skip:
            self.t.append(s)


class Hidden(HTMLParser):
    """Collects the hidden form fields (ASP.NET needs them sent back)."""
    def __init__(self):
        super().__init__()
        self.f = {}
    def handle_starttag(self, tag, attrs):
        if tag == "input":
            a = dict(attrs)
            if (a.get("type") or "").lower() == "hidden" and a.get("name"):
                self.f[a["name"]] = a.get("value") or ""


def resolve_date(dd, mm, today):
    d = date(today.year, mm, dd)
    if d < today - timedelta(days=30):
        d = date(today.year + 1, mm, dd)
    return d


def parse(html, today):
    """Returns ({iso_date: {hour: True|False}}, set_of_status_texts_seen)."""
    p = Text()
    p.feed(html)
    tokens, out, seen, cur = p.t, {}, set(), None
    for i, tok in enumerate(tokens):
        m = DAY.match(tok)
        if m:
            cur = resolve_date(int(m.group(1)), int(m.group(2)), today).isoformat()
            out.setdefault(cur, {})
            continue
        m = TIME.match(tok)
        if not m or cur is None:  # the hour header row above the days has no date yet
            continue
        hour, status = int(m.group(1)), m.group(2).strip()
        if not status and i + 1 < len(tokens):
            nxt = tokens[i + 1]
            if len(nxt) <= 20 and not DAY.match(nxt) and not TIME.match(nxt) and "next" not in nxt.lower():
                status = nxt
        seen.add(status or "(empty)")
        low = status.lower()
        if low == "booked":
            out[cur][hour] = False
        elif any(w in low for w in NO_SLOT):
            continue  # no bookable slot: leave it out
        else:
            out[cur][hour] = True  # anything else counts as free; check the printed list below
    return out, seen


def make_opener():
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    op.addheaders = [("User-Agent", UA)]
    return op


def get(op, url, data=None):
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(url, data=body, headers={"Referer": url} if data else {})
    with op.open(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def fetch_court(url, today, n, dump):
    """Reads week after week until the calendar stops giving new days."""
    op, days, seen = make_opener(), {}, set()
    html = get(op, url)
    for week in range(MAX_WEEKS):
        if dump and week < 2:
            with open(f"court{n}_week{week}.html", "w", encoding="utf-8") as f:
                f.write(html)
        page, s = parse(html, today)
        seen |= s
        if not [k for k in page if k not in days]:
            break  # nothing new: end of the booking window (or nothing readable)
        days.update(page)
        if NEXT_ID not in html:
            break  # no Next Week button
        fields = Hidden()
        fields.feed(html)
        form = dict(fields.f, __EVENTTARGET=NEXT_TARGET, __EVENTARGUMENT="")
        time.sleep(PAUSE)
        html = get(op, url, form)
    return days, seen


RP_SITE = "https://sportsandleisureroyalparks.bookings.flow.onl"


def get_json(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-GB,en;q=0.9", "Origin": RP_SITE, "Referer": RP_SITE + "/"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_rp():
    """Regent's Park: how many courts are free in each hour, for each bookable day."""
    dates = [d["raw"] for d in get_json(RP + "/activity-category/tennis/dates")["data"]]
    try:
        capacity = len(get_json(RP + "/categories/tennis")["data"]["locations"]) or 12
    except Exception:
        capacity = 12
    days, statuses, sample = {}, {}, None
    for ds in dates:
        time.sleep(PAUSE)
        rows = get_json(RP + "/activity/tennis/v2/times?date=" + ds)["data"]
        day = {}
        for r in rows:
            if sample is None:
                sample = json.dumps(r)[:700]
            hour = int(r["starts_at"]["format_24_hour"].split(":")[0])
            status = (r.get("action_to_show") or {}).get("status") or "(empty)"
            spaces = int(r.get("spaces") or 0)
            past = bool(r.get("timestamp")) and r["timestamp"] < time.time()
            statuses[status] = statuses.get(status, 0) + 1
            day[hour] = 0 if past else spaces
        days[ds] = day
    return {"capacity": capacity, "days": days}, statuses, sample


def run(dump):
    today, courts, seen_all = date.today(), [], set()
    for n, url in enumerate(COURTS, 1):
        days, seen = fetch_court(url, today, n, dump)
        seen_all |= seen
        free = sum(v for d in days.values() for v in d.values())
        span = f"{min(days)} to {max(days)}" if days else "none"
        print(f"Court {n}: {len(days)} days read ({span}), {free} free hours")
        courts.append(days)
        time.sleep(PAUSE)
    print("Slot statuses seen:", sorted(seen_all))
    rp = None
    try:
        rp, rp_status, sample = fetch_rp()
        free = sum(1 for d in rp["days"].values() for n in d.values() if n)
        rows = sum(len(d) for d in rp["days"].values())
        print(f"Regent's Park: {len(rp['days'])} days, {rows} time slots read, {free} with a free court")
        print("Regent's Park statuses (status: how many slots):", rp_status)
        print("Regent's Park first slot as received:", sample)
    except Exception as e:
        print("Regent's Park failed:", e)
    if not any(courts) and not rp:
        print("Nothing parsed, so availability.json was left as it was.")
        print("Run with --dump and send me court1_week0.html (or its first part).")
        return False
    with open("availability.json", "w", encoding="utf-8") as f:
        data = {"lif": courts}
        if rp:
            data["rp"] = rp
        json.dump({"fetched_at": datetime.now().astimezone().isoformat(), "data": data}, f)
    print("Saved availability.json")
    return True


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--every", type=int, metavar="MINUTES", help="repeat every N minutes (30 or more)")
    ap.add_argument("--dump", action="store_true", help="save the first raw pages for debugging")
    a = ap.parse_args()
    if a.every and a.every < 30:
        sys.exit("Please use 30 minutes or more.")
    while True:
        ok = False
        try:
            ok = run(a.dump)
        except Exception as e:
            print("Fetch failed:", e)
        if not a.every:
            sys.exit(0 if ok else 1)
        time.sleep(a.every * 60)
