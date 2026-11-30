#!/usr/bin/env python3
"""Discover, interpret, verify and publish remote job listings.

Stages: discover (permitted public feeds and employer ATS endpoints) ->
extract (full description, location, posting date) -> classify (work
arrangement, geographic eligibility, level, category; see classify.py) ->
quality gates (age, duplicates, suspicious wording, working link) ->
publish eligible listings with transparent uncertainty labels.

Listings that are hybrid, on-site, contradictory or low quality are not
published; the reason is written to data/removed.log and contradictions go
to data/review_queue.json for a human look.
"""

import hashlib
import html
import json
import os
import re
import sys
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import classify as C
import link_check as L  # noqa: E402
import qa_checks as Q  # noqa: E402
from pay_text import pay_from_text  # noqa: E402
REPO_ROOT = SCRIPT_DIR.parent
OUTPUT_FILE = REPO_ROOT / "jobs.json"
REMOVED_LOG = REPO_ROOT / "data" / "removed.log"
REVIEW_FILE = REPO_ROOT / "data" / "review_queue.json"
METRICS_FILE = REPO_ROOT / "data" / "metrics.json"
QA_REPORT_FILE = REPO_ROOT / "data" / "qa_report.md"
QA_HISTORY_FILE = REPO_ROOT / "data" / "qa_history.json"
QA_HISTORY_KEEP = 28
LINK_STATE_FILE = REPO_ROOT / "data" / "link_state.json"
BOARDS_FILE = REPO_ROOT / "data" / "boards.json"

MAX_AGE_DAYS = 30
MAX_PER_COMPANY = 15            # US-only roles, and roles that do not say, per employer
MAX_PER_COMPANY_OUTSIDE_US = 40  # roles open outside the US per employer (KT, 26 Nov 2026: positioning "people outside the US")
MAX_LISTINGS = 2000   # 25 Nov 2026: was 1200, which silently cut 594 checked jobs (oldest first, early-career included).
                      # The site serves jobs.json compressed: about 0.5 MB at 2000 listings. Matches discover_boards.MAX_LIVE_LISTINGS.
LOG_SAMPLE = 40
REVIEW_LIMIT = 150

S = requests.Session()
S.headers.update({"User-Agent": "JobBoard/1.0 (remote job board; contact via site)"})
CA_BUNDLE = os.environ.get("CA_BUNDLE_PATH", "/root/.ccr/ca-bundle.crt")
if os.path.exists(CA_BUNDLE):
    S.verify = CA_BUNDLE

NOW = datetime.now(timezone.utc)
OLDEST = NOW - timedelta(days=MAX_AGE_DAYS)

SEARCH_URL_RE = re.compile(r"/jobs/search\b|/search\?|/careers\?.*q=", re.I)
NON_ENGLISH_RE = re.compile(
    r"\(m/[fwd]/[dw]\)|\b(und|für|oder|bei|mit|über)\b|"
    r"\b(y|del|los|las|para|como|desde|hacia|entre|sobre|según|diagnóstico|mecánico|presupuesto|automotriz)\b", re.I)


def is_non_english(title):
    if NON_ENGLISH_RE.search(title):
        return True
    try:
        title.encode("ascii")
    except UnicodeEncodeError:
        return sum(1 for ch in title if ord(ch) > 127) > 2
    return False


def norm_key(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", s)


def parse_dt(value):
    if not value:
        return None
    try:
        v = str(value).strip()
        if v.endswith(" UTC"):  # Recruitee: "2026-11-24 10:10:44 UTC"
            v = v[:-4] + "+00:00"
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def load_boards():
    return json.loads(BOARDS_FILE.read_text(encoding="utf-8"))


def get_json(url, **kw):
    try:
        r = S.get(url, timeout=kw.pop("timeout", 25), **kw)
        if r.status_code == 200:
            return r.json()
    except (requests.RequestException, ValueError):
        pass
    return None


# ── Sources ───────────────────────────────────────────────────────────
# Every source returns raw listings: title, company, url, location, description
# (full text), hint (structured work-arrangement field if the source has one),
# posted (original posting date), source, employment, salary, remote_feed.

def gh_canonical_url(slug, job):
    url = job.get("absolute_url", "") or ""
    if "greenhouse.io" in url and not SEARCH_URL_RE.search(url):
        return url
    return f"https://job-boards.greenhouse.io/{slug}/jobs/{job.get('id')}"


def fetch_greenhouse_board(board):
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{board['slug']}/jobs", params={"content": "true"}, timeout=40)
    out = []
    for j in (data or {}).get("jobs", []):
        posted = parse_dt(j.get("first_published"))
        out.append({
            "title": j.get("title", ""), "company": board["company"],
            "url": gh_canonical_url(board["slug"], j),
            "location": (j.get("location") or {}).get("name", ""),
            "description": j.get("content", ""), "hint": None, "posted": posted,
            "source": "Greenhouse", "employment": None, "salary": None, "remote_feed": False,
            "structured_locations": [x for x in [(j.get("location") or {}).get("name", "")] if x],
            "gh": (board["slug"], j.get("id")),
        })
    return out


def gh_salary(ranges):
    """Greenhouse publishes pay as structured ranges only on the single-job endpoint (pay_transparency=true)."""
    ok = [r for r in ranges or [] if r.get("min_cents") or r.get("max_cents")]
    if not ok:
        return None
    cur = ok[0].get("currency_type") or ""
    lo = min((r.get("min_cents") or r.get("max_cents")) for r in ok) / 100
    hi = max((r.get("max_cents") or r.get("min_cents")) for r in ok) / 100
    per = "/hr" if hi < 1000 else ""
    text = _salary_text(cur, None, lo, hi if hi != lo else None)
    if len(ok) > 1 and lo != hi:
        text += " (varies by location)"
    return (text + per) if per and "/hr" not in text else text


def enrich_greenhouse_pay(items):
    """Fetch stated pay for Greenhouse listings that passed the gates. Pay is only ever copied from the posting."""
    todo = [j for j in items if j.get("source") == "Greenhouse" and not j.get("salary") and j.get("gh")]
    def one(j):
        slug, jid = j["gh"]
        try:
            d = get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{jid}", params={"pay_transparency": "true"}, timeout=30)
            return j, gh_salary((d or {}).get("pay_input_ranges"))
        except Exception:  # noqa: BLE001 - pay is optional; a failed lookup just means "not stated"
            return j, None
    found = 0
    with ThreadPoolExecutor(max_workers=8) as ex:
        for j, sal in ex.map(one, todo):
            if sal:
                j["salary"] = sal; found += 1
    print(f"  Greenhouse pay found for {found} of {len(todo)} listings")
    from_text = 0
    for j in items:
        if not j.get("salary"):
            sal = pay_from_text(j.get("description", ""))
            if sal:
                j["salary"] = sal; from_text += 1
    print(f"  Pay copied from posting text for {from_text} more listings")


def _salary_text(currency, interval, lo, hi):
    if not (lo or hi):
        return None
    cur = currency or ""
    per = {"year": "/yr", "month": "/mo", "hour": "/hr", "week": "/wk", "day": "/day"}.get((interval or "").lower().replace("per-", "").replace("per ", ""), "")
    if lo and hi:
        return f"{cur} {int(lo):,}–{int(hi):,}{per}".strip()
    return f"{cur} {int(lo or hi):,}{per}".strip()


def fetch_lever_board(board):
    data = get_json(f"https://api.lever.co/v0/postings/{board['slug']}", params={"mode": "json"}, timeout=40)
    out = []
    if not isinstance(data, list):
        return out
    for j in data:
        cats = j.get("categories") or {}
        extra = []
        for blk in j.get("lists") or []:
            extra.append((blk.get("text") or "") + " " + C.clean_text(blk.get("content") or ""))
        desc = "\n".join([j.get("descriptionPlain") or "", *extra, j.get("additionalPlain") or ""])
        ms = j.get("createdAt")
        posted = datetime.fromtimestamp(ms / 1000, tz=timezone.utc) if ms else None
        loc = cats.get("location") or ""
        all_locs = cats.get("allLocations") or []
        if len(all_locs) > 1:
            loc = "; ".join(all_locs)
        sr = j.get("salaryRange") or {}
        out.append({
            "title": j.get("text", ""), "company": board["company"], "url": j.get("hostedUrl", ""),
            "location": loc, "description": desc, "hint": j.get("workplaceType"), "posted": posted,
            "source": "Lever", "employment": cats.get("commitment"), "structured_locations": all_locs or ([cats["location"]] if cats.get("location") else []),
            "salary": _salary_text(sr.get("currency"), sr.get("interval"), sr.get("min"), sr.get("max")),
            "remote_feed": False,
        })
    return out


def fetch_ashby_board(board):
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{board['slug']}", params={"includeCompensation": "true"}, timeout=40)
    out = []
    for j in (data or {}).get("jobs", []):
        if j.get("isListed") is False:
            continue
        loc = j.get("location") or ""
        sec = [s.get("location") if isinstance(s, dict) else str(s) for s in (j.get("secondaryLocations") or [])]
        structured = [x for x in [loc] + sec if x]
        if sec:
            loc = "; ".join([loc] + [s for s in sec if s])
        hint = j.get("workplaceType") or ("remote" if j.get("isRemote") else None)
        comp = (j.get("compensation") or {})
        out.append({
            "title": j.get("title", ""), "company": board["company"], "url": j.get("jobUrl", ""),
            "location": loc, "description": j.get("descriptionPlain") or j.get("descriptionHtml") or "",
            "hint": hint, "posted": parse_dt(j.get("publishedAt")),
            "source": "Ashby", "employment": j.get("employmentType"), "structured_locations": structured,
            "salary": comp.get("scrapeableCompensationSalarySummary") or comp.get("compensationTierSummary"),
            "remote_feed": False,
        })
    return out


# ── Hiring systems beyond the first three (built 25 Nov 2026, switched OFF) ──────────
# Terms and data checks: research/sources-2026-11/terms_findings.md. Public copy names no hiring system (KT,
# 25 Nov 2026), so adding one needs no copy change; it does need the terms check first (CLAUDE.md).
ENABLED_EXTRA_SYSTEMS = {"recruitee", "personio"}   # switched on 25 Nov 2026 with KT's name-free /verify wording


def _recruitee_hint(j):
    if j.get("remote"):
        return "remote"
    if j.get("hybrid"):
        return "hybrid"
    if j.get("on_site"):
        return "onsite"
    return None


def recruitee_location(j):
    """The offer's own location list, as one location string for the classifier.

    Recruitee's `location` text is "Remote job" on every remote offer of all six boards (27 Nov 2026); the places are
    only in `locations[]`. Reading the text alone showed Trafilea's Argentina/Brazil/Chile roles as Worldwide.
    Each entry's `country` is a required address field, so a region the employer typed as the name ("LATAM",
    "South America - LATAM") or a worldwide word ("Worldwide", "Anywhere") is kept as written and its address country
    is ignored; any other name ("Remote",
    "Brasil", "Anywhere in Thailand", "London") gives way to the structured country.
    """
    stated = j.get("location") or ", ".join(x for x in (j.get("city"), j.get("country")) if x)
    if not j.get("remote"):
        return stated   # on-site and hybrid offers already name their place; they are excluded anyway
    parts = []
    for l in j.get("locations") or []:
        name, country = (l.get("name") or "").strip(), (l.get("country") or "").strip()
        named = C.geo().find_places(name) if name else []
        if any(p["kind"] == "region" for p in named) or (C.WORLDWIDE_LOC.search(name) and not named):
            part = name   # "LATAM", "Worldwide": the employer's own wording, not the company's address
        else:
            part = country or name
        if part and part not in parts:
            parts.append(part)
    return ("Remote - " + "; ".join(parts)) if parts else stated


def recruitee_structured(j):
    return [f"{(l.get('name') or '').strip()} ({(l.get('country') or '').strip()})".replace(" ()", "")
            for l in j.get("locations") or []]


def recruitee_salary(j):
    """The offer's own pay field, shown only when it names an amount, a currency and a period.

    Kodland's Türkiye support role states "24.500 TL sabit ücret ... Toplam: 34.500 TL'ye kadar" a month and its field
    says 24500-34500 TRY per month, but every Recruitee card said "Not stated" (Monday audit 30 Nov 2026). A field
    without a period (TransPerfect: "45 USD") is not shown: the reader cannot tell per hour from per task.
    """
    sal = j.get("salary") or {}
    lo, hi = sal.get("min"), sal.get("max")
    try:
        lo = float(lo) if lo not in (None, "") else None
        hi = float(hi) if hi not in (None, "") else None
    except (TypeError, ValueError):
        return None
    if not (sal.get("currency") and sal.get("period") and (lo or hi)):
        return None
    return _salary_text(sal["currency"], sal["period"], lo, hi)


def fetch_recruitee_board(board):
    """{slug}.recruitee.com/api/offers/ — Recruitee's public Careers Site API (no key)."""
    data = get_json(f"https://{board['slug']}.recruitee.com/api/offers/", timeout=40)
    out = []
    for j in (data or {}).get("offers", []):
        loc = recruitee_location(j)
        out.append({
            "structured_locations": recruitee_structured(j),
            "title": j.get("title", ""), "company": board["company"], "url": j.get("careers_url", ""),
            "location": loc, "description": "\n".join(x for x in (j.get("description"), j.get("requirements")) if x),
            "hint": _recruitee_hint(j), "posted": parse_dt(j.get("published_at")),
            "source": "Recruitee", "employment": j.get("employment_type_code"),
            "salary": recruitee_salary(j), "remote_feed": False,
        })
    return out


def _xml_text(block, tag):
    m = re.search(rf"<{tag}>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</{tag}>", block, re.S)
    return html.unescape(m.group(1)).strip() if m else ""


def fetch_personio_board(board):
    """{slug}.jobs.personio.de/xml — Personio's documented public XML feed (no key), in English where offered."""
    try:
        r = S.get(f"https://{board['slug']}.jobs.personio.de/xml", params={"language": "en"}, timeout=40)
    except requests.RequestException:
        return []
    if r.status_code != 200:
        return []
    out = []
    for pos in re.findall(r"<position>(.*?)</position>", r.text, re.S):
        own = re.sub(r"<jobDescriptions>.*?</jobDescriptions>|<additionalOffices>.*?</additionalOffices>", "", pos, flags=re.S)
        pid = _xml_text(own, "id")
        offices = [_xml_text(o, "office") for o in re.findall(r"<office>.*?</office>", pos, re.S)]
        desc = "\n".join(_xml_text(d, "name") + "\n" + _xml_text(d, "value")
                         for d in re.findall(r"<jobDescription>(.*?)</jobDescription>", pos, re.S))
        out.append({
            "title": _xml_text(own, "name"), "company": board["company"],
            "url": f"https://{board['slug']}.jobs.personio.de/job/{pid}" if pid else "",
            "location": "; ".join(dict.fromkeys(o for o in offices if o)), "description": desc,
            "structured_locations": list(dict.fromkeys(o for o in offices if o)),
            "hint": None, "posted": parse_dt(_xml_text(own, "createdAt")),
            "source": "Personio", "employment": _xml_text(own, "employmentType") or None,
            "salary": None, "remote_feed": False,
        })
    return out


EXTRA_READERS = {"recruitee": fetch_recruitee_board, "personio": fetch_personio_board}


JOBICY_INDUSTRIES = ["", "supporting", "admin-support", "accounting-finance", "marketing", "copywriting",
                     "business", "hr", "data-science", "design-multimedia", "management"]

# Search terms that surface roles people can start without years of experience.
# Edit this list to change what the six-hourly refresh looks for.
JOBICY_ENTRY_TERMS = ["junior", "entry-level", "internship", "graduate", "virtual assistant", "data entry",
                      "customer service", "customer support", "chat support", "executive assistant",
                      "bookkeeper", "tutor", "transcription", "social media", "content moderator"]


def _jobicy_record(j):
    geo = j.get("jobGeo") or ""
    smin, smax = j.get("salaryMin"), j.get("salaryMax")
    desc = j.get("jobDescription", "")
    level = (j.get("jobLevel") or "").lower()
    if "entry" in level or "junior" in level:
        desc += "\n<p>Experience level (from the job feed): entry-level.</p>"
    return {
        "title": j.get("jobTitle", ""), "company": j.get("companyName", ""), "url": j.get("url", ""),
        "location": geo or "Anywhere", "description": desc, "hint": None,
        "posted": parse_dt((j.get("pubDate") or "").replace(" ", "T")),
        "source": "Jobicy", "employment": ", ".join(j.get("jobType") or []) or None,
        "salary": _salary_text(j.get("salaryCurrency"), j.get("salaryPeriod"), smin, smax),
        "remote_feed": True,
    }


def fetch_jobicy():
    out = []
    queries = [{"industry": ind} if ind else {} for ind in JOBICY_INDUSTRIES]
    queries += [{"tag": t} for t in JOBICY_ENTRY_TERMS]
    for q in queries:
        data = get_json("https://jobicy.com/api/v2/remote-jobs", params={"count": 50, **q}, timeout=30)
        out.extend(_jobicy_record(j) for j in (data or {}).get("jobs", []))
        time.sleep(0.6)
    return out


# Jobicy is OFF (23 Oct 2026). Its pubDate is not the employer's original posting date: all 41 listings in one
# run carried today's date in four batches (20 in a single minute), and the one listing we could check against
# the employer's own Greenhouse board said 23 Oct while the employer said 8 Oct (LaunchDarkly, "Director, People
# Operations"). Our listing standard needs the original posting date. Turn back on only if a source of
# truth for the date is found. Evidence: tests/fixtures/jobicy_dates.json. Backstop: qa_checks "source-date-not-original".
# KT, 25 Nov 2026 ("Remote: not confirmed ... that's not what people want"): only jobs whose posting confirms they are
# remote are published. Postings that mention remote only in general terms are held back (logged in data/removed.log).
PUBLISH_REMOTE_UNCLEAR = False

USE_JOBICY = False


def fetch_all(boards):
    raw, counts = [], Counter()
    jobs = [("greenhouse", b, fetch_greenhouse_board) for b in boards.get("greenhouse", [])]
    jobs += [("lever", b, fetch_lever_board) for b in boards.get("lever", [])]
    jobs += [("ashby", b, fetch_ashby_board) for b in boards.get("ashby", [])]
    jobs += [(k, b, EXTRA_READERS[k]) for k in sorted(ENABLED_EXTRA_SYSTEMS) for b in boards.get(k, [])]
    with ThreadPoolExecutor(max_workers=12) as ex:
        futs = {ex.submit(fn, b): (kind, b) for kind, b, fn in jobs}
        for f in as_completed(futs):
            kind, b = futs[f]
            try:
                res = f.result()
            except Exception as e:  # one broken board must not stop the run
                print(f"  {kind}/{b['slug']} failed: {e}")
                continue
            counts[kind] += len(res)
            raw.extend(res)
    print(f"  ATS boards: {dict(counts)}")
    if USE_JOBICY:
        jobicy = fetch_jobicy()
        print(f"  Jobicy: {len(jobicy)}")
        raw.extend(jobicy)
    else:
        print("  Jobicy: skipped (its dates are not the employer's original posting dates)")
    return raw


# ── Link check ────────────────────────────────────────────────────────

# ── Processing ────────────────────────────────────────────────────────

ARRANGEMENT_LABEL = {
    C.FULLY_REMOTE: "Fully remote",
    C.REMOTE_RESTRICTED: "Remote with location restrictions",
    C.REMOTE_UNCLEAR: "Remote: arrangement not confirmed",
}


def process(raw, removed, review, quiet=False):
    """Apply gates and classification. Returns publishable records. quiet=True prints nothing (safe in threads)."""
    keep, seen_urls = [], set()
    drops = Counter()
    for j in raw:
        url = (j.get("url") or "").strip()
        title = (j.get("title") or "").strip()
        tag = f"{title} | {j.get('company')} | {url}"
        if not url or not title:
            drops["missing-url-or-title"] += 1
            continue
        if SEARCH_URL_RE.search(url):
            drops["search-url"] += 1; removed.append(f"search-url | {tag}"); continue
        posted = j.get("posted")
        if not posted:
            drops["no-posted-date"] += 1; removed.append(f"no-posted-date | {tag}"); continue
        if posted < OLDEST:
            drops["older-than-30-days"] += 1; continue
        if posted > NOW + timedelta(days=1):
            drops["future-date"] += 1; removed.append(f"future-date | {tag}"); continue
        if is_non_english(title):
            drops["non-english"] += 1; removed.append(f"non-english | {tag}"); continue
        key = url.rstrip("/")
        if key in seen_urls:
            drops["duplicate-url"] += 1; continue
        seen_urls.add(key)

        res = C.classify_listing(title, j.get("location", ""), j.get("description", ""),
                                 hint=j.get("hint"), declared_type=j.get("employment"),
                                 remote_feed=j.get("remote_feed", False))
        decision, why = C.feed_decision(res)
        if decision == "exclude":
            drops[f"excluded: {why}"] += 1
            if why.startswith(("hybrid", "on-site")):
                if drops[f"excluded: {why}"] <= LOG_SAMPLE:
                    removed.append(f"{why} (sample) | {tag}")
            else:
                removed.append(f"{why} | {tag}")
            continue
        if decision == "review":
            drops["sent-to-review"] += 1
            removed.append(f"review: {why} | {tag}")
            review.append({
                "title": title, "company": j["company"], "url": url, "location": j.get("location"),
                "reason": why, "scores": res["scores"], "evidence": res["evidence"][:4],
                "unresolved": res["unresolvedQuestions"], "source": j["source"],
            })
            continue
        if res["workArrangement"] == C.REMOTE_UNCLEAR and not PUBLISH_REMOTE_UNCLEAR:
            drops["held: remote not confirmed by the posting"] += 1
            removed.append(f"remote not confirmed | {tag}")
            continue
        j["result"] = res
        keep.append(j)
    if not quiet:
        print("  Gate summary:")
        for k, v in drops.most_common():
            print(f"    {k}: {v}")
    return keep


def dedupe(items, removed):
    """Cross-source duplicates by company + title (+ location). Prefer ATS, keep earliest date."""
    priority = {"Greenhouse": 0, "Lever": 0, "Ashby": 0, "Jobicy": 1}
    items.sort(key=lambda x: (priority.get(x["source"], 2), x["posted"]))
    seen, out = {}, []
    for j in items:
        k = (norm_key(j["company"]), norm_key(j["title"]), norm_key(j.get("location", "")))
        if k in seen:
            first = seen[k]
            if j["posted"] < first["posted"]:
                first["posted"] = j["posted"]
            removed.append(f"duplicate | {j['title']} | {j['company']} | {j['url']}")
            continue
        seen[k] = j
        out.append(j)
    print(f"  After cross-source dedupe: {len(out)}")
    return out


capped_out = [0]


EARLY_CAREER = ("entry", "junior", "internship")


def us_only(j):
    """Open only to people in the United States, by the employer's own wording."""
    el = (j.get("result") or {}).get("eligibility") or {}
    return el.get("type") == "countries" and el.get("countries") == ["United States"]


def open_outside_us(j):
    """The employer's wording opens the role to someone outside the US (worldwide, a region, or another country).
    A role that does not say where applicants may live is neither this nor US-only."""
    el = (j.get("result") or {}).get("eligibility") or {}
    if el.get("type") == "worldwide":
        return True
    return el.get("type") in ("countries", "region") and any(c != "United States" for c in el.get("countries") or [])


def _cap_order(j):
    """Within one employer's limit, early-career roles are kept first, then the newest (25 Nov 2026: the old
    newest-only rule dropped publishable junior roles at employers with many senior openings)."""
    level = ((j.get("result") or {}).get("experience") or {}).get("level")
    return (0 if level in EARLY_CAREER else 1, -j["posted"].timestamp())


def cap_total(items, limit=None):
    """At most `limit` listings, newest first. When cutting, roles open outside the US are kept first (KT, 26 Nov
    2026: the board is for people outside the US), then roles that do not say, then US-only roles; within each,
    early-career roles first, then the newest."""
    limit = MAX_LISTINGS if limit is None else limit
    items = sorted(items, key=lambda x: x["posted"], reverse=True)
    if len(items) <= limit:
        return items
    def keep_rank(j):
        early = ((j.get("result") or {}).get("experience") or {}).get("level") in EARLY_CAREER
        return (0 if open_outside_us(j) else 2 if us_only(j) else 1, 0 if early else 1)
    kept = sorted(items, key=keep_rank)[:limit]   # sorted() is stable: newest first within each group
    return sorted(kept, key=lambda x: x["posted"], reverse=True)


def cap_per_company(items, removed):
    items.sort(key=_cap_order)
    counts, out = Counter(), []
    for j in items:
        c = (norm_key(j["company"]), open_outside_us(j))
        if counts[c] < (MAX_PER_COMPANY_OUTSIDE_US if c[1] else MAX_PER_COMPANY):
            counts[c] += 1
            out.append(j)
        else:
            capped_out[0] += 1
    return out


def load_previous():
    try:
        prev = json.loads(OUTPUT_FILE.read_text(encoding="utf-8"))
        return {p["sourceUrl"]: p.get("firstSeenAt") for p in prev if p.get("sourceUrl")}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def load_published():
    """{apply url: lastVerifiedAt} of what is on the board now, so a link we cannot check this run keeps its real last-checked time."""
    try:
        prev = json.loads(OUTPUT_FILE.read_text(encoding="utf-8"))
        return {p["sourceUrl"]: p.get("lastVerifiedAt") for p in prev if p.get("sourceUrl")}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def to_record(j, first_seen):
    r = j["result"]
    el = r["eligibility"]
    desc = C.clean_text(j.get("description", ""))
    return {
        "id": "j" + hashlib.sha1(j["url"].encode()).hexdigest()[:10],
        "title": html.unescape(j["title"]),
        "company": html.unescape(j["company"]),
        "category": r["primaryCategory"],
        "categories": r["categories"],
        "jobType": ", ".join(r["employmentTypes"]),
        "level": r["experience"]["level"],
        "yearsExperienceMin": r["experience"]["yearsMin"],
        "equivalentExperienceAccepted": r["experience"]["equivalentExperienceAccepted"],
        "qualificationsMentioned": r["experience"]["qualificationsMentioned"],
        "regionAsStated": j.get("location") or "Remote",
        "workArrangement": r["workArrangement"],
        "workArrangementLabel": ARRANGEMENT_LABEL.get(r["workArrangement"], r["workArrangement"]),
        "officeAttendance": r["officeAttendance"],
        "classificationConfidence": r["confidence"],
        "unresolvedQuestions": r["unresolvedQuestions"],
        "evidence": [{"signal": e["signal"], "text": e["text"], "effect": e["effect"]} for e in r["evidence"][:3]],
        "eligibility": {
            "type": el["type"], "label": el["label"], "countries": [] if el["type"] == "region" else el["countries"], "regions": el["regions"],
            "authorizationRequired": el["authorizationRequired"], "contractorNote": el["contractorNote"],
            "confidence": el["confidence"], "notes": el["notes"][:3],
        },
        "salaryText": j.get("salary"),
        "postedAt": j["posted"].isoformat(),
        "applyBefore": None,
        "sourceName": j["source"],
        "sourceUrl": j["url"],
        "firstSeenAt": first_seen or NOW.isoformat(),
        "lastVerifiedAt": j.get("verifiedAt") or NOW.isoformat(),
        "flags": r["quality"]["flags"] + r["flags"],
        "description": desc[:300],
    }


def pct(n, d):
    return round(100 * n / d, 1) if d else 0.0


def build_metrics(records, raw_count, removed_count, dead_links, reviewed):
    n = len(records)
    confirmed = sum(1 for r in records if r["workArrangement"] in (C.FULLY_REMOTE, C.REMOTE_RESTRICTED) and r["classificationConfidence"] != "low")
    stated = sum(1 for r in records if r["eligibility"]["type"] != "unclear")
    return {
        "generatedAt": NOW.isoformat(),
        "activeListings": n,
        "rawCandidates": raw_count,
        "sentToReview": reviewed,
        "brokenLinksDropped": dead_links,
        "percentConfirmedRemote": pct(confirmed, n),
        "percentWithStatedEligibility": pct(stated, n),
        "byArrangement": dict(Counter(r["workArrangement"] for r in records)),
        "byEligibilityType": dict(Counter(r["eligibility"]["type"] for r in records)),
        "byLevel": dict(Counter(r["level"] for r in records)),
        "byCategory": dict(Counter(r["category"] for r in records)),
        "bySource": dict(Counter(r["sourceName"] for r in records)),
        "uniqueCompanies": len({r["company"] for r in records}),
        "note": "Search-to-apply click-through and user engagement come from GoatCounter, not this file.",
    }


def main():
    removed, review = [], []
    boards = load_boards()
    print("=== Discover ===")
    raw = fetch_all(boards)
    print(f"  Raw candidates: {len(raw)}")

    print("=== Classify and gate ===")
    keep = process(raw, removed, review)
    print(f"  Eligible after classification: {len(keep)}")
    keep = dedupe(keep, removed)
    keep = cap_per_company(keep, removed)
    print(f"  After per-company cap: {len(keep)}")

    print("=== Pay from Greenhouse ===")
    enrich_greenhouse_pay(keep)

    print("=== Verify links ===")
    link_state = L.load_state(LINK_STATE_FILE)
    before = len(keep)
    keep, link_stats, link_state = L.check_links(keep, S, link_state, load_published(), removed)
    dead = before - len(keep)
    print(f"  Links: all {link_stats['inFeed']} listings are in their employers' live feeds; pages opened as a sample: "
          f"{link_stats['checked']} ({link_stats['alive']} open, {link_stats['dead']} gone, {link_stats['unknown']} could not be opened); "
          f"{link_stats['droppedDead']} listings off the board because their page is gone")
    print(f"  Published {len(keep)}")
    if link_stats["mismatch"]:
        print(f"::warning::{link_stats['dead']} of {link_stats['checked'] - link_stats['unknown']} sampled pages are gone although the feed lists them "
              f"(run {link_stats['mismatchStreak']} of {L.MAX_MISMATCH_RUNS} before the workflow fails).")

    keep = cap_total(keep)
    prev = load_previous()
    records, held, warnings, held_review = [], [], {}, []
    for j in keep:
        rec = to_record(j, prev.get(j["url"]))
        found = Q.check_listing(rec, j, NOW)
        blocks = [i for i in found if i["severity"] == Q.BLOCK]
        for i in found:
            if i["severity"] == Q.WARN:
                warnings.setdefault(i["rule"], []).append({"title": rec["title"], "company": rec["company"], "detail": i["detail"]})
        if blocks:
            b = blocks[0]
            held.append({"rule": b["rule"], "title": rec["title"], "company": rec["company"], "detail": b["detail"]})
            removed.append(f"qa-block:{b['rule']} | {rec['title']} | {rec['company']} | {rec['sourceUrl']} | {b['detail'][:140]}")
            held_review.append({"title": rec["title"], "company": rec["company"], "url": rec["sourceUrl"], "location": rec["regionAsStated"],
                                "reason": "quality check: " + b["rule"], "detail": b["detail"], "source": rec["sourceName"]})
            continue
        records.append(rec)
    review[0:0] = held_review
    summary = Q.summarise(records)
    history = json.loads(QA_HISTORY_FILE.read_text(encoding="utf-8")) if QA_HISTORY_FILE.exists() else []
    d_abort, d_warn = Q.drift(summary, history[-1]["summary"] if history else None)
    qa_text = Q.report(NOW, len(records), held, warnings, summary, d_warn, d_abort, Q.duplicates(records))
    QA_REPORT_FILE.write_text(qa_text, encoding="utf-8")
    print(qa_text.split("## Shape")[0])
    if d_abort and not os.environ.get("QA_FORCE"):
        holds = link_state.get("driftAborts", 0)
        if holds >= L.MAX_DRIFT_ABORTS:
            print(f"Accepting the lower count after {holds} runs on hold: it looks real, not a glitch.")
            link_state["driftAborts"] = 0
        else:
            link_state["driftAborts"] = holds + 1
            L.save_state(LINK_STATE_FILE, {**L.load_state(LINK_STATE_FILE), "driftAborts": holds + 1})   # keep the hold count, not this run's link state
            print(f"QUALITY CHECK STOPPED THE RUN (hold {holds + 1} of {L.MAX_DRIFT_ABORTS}): previous data kept. Set QA_FORCE=1 to override.")
            sys.exit(2)
    else:
        link_state["driftAborts"] = 0
    history.append({"at": NOW.isoformat(), "summary": summary, "held": len(held), "warnings": sum(len(v) for v in warnings.values())})
    QA_HISTORY_FILE.write_text(json.dumps(history[-QA_HISTORY_KEEP:], indent=1), encoding="utf-8")

    OUTPUT_FILE.write_text("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n]\n", encoding="utf-8")
    REVIEW_FILE.write_text(json.dumps(review[:REVIEW_LIMIT], indent=1, ensure_ascii=False), encoding="utf-8")
    L.save_state(LINK_STATE_FILE, link_state)
    metrics = build_metrics(records, len(raw), len(removed), dead, len(review))
    metrics["linkCheck"] = link_stats
    METRICS_FILE.write_text(json.dumps(metrics, indent=1), encoding="utf-8")
    REMOVED_LOG.parent.mkdir(parents=True, exist_ok=True)
    header = [f"# Removed listings, {NOW.isoformat()}",
              f"# Routine exclusions are counted, not listed: hybrid/on-site/no remote evidence and company-cap ({capped_out[0]} over the per-company cap).",
              f"# Up to {LOG_SAMPLE} sample lines are kept for each hybrid/on-site reason so the reasoning can be checked."]
    REMOVED_LOG.write_text("\n".join(header + removed) + "\n", encoding="utf-8")

    print(f"\nPublished {len(records)} listings, {len(review)} sent to review, {len(removed)} removal entries.")
    for k in ("byArrangement", "byEligibilityType", "byLevel", "byCategory"):
        print(f"  {k}: {metrics[k]}")


if __name__ == "__main__":
    main()
