#!/usr/bin/env python3
"""Read the LIVE job feed, measure it, and pick roles for posts.

Facts about jobs come only from https://yirehcareers.vercel.app/jobs.json, fetched the day a post is made
(skill: Boundaries). Nothing here writes to the site or the pipeline.

    python3 social/tools/feed.py stats            # today's numbers, as JSON
    python3 social/tools/feed.py wide --limit 10  # roles open to many countries, newest first
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import urllib.request
from pathlib import Path

FEED_URL = "https://yirehcareers.vercel.app/jobs.json"
SITE = "https://yirehcareers.vercel.app/"

# Audience scope. KT decided 26 Nov 2026: "people outside the US, wherever they live" (drafts/decisions/
# 2026-11-26-who-to-target.md). "africa_asia" (the first brief) stays available via YC_SOCIAL_SCOPE.
import os
SCOPES = {
    "africa_asia": {"EMEA", "Africa", "APAC", "Asia", "Asia Pacific", "Europe, Middle East, Africa"},
    "outside_us": {"EMEA", "Africa", "APAC", "Asia", "Asia Pacific", "Europe, Middle East, Africa", "Europe",
                   "European Union", "Latin America", "South America", "Caribbean", "Middle East", "ANZ", "Americas", "North America"},
}
SCOPE = os.environ.get("YC_SOCIAL_SCOPE", "outside_us")
AUDIENCE_REGIONS = SCOPES[SCOPE]
# Companies whose names are hiring systems: never featured (no post names a hiring system).
SKIP_COMPANIES = {"ashby", "greenhouse", "lever", "workable", "personio", "recruitee", "workday"}
EXCLUDE_FILE = Path(__file__).resolve().parents[1] / "data" / "exclude_jobs.json"


def excluded() -> dict:
    try:
        return json.loads(EXCLUDE_FILE.read_text(encoding="utf-8")).get("jobs", {})
    except (OSError, json.JSONDecodeError):
        return {}


NOT_A_JOB = re.compile(r"talent (?:community|pool|network)|stay in touch|general application|open application", re.I)


def load(path: str | None = None) -> list[dict]:
    if path:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    else:
        req = urllib.request.Request(FEED_URL, headers={"User-Agent": "Mozilla/5.0 (YirehSocial)"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read().decode("utf-8"))
    return data["jobs"] if isinstance(data, dict) else data


def apply_from(job: dict) -> str | None:
    """Mirror of card-text.js applyFrom(): the site's own words for where you can apply from."""
    el = job.get("eligibility") or {}
    if el.get("type") == "worldwide":
        return "Worldwide"
    if el.get("type") == "unclear" or not el.get("label"):
        return None
    return re.sub(r" only$", "", el["label"])


def posted(job: dict) -> dt.datetime:
    return dt.datetime.fromisoformat(job["postedAt"].replace("Z", "+00:00"))


def is_audience_open(job: dict) -> bool:
    el = job.get("eligibility") or {}
    if el.get("type") == "worldwide":
        return True
    if el.get("type") == "region":
        return bool(set(el.get("regions") or []) & AUDIENCE_REGIONS)
    return False


# A post headed "open beyond one country", aimed at people outside the US, must not lead with roles that are in practice
# US/Canada only (QA 27 Nov: Clera "North America", Fastly) or name a country in the title ("Head of US").
NARROW_REGIONS = {"North America"}


_PLACE_EXTRA = re.compile(r"\b(qu[eé]bec|ontario|alberta|british columbia|new york|nyc|california|texas|florida|london|bay area|"
                         r"mumbai|bangalore|bengaluru|singapore|dubai|sydney|melbourne|berlin|paris|amsterdam|toronto|vancouver)\b", re.I)
# Licensed or regulated professions: a posting can be open "remotely" yet only to people licensed in one place.
_LICENSED = re.compile(r"\b(psychotherapist|therapist|psychologist|counsel+or|nurse|physician|doctor|pharmacist|dentist|"
                      r"attorney|lawyer|paralegal|solicitor|cpa|accountant|auditor|teacher|social worker|clinician|"
                      r"radiolog\w+|surgeon|veterinar\w+)\b", re.I)


def _title_names_country(title: str) -> bool:
    """True when the title names a country, province, state or city, or a licensed profession (QA 27 Nov and 3 Dec:
    'Head of US', 'Psychotherapist - Québec'): such roles are tied to one place whatever the card says."""
    import check_post
    if _PLACE_EXTRA.search(title or "") or _LICENSED.search(title or ""):
        return True
    try:
        import verify_source
        if verify_source.countries_in(title or ""):
            return True
    except Exception:
        pass
    return bool(check_post._country_hits(title, set())[0])


def featurable(job: dict, now: dt.datetime, max_age_days: int = 14) -> bool:
    if job.get("id") in excluded():
        return False
    if not is_audience_open(job):
        return False
    el = job.get("eligibility") or {}
    if el.get("type") == "region" and set(el.get("regions") or []) <= NARROW_REGIONS:
        return False
    if _title_names_country(job.get("title", "")):
        return False
    if NOT_A_JOB.search(job.get("title", "")):
        return False
    if job.get("company", "").strip().lower() in SKIP_COMPANIES:
        return False
    notes = " ".join((job.get("eligibility") or {}).get("notes") or []) + " " + " ".join(job.get("unresolvedQuestions") or [])
    if re.search(r"cannot hire in|office or in-person|in-person onboarding", notes, re.I):
        return False
    return (now - posted(job)).days <= max_age_days


def wide(jobs: list[dict], now: dt.datetime | None = None, limit: int = 10, max_age_days: int = 14,
         spread: bool = True, worldwide_only: bool = False) -> list[dict]:
    """Roles open to our audience, newest first; with spread, at most 2 per company and categories mixed."""
    now = now or dt.datetime.now(dt.timezone.utc)
    pool = sorted((j for j in jobs if featurable(j, now, max_age_days)
                   and (not worldwide_only or (j.get("eligibility") or {}).get("type") == "worldwide")),
                  key=posted, reverse=True)
    if not spread:
        return pool[:limit]
    out, per_co, seen_cat = [], {}, {}
    for rnd in range(3):  # first pass favours new categories, later passes fill
        for j in pool:
            if j in out or len(out) >= limit:
                continue
            co = j["company"].strip()
            if per_co.get(co, 0) >= 2:
                continue
            if rnd == 0 and seen_cat.get(j["category"], 0) >= 1:
                continue
            out.append(j)
            per_co[co] = per_co.get(co, 0) + 1
            seen_cat[j["category"]] = seen_cat.get(j["category"], 0) + 1
    return sorted(out, key=posted, reverse=True)


def _country_names(job: dict) -> list[str]:
    """Countries the CARD names: the eligibility's countries, kept only when the card's own "Apply from" text says
    them (9 Dec 2026: a role whose data lists India under APAC but whose card reads 'APAC, Germany, Japan' must not
    appear in an India post, because the viewer would not see India on it)."""
    el = job.get("eligibility") or {}
    if el.get("type") != "countries":
        return []
    label = (apply_from(job) or "").lower()
    return [c for c in (el.get("countries") or []) if c and re.search(r"(?<![a-z])" + re.escape(c.lower()) + r"(?![a-z])", label)]


def country_counts(jobs: list[dict], now: dt.datetime | None = None, max_age_days: int = 30) -> dict[str, int]:
    """Live roles per country the employer names (KT, 8 Dec 2026: posts may name countries). Counts every role whose
    card says it is open to applicants in that country, including multi-country roles."""
    now = now or dt.datetime.now(dt.timezone.utc)
    out: dict[str, int] = {}
    for j in jobs:
        if (now - posted(j)).days > max_age_days:
            continue
        for c in _country_names(j):
            out[c] = out.get(c, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def country_pool(jobs: list[dict], country: str, now: dt.datetime | None = None, limit: int = 10,
                 max_age_days: int = 14) -> list[dict]:
    """Roles whose card says they are open to applicants in `country`, newest first, same quality filters as
    featurable() except the country rules (a post about Canada may show a role that names Canada)."""
    import verify_source
    now = now or dt.datetime.now(dt.timezone.utc)
    want = country.strip().lower()
    out, seen_co = [], set()
    for j in sorted(jobs, key=posted, reverse=True):
        if want not in [c.lower() for c in _country_names(j)]:
            continue
        if j.get("id") in excluded() or NOT_A_JOB.search(j.get("title", "")):
            continue
        if _LICENSED.search(j.get("title", "")) or j.get("company", "").strip().lower() in SKIP_COMPANIES:
            continue
        other = {c.lower() for c in verify_source.countries_in(j.get("title", ""))} - {want}
        if other:      # the title names a different country: tied to somewhere else whatever the card says
            continue
        notes = " ".join((j.get("eligibility") or {}).get("notes") or []) + " " + " ".join(j.get("unresolvedQuestions") or [])
        if re.search(r"cannot hire in|office or in-person|in-person onboarding", notes, re.I):
            continue
        if (now - posted(j)).days <= max_age_days:
            co = j.get("company", "").strip().lower()
            if co in seen_co:     # one role per company: a card strip of near-identical postings reads as spam
                continue
            seen_co.add(co)
            out.append(j)
    return out[:limit]


def stats(jobs: list[dict], now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    el = [j.get("eligibility") or {} for j in jobs]
    us_only = sum(1 for e in el if e.get("label") == "United States only")
    return {
        "measured_at": now.strftime("%Y-%m-%d %H:%M UTC"),
        "measured_on": now.strftime("%Y-%m-%d"),
        "jobs": len(jobs),
        "companies": len({j["company"].strip() for j in jobs}),
        "posted_last_7_days": sum(1 for j in jobs if (now - posted(j)).days < 7),
        "worldwide": sum(1 for e in el if e.get("type") == "worldwide"),
        "region_wide": sum(1 for e in el if e.get("type") == "region"),
        "open_to_audience_regions": sum(1 for j in jobs if is_audience_open(j)),
        "location_not_specified": sum(1 for e in el if e.get("type") == "unclear"),
        "named_countries": sum(1 for e in el if e.get("type") == "countries"),
        "single_country": sum(1 for e in el if e.get("type") == "countries" and len(e.get("countries") or []) == 1),
        "us_only": us_only,
        "top_countries": dict(list(country_counts(jobs, now).items())[:12]),
        "us_only_pct": round(100 * us_only / len(jobs), 1) if jobs else 0,
        "single_country_pct": round(100 * sum(1 for e in el if e.get("type") == "countries" and len(e.get("countries") or []) == 1) / len(jobs)) if jobs else 0,
        "pay_stated": sum(1 for j in jobs if j.get("salaryText")),
        "entry_or_junior": sum(1 for j in jobs if j.get("level") in ("entry", "junior", "internship")),
    }


def utm(platform: str, campaign: str, extra: str = "") -> str:
    return f"{SITE}{extra}?utm_source={platform}&utm_campaign={campaign}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["stats", "wide"])
    ap.add_argument("--feed", help="local copy of jobs.json (default: fetch the live feed)")
    ap.add_argument("--limit", type=int, default=10)
    a = ap.parse_args(argv)
    jobs = load(a.feed)
    if a.cmd == "stats":
        print(json.dumps(stats(jobs), indent=2))
    else:
        for j in wide(jobs, limit=a.limit):
            print(f"{j['id']}  {posted(j):%d %b}  {apply_from(j):<28} {j['title'].strip()[:55]:<55} {j['company'].strip()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
