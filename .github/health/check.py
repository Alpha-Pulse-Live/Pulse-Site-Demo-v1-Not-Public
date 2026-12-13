#!/usr/bin/env python3
"""Site health check: is every page up, did every data job work, is every data file fresh?

Runs inside the "Site health: check pages and data" GitHub job. When it finds a problem it opens
ONE GitHub issue for the part of the site affected (label "site-alert", assigned to the repo owner),
which makes GitHub email the owner. While the problem lasts the issue is only edited, which sends
no email. A new kind of problem on the same part of the site adds a comment (one email). When the
problem is gone the issue is closed with a short note (one "all clear" email).

To keep the emails down to real problems:
  - a file that comes back empty, cut short or not valid JSON is downloaded again before it counts;
  - a problem must show up on CONFIRM_CHECKS checks in a row (default 2, so 15 minutes) before it
    opens an issue or adds a comment, so a short GitHub Pages hiccup sends nothing;
  - an issue only closes after the part of the site has been fine for CLEAR_CHECKS checks in a row
    (default 4, about an hour), so a problem that comes and goes doesn't send open/close pairs;
  - when several parts of the site break at once in the same way (pages or data files not loading),
    it is the website host, not the pages, so ONE "Whole website" alert is sent instead of one each.

Everything the check reads is the LIVE site (what visitors get), plus the GitHub Actions run history.

Settings come from environment variables (the workflow sets them):
  GITHUB_TOKEN, GITHUB_REPOSITORY    GitHub API access (given by Actions)
  BASE_URL      live site address (default https://<owner>.github.io/<repo>/)
  DRY_RUN=1     print what it would do, change nothing on GitHub
  LOOP_MINUTES  keep checking for this long (0 = check once)
  EVERY_MINUTES gap between checks (default 15)
  BROWSER=0     skip the headless-browser page check
  CONFIRM_CHECKS  checks in a row a problem must show before it alerts (default 2)
  CLEAR_CHECKS    checks in a row a part must be fine before its issue closes (default 4)
  RETRY_WAIT    seconds between download retries (default 20)
"""
import csv
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    LONDON = ZoneInfo("Europe/London")
except Exception:  # pragma: no cover
    LONDON = timezone.utc

REPO = os.environ.get("GITHUB_REPOSITORY", "mrmikerbrown-maker/Pulse-Site-Demo-v1-Not-Public")
OWNER, NAME = REPO.split("/")
BASE = os.environ.get("BASE_URL") or "https://%s.github.io/%s/" % (OWNER.lower(), NAME)
TOKEN = os.environ.get("GITHUB_TOKEN", "")
DRY = os.environ.get("DRY_RUN", "0") == "1"
# ALERTS=off (set in site-health.yml): every check still runs and is logged, and stalled data jobs are
# still restarted, but no issues are opened, commented on or closed, so no emails.
ALERTS_OFF = os.environ.get("ALERTS", "on").strip().lower() == "off"
LABEL = "site-alert"
UA = "pulse-site-health-check"
CONFIRM = max(1, int(os.environ.get("CONFIRM_CHECKS", "2")))
CLEAR = max(1, int(os.environ.get("CLEAR_CHECKS", "4")))
# If this many parts of the site fail at the same time only because pages/files didn't load or came
# back broken, it's the host (GitHub Pages), so one site-wide alert goes out instead.
HOST_BLIP_AREAS = 3

# ---------------------------------------------------------------------------------------------
# What to check. Edit here when a page or data job is added, moved or re-timed.
#
# Freshness of "generated" (when the job last wrote the file) is measured in WEEKDAY HOURS for
# jobs that only run Mon-Fri (so weekends don't count), otherwise in plain hours. GitHub often
# starts scheduled jobs hours late, so the limits leave room for that.
# "asof" limits count market days (weekdays minus that market's holidays) after the data's date.
# ---------------------------------------------------------------------------------------------
AREAS = [
    {"id": "home", "name": "Home page", "page": ""},
    {"id": "calendar", "name": "Economic calendar", "page": "calendar/",
     "workflows": ["calendar.yml"], "keep_running": "calendar.yml"},
    {"id": "index", "name": "Index Contribution", "page": "index-contribution-site/",
     "workflows": ["index-snapshot.yml", "index-spy.yml"]},
    {"id": "clock", "name": "Market Clock", "page": "clock/"},
    {"id": "earnings", "name": "Earnings Moves", "page": "earnings-moves/",
     "workflows": ["earnings-moves.yml"]},
    {"id": "surprises", "name": "Data Surprises", "page": "surprises/"},
    {"id": "release-playback", "name": "Release Playback", "page": "release-playback/",
     "workflows": ["release-playback.yml"]},
    {"id": "inflation-drivers", "name": "What's Driving Inflation?", "page": "inflation-drivers/",
     "workflows": ["inflation-drivers.yml"]},
    {"id": "thermometer", "name": "Economy Thermometer", "page": "economy-thermometer/",
     "workflows": ["economy-thermometer.yml"]},
    {"id": "central-banks", "name": "Central banks overview", "page": "central-banks/",
     "workflows": ["central-banks.yml"]},
    {"id": "cb-pricing", "name": "Central bank pricing (ECB / BoE)", "page": "cb-pricing/",
     "extra_pages": ["cb-pricing/#ecb", "cb-pricing/#boe"],
     "workflows": ["ecb-pricing.yml", "boe-pricing.yml"]},
    {"id": "fed", "name": "Fed scenario planner and Fed pricing", "page": "fed-scenario-planner/",
     "extra_pages": ["cb-pricing/#fed"], "workflows": ["fed-scenario-planner.yml"]},
    {"id": "cross-asset", "name": "Cross-Asset Moves", "page": "cross-asset/",
     "workflows": ["cross-asset.yml"], "keep_running": "cross-asset.yml"},
    {"id": "vol-monitor", "name": "Volatility Monitor", "page": "vol-monitor/",
     "workflows": ["cross-asset.yml"]},
    {"id": "yield-curve", "name": "Yield Curves", "page": "yield-curve/",
     "workflows": ["yield-curve.yml"]},
    {"id": "positioning", "name": "Speculator Positioning", "page": "cftc-positioning/",
     "workflows": ["cftc-positioning.yml"]},
    {"id": "glossary", "name": "Glossary", "page": "glossary/"},
]

# Shared files every page needs: if one breaks, the whole site looks broken.
SITE_FILES = ["nav.js", "glossary.js"]

# Market holidays (data dated on these days isn't expected). Add next year's each December.
HOLIDAYS = {
    "us": {"2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19",
           "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
           "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
           "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"},
    "target": {"2026-01-01", "2026-04-03", "2026-04-06", "2026-05-01", "2026-12-25",
               "2027-01-01", "2027-03-26", "2027-03-29"},
    "uk": {"2026-01-01", "2026-04-03", "2026-04-06", "2026-05-04", "2026-05-25", "2026-08-31",
           "2026-12-25", "2026-12-28",
           "2027-01-01", "2027-03-26", "2027-03-29", "2027-05-03", "2027-05-31", "2027-08-30",
           "2027-12-27", "2027-12-28"},
}


def now_utc():
    return datetime.now(timezone.utc)


def london(dt):
    return dt.astimezone(LONDON).strftime("%a %d %b %H:%M")


def parse_ts(s):
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


def weekday_hours(since, until):
    """Hours between two times that fall on Monday-Friday (UTC)."""
    total, t = 0.0, since
    while t < until:
        nxt = min(until, (t + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0))
        if t.weekday() < 5:
            total += (nxt - t).total_seconds() / 3600
        t = nxt
    return total


def market_days_after(d, today, cal):
    """Market days after date d, up to and including today."""
    n, x = 0, d + timedelta(days=1)
    while x <= today:
        if x.weekday() < 5 and x.isoformat() not in HOLIDAYS.get(cal, ()):
            n += 1
        x += timedelta(days=1)
    return n


def ago(hours):
    return "%d hours" % round(hours) if hours < 48 else "%.1f days" % (hours / 24)


# ---------------------------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------------------------
def http(url, tries=3, wait=int(os.environ.get("RETRY_WAIT", "20")), timeout=30, good=None):
    """GET a URL, retrying. Returns (status, bytes or None, error text).
    good(bytes) -> bool: if given, a reply that fails it (e.g. empty or cut short) is fetched again;
    the last reply is returned if it never passes."""
    last = (0, None, "")
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Cache-Control": "no-cache"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                last = (r.status, r.read(), "")
            if good is None or good(last[1]):
                return last
            print("  (odd reply from %s: HTTP %s, %d bytes, starts %r%s)" % (
                url, last[0], len(last[1]), last[1][:60], " - trying again" if i < tries - 1 else ""))
        except urllib.error.HTTPError as e:
            last = (e.code, None, "HTTP %d" % e.code)
        except Exception as e:  # timeouts, DNS, connection resets
            last = (0, None, str(e)[:120])
        if i < tries - 1:
            time.sleep(wait)
    return last


def live(path):
    return BASE + path + ("&" if "?" in path else "?") + "t=%d" % time.time()


def api(method, path, body=None, ok=(200, 201, 204)):
    url = "https://api.github.com/repos/%s%s" % (REPO, path)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + TOKEN, "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        if e.code in ok:
            return {}
        raise RuntimeError("GitHub API %s %s -> HTTP %d %s" % (method, path, e.code, e.read()[:200]))


# ---------------------------------------------------------------------------------------------
# Checks. Each returns a list of (kind, text). "kind" is stable for the same sort of problem;
# "text" can change (e.g. "40 hours old" -> "41 hours old") without counting as a new problem.
# ---------------------------------------------------------------------------------------------
def _is_json(b):
    try:
        json.loads(b)
        return True
    except Exception:
        return False


def _is_page(b):
    return len(b) >= 300 and b"<" in b[:200]


def get_json(path, problems, label):
    st, body, err = http(live(path), good=_is_json)
    if body is None:
        problems.append(("fetch:" + path, "%s (%s) could not be downloaded: %s" % (label, path, err)))
        return None
    try:
        return json.loads(body)
    except Exception:
        problems.append(("broken:" + path, "%s (%s) is not valid JSON, so the page can't read it" % (label, path)))
        return None


def check_generated(d, path, label, max_hours, weekdays_only, problems):
    g = d.get("generated") if isinstance(d, dict) else None
    if not g:
        problems.append(("nostamp:" + path, "%s (%s) has no 'generated' time" % (label, path)))
        return
    t = parse_ts(g)
    hours = weekday_hours(t, now_utc()) if weekdays_only else (now_utc() - t).total_seconds() / 3600
    if hours > max_hours:
        problems.append(("stale:" + path, "%s last refreshed %s London, %s ago%s (limit %d)" % (
            label, london(t), ago(hours), " counting weekdays only" if weekdays_only else "", max_hours)))


def check_asof(day, path, label, max_days, cal, problems):
    if not day:
        return
    d = date.fromisoformat(day[:10])
    n = market_days_after(d, now_utc().date(), cal)
    if n > max_days:
        problems.append(("old:" + path, "%s data is dated %s, %d market days old (limit %d)" % (
            label, d.strftime("%a %d %b"), n, max_days)))


def check_problem_list(d, path, label, problems):
    for p in (d.get("problems") or []) if isinstance(d, dict) else []:
        p = str(p)
        if p == "path":
            p = "the futures prices could not be fetched, so pricing is from an earlier day"
        kind = "source:" + path + ":" + re.sub(r"\d+", "N", p)[:80]
        problems.append((kind, "%s - last run reported: %s" % (label, p)))


def data_checks(area_id, problems):
    if area_id == "calendar":
        d = get_json("calendar/data/calendar.json", problems, "Calendar data")
        if d:
            now = now_utc()
            # Rolling window (fetch.py window): from 7 days ago to 7 days ahead. It should roll each day.
            want = (now.date() - timedelta(days=7)).isoformat()
            grace = now.hour < 3  # a few hours to roll over after midnight
            if d.get("window_start") != want and not grace:
                problems.append(("week", "Calendar window starts %s (should be %s): it has not rolled forward" % (
                    d.get("window_start"), want)))
            # Two different times in the file:
            #   "fetched" = the feed was last read OK (saved at least every 3 hours, even when nothing
            #               changed). If that's old, the fetch itself is broken.
            #   "checked" = the calendar last CHANGED. Quiet spells are normal (e.g. no releases
            #               between Wednesday 15:30 and Thursday 07:00 London), so a long gap only
            #               counts as a problem if releases were due in that gap and none came in.
            if d.get("fetched"):
                h = (now - parse_ts(d["fetched"])).total_seconds() / 3600
                if h > 4:
                    problems.append(("fetch:calendar", "Calendar feed last read successfully %s London, "
                                     "%s ago (limit 4)" % (london(parse_ts(d["fetched"])), ago(h))))
            if d.get("checked"):
                changed = parse_ts(d["checked"])
                due = [e for e in d.get("events") or []
                       if e.get("actual") is None and e.get("t")
                       and changed < parse_ts(e["t"]) <= now - timedelta(hours=2)]
                h = weekday_hours(changed, now)
                if len(due) >= 3 and h > 8:
                    eg = ", ".join("%s %s" % (e.get("c"), e.get("name")) for e in due[:3])
                    problems.append(("stale:calendar", "Calendar data last changed %s London, %s ago, but "
                                     "%d releases were due since then and none came in (e.g. %s)" % (
                                         london(changed), ago(h), len(due), eg)))
    elif area_id == "index":
        st, body, err = http(live("index-contribution-site/spy-weights.csv"), good=lambda b: len(b) > 100)
        if body is None:
            problems.append(("fetch:spy", "SPY weights file could not be downloaded: " + err))
        else:
            first = body.decode("utf-8", "replace").splitlines()[:1]
            asof = first[0].split(",")[1] if first and first[0].startswith("asof,") else None
            if not asof:
                problems.append(("broken:spy", "SPY weights file has no 'asof' date on its first line"))
            else:
                check_asof(asof, "spy", "SPY weights", 3, "us", problems)
        st, body, err = http(live("index-contribution-site/periods.csv"), good=lambda b: len(b) > 100)
        if body is None:
            problems.append(("fetch:periods", "Week/Month/YTD closes file could not be downloaded: " + err))
        else:
            head = next(csv.reader(io.StringIO(body.decode("utf-8", "replace"))), [])
            last = head[-1] if len(head) > 1 else None
            if not last or not re.match(r"\d{4}-\d\d-\d\d$", last):
                problems.append(("broken:periods", "Week/Month/YTD closes file has an unexpected header"))
            else:
                check_asof(last, "periods", "Last saved US session (Index Contribution)", 2, "us", problems)
        # The page reads the Google Sheet live during New York hours.
        sheet = ("https://docs.google.com/spreadsheets/d/e/2PACX-1vSE9500jiKFvBw_k0q2m8CPaZ3VbZNv0uIYCe-"
                 "QSnXpbASoqvwr2RW2hocHl5NVQejXIfVe4CdhX67h/pub?gid=454467433&single=true&output=csv")
        st, body, err = http(sheet)
        if body is None or b"IDX_SPX" not in body:
            problems.append(("sheet", "The published Google Sheet (live index numbers) isn't answering properly: %s"
                             % (err or "no IDX_SPX row")))
    elif area_id == "cross-asset":
        # The page reads data.json straight from the repo (raw.githubusercontent.com), not from
        # the published site, because the job saves every 5 minutes without republishing.
        st, body, err = http("https://raw.githubusercontent.com/%s/main/cross-asset/data.json?t=%d"
                             % (REPO, time.time()))
        d = None
        if body is None:
            problems.append(("fetch:cross-asset", "Cross-asset data could not be downloaded: " + err))
        else:
            try:
                d = json.loads(body)
            except Exception:
                problems.append(("broken:cross-asset", "Cross-asset data is not valid JSON"))
        if d:
            if in_cross_asset_hours(now_utc() - timedelta(minutes=45)) and d.get("asof"):
                age = (now_utc() - parse_ts(d["asof"])).total_seconds() / 60
                if age > 45:
                    problems.append(("stale:cross-asset", "Cross-asset prices last updated %s London, "
                                     "%d minutes ago (limit 45 during 07:00-22:00 London on weekdays)"
                                     % (london(parse_ts(d["asof"])), age)))
            if d.get("missing"):
                problems.append(("missing:cross-asset", "Cross-asset prices missing for: "
                                 + ", ".join(map(str, d["missing"]))[:200]))
    elif area_id == "release-playback":
        d = get_json("release-playback/data.json", problems, "Release playback data")
        if d:
            check_generated(d, "release-playback", "Release playback data", 30, True, problems)
            check_problem_list(d, "release-playback", "Release playback data", problems)
    elif area_id == "inflation-drivers":
        d = get_json("inflation-drivers/data.json", problems, "Inflation drivers data")
        if d:
            check_generated(d, "inflation-drivers", "Inflation drivers data", 30, True, problems)
            check_problem_list(d, "inflation-drivers", "Inflation drivers data", problems)
    elif area_id == "yield-curve":
        d = get_json("yield-curve/data.json", problems, "Yield curve data")
        if d:
            check_generated(d, "yield-curve", "Yield curve data", 30, True, problems)
            check_problem_list(d, "yield-curve", "Yield curve data", problems)
    elif area_id == "positioning":
        # Weekly CFTC data: positions dated Tuesday, published Friday (a few days later in US
        # holiday weeks). The job runs Fri, Sat, Mon and Tue, so it never sits idle 4+ days.
        d = get_json("cftc-positioning/data.json", problems, "Positioning data")
        if d:
            check_generated(d, "positioning", "Positioning data", 100, False, problems)
            check_asof(d.get("asof"), "positioning", "Positioning data", 11, "us", problems)
    elif area_id == "earnings":
        d = get_json("earnings-moves/data.json", problems, "Earnings data")
        if d:
            check_generated(d, "earnings", "Earnings data", 36, True, problems)
            check_asof(d.get("session"), "earnings", "Earnings data", 2, "us", problems)
            check_problem_list(d, "earnings", "Earnings data", problems)
    elif area_id == "thermometer":
        d = get_json("economy-thermometer/data.json", problems, "Thermometer data")
        if d:
            check_generated(d, "thermometer", "Thermometer data", 42, False, problems)
            if d.get("demo"):
                problems.append(("demo:thermometer", "Thermometer is showing DEMO data, not real data"))
    elif area_id == "central-banks":
        d = get_json("central-banks/data.json", problems, "Central bank data")
        if d:
            check_generated(d, "central-banks", "Central bank data", 36, False, problems)
            if d.get("demo"):
                problems.append(("demo:central-banks", "Central banks page is showing DEMO data, not real data"))
    elif area_id == "cb-pricing":
        d = get_json("ecb-pricing/data.json", problems, "ECB pricing data")
        if d:
            check_generated(d, "ecb", "ECB pricing data", 36, True, problems)
            check_asof((d.get("path") or {}).get("asof"), "ecb", "ECB pricing", 2, "target", problems)
            check_problem_list(d, "ecb", "ECB pricing data", problems)
        d = get_json("boe-pricing/data.json", problems, "BoE pricing data")
        if d:
            check_generated(d, "boe", "BoE pricing data", 30, True, problems)
            # The Bank publishes its curve 1-2 days behind, hence 3.
            check_asof((d.get("path") or {}).get("asof"), "boe", "BoE pricing", 3, "uk", problems)
            check_problem_list(d, "boe", "BoE pricing data", problems)
    elif area_id == "fed":
        d = get_json("fed-scenario-planner/data.json", problems, "Fed pricing data")
        if d:
            check_generated(d, "fed", "Fed pricing data", 36, True, problems)
            check_asof((d.get("path") or {}).get("asof"), "fed", "Fed pricing", 2, "us", problems)
            check_problem_list(d, "fed", "Fed pricing data", problems)
        d = get_json("fed-scenario-planner/fomc.json", problems, "Fed-day history")
        if d:
            check_generated(d, "fomc", "Fed-day history", 36, True, problems)


def page_check(path, problems):
    st, body, err = http(live(path.split("#")[0]), good=_is_page)
    if body is None:
        problems.append(("down:" + path, "Page %s is not loading (%s)" % (BASE + path, err)))
        return False
    if len(body) < 300 or b"<" not in body[:200]:
        problems.append(("down:" + path, "Page %s came back nearly empty" % (BASE + path)))
        return False
    return True


# ---------------------------------------------------------------------------------------------
# Headless browser: catches a page that loads but breaks in the browser (a JavaScript error,
# or the page's own "could not load the data" message).
# ---------------------------------------------------------------------------------------------
class Browser:
    def __init__(self):
        self.pw = self.browser = None
        if os.environ.get("BROWSER", "1") == "0":
            return
        try:
            from playwright.sync_api import sync_playwright
            self.pw = sync_playwright().start()
            self.browser = self.pw.chromium.launch()
        except Exception as e:
            print("Browser check off (Playwright not available: %s)" % str(e)[:100])
            self.browser = None

    def check(self, path):
        """Returns a list of problem texts for this page (empty when fine)."""
        if not self.browser:
            return []
        out = []
        page = self.browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e).splitlines()[0][:160]))
        try:
            page.goto(BASE + path, wait_until="load", timeout=45000)
            page.wait_for_timeout(6000)  # let the page fetch its data and draw
            text = page.inner_text("body")
            m = re.search(r"[^.\n]*could not load[^.\n]*\.?", text, re.I)
            if m:
                out.append("Page %s shows: \"%s\"" % (BASE + path, m.group(0).strip()[:160]))
        except Exception as e:
            out.append("Page %s did not finish loading in a browser (%s)" % (BASE + path, str(e).splitlines()[0][:120]))
        finally:
            page.close()
        for e in errors:
            out.append("Page %s has a JavaScript error: %s" % (BASE + path, e))
        return out

    def close(self):
        try:
            if self.browser:
                self.browser.close()
            if self.pw:
                self.pw.stop()
        except Exception:
            pass


# ---------------------------------------------------------------------------------------------
# GitHub Actions: did each data job's last run fail? Is the calendar job running?
# ---------------------------------------------------------------------------------------------
def last_finished_run(wf):
    runs = api("GET", "/actions/workflows/%s/runs?branch=main&per_page=15" % wf).get("workflow_runs", [])
    for r in runs:
        if r["status"] == "completed" and r["conclusion"] not in ("cancelled", "skipped"):
            return r
    return None


def is_running(wf):
    for st in ("in_progress", "queued", "pending", "waiting"):
        if api("GET", "/actions/workflows/%s/runs?status=%s&per_page=1" % (wf, st)).get("total_count"):
            return True
    return False


KICKED = {}  # workflow -> time this check last started it


def in_cross_asset_hours(t):
    """Weekdays 07:00-22:00 London: when the cross-asset job refreshes prices."""
    lt = t.astimezone(LONDON)
    return lt.weekday() < 5 and 7 <= lt.hour < 22


# ---------------------------------------------------------------------------------------------
# Catch-up: GitHub often starts once- or twice-a-day jobs many hours late, or skips them (on
# Mon 30 Nov 2026 the 16:45 Yield Curves run started at 07:17 the next morning and the 22:40
# Release Playback run never started). This check runs every 15 minutes on its own chain, so it
# reads each job's schedule from its workflow file and, if a scheduled time passed more than
# CATCHUP_GRACE minutes ago and no run has started since, starts the job itself. A late GitHub
# run that turns up afterwards is harmless: the jobs just fetch and save the latest data again.
# Hourly schedules (calendar, cross-asset, this check) are left alone: they keep themselves going.
# ---------------------------------------------------------------------------------------------
CATCHUP_GRACE = 20
WF_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "workflows")
CAUGHT_UP = {}  # workflow -> scheduled time this check last started it for


def _cron_field(spec, lo, hi):
    vals = set()
    for part in spec.split(","):
        if part == "*":
            vals.update(range(lo, hi + 1))
        elif "-" in part:
            a, b = part.split("-")
            vals.update(range(int(a), int(b) + 1))
        else:
            vals.add(int(part))
    return vals


def daily_crons(wf):
    """(minute, hour, set of cron weekdays 0-6 Sun-Sat) for each fixed-time schedule in a workflow."""
    try:
        text = open(os.path.join(WF_DIR, wf)).read()
    except OSError:
        return []
    out = []
    for m in re.finditer(r'cron:\s*"([^"]+)"', text):
        f = m.group(1).split()
        if len(f) != 5 or not f[0].isdigit() or not f[1].isdigit() or f[2] != "*" or f[3] != "*":
            continue
        dows = {d % 7 for d in _cron_field(f[4], 0, 7)}
        out.append((int(f[0]), int(f[1]), dows))
    return out


def last_slot(wf, now):
    """The latest scheduled start of wf that is at least CATCHUP_GRACE minutes ago (UTC)."""
    best = None
    cutoff = now - timedelta(minutes=CATCHUP_GRACE)
    for minute, hour, dows in daily_crons(wf):
        for back in range(8):
            day = (cutoff - timedelta(days=back)).date()
            t = datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc)
            if t <= cutoff and (day.weekday() + 1) % 7 in dows:
                if best is None or t > best:
                    best = t
                break
    return best


def catch_up(wf):
    slot = last_slot(wf, now_utc())
    if slot is None or CAUGHT_UP.get(wf) == slot:
        return
    runs = api("GET", "/actions/workflows/%s/runs?branch=main&per_page=3" % wf).get("workflow_runs", [])
    if runs and parse_ts(runs[0]["created_at"]) >= slot - timedelta(minutes=1):
        return  # a run has started since the scheduled time
    print("  %s: GitHub hasn't started the %s London run yet: starting it" % (wf, london(slot)))
    if not DRY:
        api("POST", "/actions/workflows/%s/dispatches" % wf, {"ref": "main"})
    CAUGHT_UP[wf] = slot


def job_checks(area, problems):
    for wf in area.get("workflows", []):
        try:
            catch_up(wf)
        except Exception as e:
            print("  (could not check the schedule of %s: %s)" % (wf, e))
    for wf in area.get("workflows", []):
        try:
            r = last_finished_run(wf)
        except Exception as e:
            print("  (could not read runs for %s: %s)" % (wf, e))
            continue
        if r and r["conclusion"] != "success":
            problems.append(("job:" + wf, "The job \"%s\" failed on its last run (%s London). Log: %s" % (
                r["name"], london(parse_ts(r["created_at"])), r["html_url"])))
    wf = area.get("keep_running")
    if wf:
        # GitHub skips many of the calendar's hourly starts, leaving it switched off for hours.
        # If it isn't running, start it; only complain if starting it didn't work.
        try:
            if is_running(wf):
                KICKED.pop(wf, None)
            elif wf in KICKED and (now_utc() - KICKED[wf]).total_seconds() > 1200:
                problems.append(("notrunning:" + wf, "The %s job is not running, and starting it "
                                 "automatically at %s London didn't work" % (area["name"], london(KICKED[wf]))))
            elif wf not in KICKED:
                print("  %s is not running: starting it" % wf)
                if not DRY:
                    api("POST", "/actions/workflows/%s/dispatches" % wf, {"ref": "main"})
                KICKED[wf] = now_utc()
        except Exception as e:
            print("  (could not check/start %s: %s)" % (wf, e))


# ---------------------------------------------------------------------------------------------
# Issues = the alerts.
# ---------------------------------------------------------------------------------------------
def marker(aid):
    return "<!-- site-alert:%s -->" % aid


def kinds_in(body):
    m = re.search(r"<!-- kinds:(.*?) -->", body or "", re.S)
    return set(json.loads(m.group(1))) if m else set()


def render(area, probs, first_seen):
    url = BASE + area.get("page", "")
    lines = [marker(area["id"]), "<!-- kinds:%s -->" % json.dumps(sorted({k for k, _ in probs})), "",
             "**%s** has a problem:" % area["name"], ""]
    lines += ["- " + t for _, t in probs]
    lines += ["", "Page: " + url, "First noticed: %s London" % first_seen, "",
              "This issue was opened by the site health check. It closes itself (and emails you) once "
              "the problem is gone. To look into it, open the page above or the job log, or ask Claude "
              "with a link to this issue."]
    return "\n".join(lines)


def open_issues():
    out = {}
    for i in api("GET", "/issues?labels=%s&state=open&per_page=100" % LABEL):
        m = re.search(r"<!-- site-alert:([\w-]+) -->", i.get("body") or "")
        if m:
            out[m.group(1)] = i
    return out


def ensure_label():
    try:
        api("POST", "/labels", {"name": LABEL, "color": "d73a4a",
                                "description": "Opened automatically by the site health check"}, ok=(422,))
    except Exception as e:
        print("  (label: %s)" % e)


def sync_issues(found, state, skip_close=()):
    """found: {area_id: (area, [(kind, text), ...])} - everything seen on THIS check.
    state: {"seen": set of "area|kind" seen on the previous check(s), "streak": {key: checks in a row},
            "clean": {area_id: clean checks in a row}} - kept between checks by main().
    A problem only alerts once it has shown up CONFIRM checks in a row (or its issue is already open
    and lists it). An open issue only closes after CLEAR clean checks in a row."""
    streak = state["streak"]
    now_keys = {"%s|%s" % (aid, k) for aid, (_, probs) in found.items() for k, _ in probs}
    for key in list(streak):
        if key not in now_keys:
            del streak[key]
    for key in now_keys:
        streak[key] = streak.get(key, 0) + 1
    for aid in [a["id"] for a in AREAS] + ["site"]:
        if aid in found:
            state["clean"][aid] = 0
        elif aid not in skip_close:
            state["clean"][aid] = state["clean"].get(aid, 0) + 1

    if ALERTS_OFF:
        for aid, (_, probs) in found.items():
            for k, t in probs:
                if streak.get("%s|%s" % (aid, k), 0) >= CONFIRM:
                    print("  (alerts off, would alert) [%s] %s" % (aid, t))
        return
    if DRY and not TOKEN:
        print("  (no GitHub token: not looking at issues)")
        return
    existing = open_issues()
    stamp = london(now_utc())
    for aid, (area, probs) in found.items():
        issue = existing.get(aid)
        old_kinds = kinds_in(issue["body"]) if issue else set()
        confirmed = [(k, t) for k, t in probs
                     if k in old_kinds or streak.get("%s|%s" % (aid, k), 0) >= CONFIRM]
        for k, t in probs:
            if (k, t) not in confirmed:
                print("  (seen on %d of the %d checks in a row needed to alert) [%s] %s" % (
                    streak.get("%s|%s" % (aid, k), 0), CONFIRM, aid, t))
        if not confirmed:
            continue
        if not issue:
            title = "Site alert: %s - %s" % (area["name"], confirmed[0][1][:90])
            print("  OPEN issue: " + title)
            if not DRY:
                api("POST", "/issues", {"title": title, "body": render(area, confirmed, stamp),
                                        "labels": [LABEL], "assignees": [OWNER]})
            continue
        m = re.search(r"First noticed: (.*?) London", issue["body"] or "")
        body = render(area, confirmed, m.group(1) if m else stamp)
        new = [t for k, t in confirmed if k not in old_kinds]
        if new:
            print("  COMMENT on #%d: new problem(s)" % issue["number"])
            if not DRY:
                api("POST", "/issues/%d/comments" % issue["number"],
                    {"body": "New problem on top of the one(s) above:\n\n" + "\n".join("- " + t for t in new)})
        if body != issue["body"]:
            print("  update #%d (no email)" % issue["number"])
            if not DRY:
                api("PATCH", "/issues/%d" % issue["number"], {"body": body})
    for aid, issue in existing.items():
        if aid in found or aid in skip_close:
            continue
        clean = state["clean"].get(aid, 0)
        if clean < CLEAR:
            print("  #%d (%s) fine on %d of %d checks needed before closing" % (issue["number"], aid, clean, CLEAR))
            continue
        print("  CLOSE #%d (%s is fine again)" % (issue["number"], aid))
        if not DRY:
            api("POST", "/issues/%d/comments" % issue["number"],
                {"body": "All clear: the health check has found no problems here since %s London "
                         "(%d checks in a row), so this is closed. A new issue opens if it happens again." % (
                             london(now_utc() - timedelta(minutes=15 * (CLEAR - 1))), clean)})
            api("PATCH", "/issues/%d" % issue["number"], {"state": "closed", "state_reason": "completed"})


# Problems that only mean "the file/page didn't arrive properly" - the host's fault when many at once.
HOSTY = ("down:", "fetch:", "broken:")


def run_once(browser, state):
    print("== Check at %s London (%s)" % (london(now_utc()), BASE))
    found = {}

    # 1. Is the site there at all? If the home page and most pages are down, send ONE alert.
    site_probs = []
    for f in SITE_FILES:
        st, body, err = http(live(f), good=lambda b: len(b) > 100)
        if body is None or len(body) <= 100:
            site_probs.append(("down:" + f, "Shared file %s (menu/glossary on every page) is not loading: %s" % (
                f, err or "came back empty")))
    down = []
    for a in AREAS:
        p = []
        if not page_check(a["page"], p):
            down.append((a, p))
    if len(down) * 2 >= len(AREAS):
        site_probs.append(("site-down", "%d of %d pages are not loading - the whole site looks down. "
                           "Example: %s" % (len(down), len(AREAS), down[0][1][0][1])))
        found["site"] = ({"id": "site", "name": "Whole website", "page": ""}, site_probs)
        print("  Site down: only the site-wide alert is sent this round")
        sync_issues(found, state, skip_close=[a["id"] for a in AREAS])
        return
    down_ids = {a["id"]: p for a, p in down}

    # 2. Each part of the site.
    for a in AREAS:
        print("  checking %s ..." % a["id"])
        probs = list(down_ids.get(a["id"], []))
        if not probs:
            for extra in a.get("extra_pages", []):
                page_check(extra, probs)
        data_checks(a["id"], probs)
        if a["id"] == "home" and os.environ.get("TEST_ALERT") == "1":
            probs.append(("test", "TEST ALERT to check the emails reach you. Nothing is wrong; "
                                  "this closes itself after about an hour."))
        job_checks(a, probs)
        if not probs:
            # Only open a browser when the page itself is up. Like every problem, a browser
            # complaint must show up on CONFIRM checks in a row before it alerts.
            for path in [a["page"]] + a.get("extra_pages", []):
                for t in browser.check(path):
                    probs.append(("browser:" + path + ":" + re.sub(r"\d+", "N", t)[:80], t))
        for k, t in probs:
            print("  [%s] %s" % (a["id"], t))
        if probs:
            found[a["id"]] = (a, probs)

    # 3. Several parts failing at once only because files didn't arrive = the host, not the pages.
    hosty = [aid for aid, (_, probs) in found.items() if all(k.startswith(HOSTY) for k, _ in probs)]
    if len(hosty) >= HOST_BLIP_AREAS:
        names = ", ".join(found[aid][0]["name"] for aid in hosty)
        site_probs.append(("host", "%d parts of the site could not load their pages or data properly at the "
                           "same time (%s). This is usually GitHub Pages having a hiccup, not a fault in the "
                           "pages. Example: %s" % (len(hosty), names, found[hosty[0]][1][0][1])))
        print("  %d parts failed to load at once (%s): one site-wide alert instead" % (len(hosty), names))
        for aid in hosty:
            del found[aid]
    if site_probs:
        found["site"] = ({"id": "site", "name": "Whole website", "page": ""}, site_probs)

    if not found:
        print("  All fine")
    sync_issues(found, state, skip_close=hosty if len(hosty) >= HOST_BLIP_AREAS else ())


def main():
    loop_min = float(os.environ.get("LOOP_MINUTES", "0"))
    every = float(os.environ.get("EVERY_MINUTES", "15"))
    end = time.time() + loop_min * 60
    if DRY:
        print("DRY RUN: nothing will be changed on GitHub")
    if ALERTS_OFF:
        print("ALERTS=off: checks run and are logged, but no alert issues (emails) are sent")
    if not DRY and not ALERTS_OFF:
        ensure_label()
    browser = Browser()
    state = {"streak": {}, "clean": {}}
    failures = 0
    try:
        while True:
            started = time.time()
            try:
                run_once(browser, state)
                failures = 0
            except Exception as e:
                failures += 1
                print("Check failed: %s" % e)
                if failures >= 3:
                    raise
            if time.time() + every * 60 > end:
                break
            time.sleep(max(0, every * 60 - (time.time() - started)))
    finally:
        browser.close()


if __name__ == "__main__":
    sys.exit(main())
