# Site health check

The job **Site health: check pages and data** (`.github/workflows/site-health.yml`) checks the live site every 15 minutes, all day, every day. It's free: the repo is public, so GitHub doesn't charge for Actions minutes, and it uses no Claude tokens.

## What it checks

| Part of the site | Page loads | Data job's last run | Data freshness |
|---|---|---|---|
| Home, Clock, Surprises, Glossary | yes | none | none |
| This week (calendar) | yes | yes, and the job restarts itself if it stops | still showing this week; the feed was read OK in the last 4 hours; and if 3+ releases were due 2 hours ago or more, at least one came in (a quiet night with nothing due is fine) |
| Index Contribution | yes | both jobs | SPY weights at most 3 US market days old, last session at most 2, Google Sheet answering |
| Earnings Moves | yes | yes | refreshed within 36 weekday hours, session at most 2 US market days old, no source failures reported |
| Economy Thermometer | yes | yes | refreshed within 42 hours, not demo data |
| Central banks overview | yes | yes | refreshed within 36 hours, not demo data |
| Central bank pricing (ECB, BoE) | yes, including the #ecb and #boe tabs | both jobs | ECB within 36 weekday hours and 2 market days; BoE within 30 weekday hours and 3 UK market days (the Bank publishes late); no source failures |
| Fed planner and Fed pricing | yes, including cb-pricing #fed | yes | within 36 weekday hours and 2 US market days; no source failures |
| Cross-Asset Moves | yes | yes, and the job is restarted if it stops | prices at most 45 minutes old on weekdays 07:00-22:00 London (read from the repo copy the page uses); no missing prices |
| Yield Curves | yes | yes | refreshed within 30 weekday hours; no source failures |
| Speculator Positioning | yes | yes | refreshed within 100 hours; positions dated at most 11 US market days ago |
| Whole site | nav.js and glossary.js | none | none |

"Page loads" means two things. First, the page answers. Second, in a real (headless) browser it has no JavaScript error and doesn't show its own "could not load" message. Like every problem, a browser problem has to show up on two checks in a row before it alerts, so a page caught halfway through an update doesn't send an email.

All data is read from the **live** site, so a GitHub Pages build that fails to publish also shows up as stale data.

## Alerts are paused (13 Dec 2026)

Emails are switched **off** until the site goes live. The checks still run every 15 minutes and you can read the results in the job log. To turn emails back on, edit `.github/workflows/site-health.yml` on GitHub and change `ALERTS: "off"` to `ALERTS: "on"`.

## How the alert reaches you

Each problem opens a GitHub **issue** labelled `site-alert`, with one issue for each part of the site. The issue is assigned to the repo owner, so GitHub emails you.

- **Problem starts:** 1 email, but only once it has shown up on **2 checks in a row** (15 minutes). A blip that is gone by the next check sends nothing.
- **Problem continues:** no more emails. The issue text is quietly kept up to date.
- **A different problem on the same page:** 1 email, as a comment on the open issue (also only after 2 checks in a row).
- **Problem fixed:** once the page has been fine for **4 checks in a row** (about an hour), the issue closes itself with an "All clear" comment, which sends 1 email. A problem that comes and goes inside that hour doesn't send open/close pairs.
- **Whole site down, or 3+ pages failing to load at once:** 1 "Whole website" email in total, not one per page. This is usually GitHub Pages having a hiccup.

Before a page or data file counts as broken (empty, cut short, or not valid JSON) it is downloaded again up to 3 times, 20 seconds apart. The job log shows what came back each time.

On Sun 13 Dec 2026 the live site served empty or cut-short pages and data files on the 19:16 and 19:31 checks, a different set each time, while the files in the repo were fine. The old rules opened and closed 13 issues in 15 minutes. Under these rules that would have been one "Whole website" email.

## Changing a limit

The limits and the list of pages are at the top of `check.py`, in `AREAS`, and in `data_checks()`. The market holiday lists in `HOLIDAYS` need next year's dates added each December.
