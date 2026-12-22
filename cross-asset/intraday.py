"""Homepage mini charts: writes intraday.json with the last 48 hours of trading for the S&P 500 and Gold tiles.

  python intraday.py

15-minute closes from the same free TradingView chart feed as build.py (real traded prices, no roll adjustment,
so the chart ends at the price shown on the tile). 48 hours of trading = 192 bars of 15 minutes; weekends and the
daily one-hour break have no bars, so on a Monday the chart reaches back into Friday.
S&P 500 futures are asked for by their exact contract (e.g. ESH2027 = March 2027), worked out from the date: the
free feed's "ES1!" 15-minute chart stopped updating at the December 2026 expiry (Fri 18 Dec) and kept serving the
same old bars. "ES1!" stays as the fallback.
Run by the cross-asset job every 5 minutes on weekdays, straight after build.py.
"""
import datetime as dt, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from feeds import tradingview as feed

MARKETS = {"spx": "CME_MINI:ES1!", "gold": "TVC:GOLD"}   # tile id -> ticker (same as markets.csv)
BARS = 48 * 4                                           # 48 hours of 15-minute bars
OUT = os.path.join(HERE, "intraday.json")
STALE = 3 * 86400       # never keep an old chart whose last bar is over 3 days old (covers a normal weekend)


def es_contract(today):
    """Front-month E-mini S&P 500 contract, e.g. CME_MINI:ESH2027. Contracts expire on the third Friday of
    March, June, September and December; from expiry day on, the next one is the front month (as on the tile)."""
    y, m = today.year, today.month
    while True:
        if m % 3 == 0:
            first = dt.date(y, m, 1)
            expiry = first + dt.timedelta(days=(4 - first.weekday()) % 7 + 14)
            if today < expiry:
                return "CME_MINI:ES%s%d" % ("HMUZ"[m // 3 - 1], y)
        m += 1
        if m > 12:
            y, m = y + 1, 1


def fetch(tickers, now):
    """15-minute closes from the first ticker that gives a full, up-to-date chart."""
    for tk in tickers:
        try:
            bars = feed.history(tk, n=BARS + 20, adjusted=False, resolution="15")[-BARS:]
        except Exception as e:
            print("intraday", tk, "failed:", e)
            continue
        if len(bars) <= 20:
            print("intraday", tk, "gave only", len(bars), "bars")
        elif now - bars[-1][0] > STALE:
            print("intraday", tk, "is stale, last bar", dt.datetime.fromtimestamp(bars[-1][0], dt.timezone.utc))
        else:
            print("intraday", tk, "last bar", dt.datetime.fromtimestamp(bars[-1][0], dt.timezone.utc))
            return bars
    return []


def main():
    try:
        old = json.load(open(OUT)).get("series", {})
    except Exception:
        old = {}
    series = {}
    now = dt.datetime.now(dt.timezone.utc)
    for k, tk in MARKETS.items():
        tickers = [es_contract(now.date()), tk] if k == "spx" else [tk]
        bars = fetch(tickers, now.timestamp())
        # Keep the last good chart if the feed has a bad moment, rather than blanking the tile,
        # but only while it is recent: an old chart with today's price stuck on the end is wrong (the tile hides it).
        keep = old.get(k, [])
        if keep and now.timestamp() - keep[-1][0] > STALE:
            keep = []
        series[k] = [[int(t), round(c, 2)] for t, c in bars] if bars else keep
    json.dump({"asof": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "bars": "15min",
               "series": series}, open(OUT, "w"), separators=(",", ":"))
    print("intraday:", {k: len(v) for k, v in series.items()})


if __name__ == "__main__":
    main()
