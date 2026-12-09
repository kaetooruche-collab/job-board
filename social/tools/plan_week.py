#!/usr/bin/env python3
"""Draft a week's posts (Thu to Wed since 3 Dec 2026) as social/calendar/<thursday>.posts.json, from the live feed, the hook bank and
the tip library. The Monday session finishes anything marked needs_writing, then the checker and the calendar page run.

    python3 social/tools/plan_week.py 2026-12-24            # the Thursday that starts the week
    python3 social/tools/plan_week.py 2026-12-15 --feed jobs.json --force

Slots follow the format plan (social/research/2026-11-27-formats-and-colour.md). Until state.json says
formats_plan_approved, every post goes to all three platforms as one file, as in weeks 1 and 2.
Nothing here schedules or publishes.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_post  # noqa: E402
import feed  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CAL = ROOT / "social" / "calendar"
DATA = ROOT / "social" / "data"
PLATFORMS = ["instagram", "tiktok", "facebook"]
TAGS = {"roles": "#remotejobs #remotework #jobsearch #hiring", "video": "#remotejobs #remotework #jobsearch #workfromhome"}
GOALS = {
    "weekly-video": ("awareness", "2-second hold rate and profile visits (TikTok Studio, Instagram Insights)"),
    "roles-carousel": ("consideration", "board visits from the bio link (GoatCounter by utm_source) and saves"),
    "role-single": ("consideration", "board visits from the bio link (GoatCounter by utm_source)"),
    "country-carousel": ("consideration", "average watch time over 3 s, saves, shares and board clicks against fixed thresholds (no winner test)"),
    "tips": ("awareness", "saves and shares (Buffer, platform insights)"),
    "safety": ("awareness", "saves and shares (Buffer, platform insights)"),
}
# Day offset from Thursday (week start since 3 Dec 2026), series and options. Sunday is left empty
# (research/2026-11-26-posting-times.md). Changed 9 Dec 2026 after the growth re-evaluation
# (social/research/2026-12-09-growth-reevaluation.md): country-named carousels lead; TikTok is the lab and gets two extra
# distinct country carousels a week (TikTok only); the weekly video is card-first; one tip, one role with its pay, one
# scam sign. Instagram and Facebook get the strongest posts, not everything.
SLOTS = [(0, "weekly-video", {}), (1, "country-carousel", {}), (1, "country-carousel", {"platforms": ["tiktok"]}),
         (2, "tips", {}), (4, "role-single", {}), (5, "country-carousel", {}),
         (5, "country-carousel", {"platforms": ["tiktok"]}), (6, "safety", {})]
COUNTRY_GAP_DAYS = 21          # do not feature the same country twice within three weeks
MIN_COUNTRY_ROLES = 3          # a country post needs at least this many qualifying roles


def pick_country(jobs: list[dict], used: list[dict], date: str, now=None) -> str | None:
    """Next country by live supply (the US excluded: the audience is outside it), not featured in the last 21 days."""
    d = dt.date.fromisoformat(date)
    recent = {p.get("country") for p in used if p.get("country") and p.get("date")
              and abs((d - dt.date.fromisoformat(p["date"])).days) <= COUNTRY_GAP_DAYS}
    for c in feed.country_counts(jobs, now):
        if c == "United States" or c in recent:
            continue
        if len(feed.country_pool(jobs, c, now, limit=MIN_COUNTRY_ROLES)) >= MIN_COUNTRY_ROLES:
            return c
    return None


def country_post(pid, date, country, hook, stats, platforms):
    slides = [{"t": "cover", "kicker": f"Remote jobs in {country}", "title": f"Remote jobs open in {country}",
               "sub": "{country_count} open to applicants there. Swipe for three."},
              {"t": "jobs", "count": 3},
              {"t": "cta", "kicker": "Not your country?", "title": "Not your country?",
               "sub": "Type where you live. The board shows what's open to you."}]
    caption = (f"{hook}\n\nThree of the newest, each with where it hires from, the posted date and the pay if the posting states it. "
               f"We opened each posting to check it's still live.\n\nWhich country should we do next? Tell us below. "
               f"Link in bio. Check each employer's rules before you apply.\n\n{TAGS['roles']}")
    return {"id": pid, "date": date, "pillar": "jobs", "format": "carousel", "series": "country-carousel", "country": country,
            "title": f"Real roles open in {country} (carousel)", "hook": hook, "caption": caption,
            "visuals": "Role cards for the country picked on the day from the live feed (feed.country_pool).",
            "render": {"slides": slides}, "variable": "None: judged against fixed thresholds, not a winner test.",
            "featured_jobs": [], "measured_on": stats["measured_on"], "number_dated_on_screen": True, "platforms": platforms}


def history(exclude: str | None = None) -> list[dict]:
    """Every planned post, plus everything published outside the calendars (social/post-log.csv)."""
    import csv
    out = [p for f in sorted(CAL.glob("*.posts.json")) if f.name != exclude for p in check_post.load_posts(f)]
    log = ROOT / "social" / "post-log.csv"
    if log.exists():
        for r in csv.DictReader(log.open(encoding="utf-8")):
            if r.get("hook") and r.get("published_at_utc"):
                out.append({"id": r["post_id"], "date": r["published_at_utc"][:10], "hook": r["hook"], "series": r.get("series")})
    return out


def pick_hook(series: str, date: str, used: list[dict], stats: dict) -> str | None:
    """Least recently used line from the bank that is not like any hook used in the last 60 days."""
    bank = json.loads((DATA / "hook_bank.json").read_text(encoding="utf-8")).get(series, [])
    d = dt.date.fromisoformat(date)
    recent = [check_post._norm_hook(p) for p in used
              if p.get("date") and abs((d - dt.date.fromisoformat(p["date"])).days) <= 60]
    def last_use(line):
        dates = [p["date"] for p in used if SequenceMatcher(None, check_post._norm_hook({"hook": line}), check_post._norm_hook(p)).ratio() >= 0.8]
        return max(dates) if dates else ""
    for line in sorted(bank, key=last_use):
        try:
            filled = line.format(**{**stats, "country": "{country}"})
        except (KeyError, IndexError):
            filled = line
        n = check_post._norm_hook({"hook": filled})
        if all(SequenceMatcher(None, n, r).ratio() < 0.8 for r in recent):
            return filled
    return None


def pick_tip_set(series: str, used: list[dict]) -> tuple[str, dict] | None:
    sets = json.loads((DATA / "tip_sets.json").read_text(encoding="utf-8"))["sets"]
    usage = {k: max([p["date"] for p in used if p.get("tip_set") == k] + [v.get("first_used", "")]) for k, v in sets.items()}
    cands = sorted((k for k, v in sets.items() if v["series"] == series), key=lambda k: usage[k])
    return (cands[0], sets[cands[0]]) if cands else None


def pick_cast(date: str, used: list[dict]) -> dict:
    """Presenter and setting for the weekly video: least-recently-used active presenter, then a setting not used with
    them within rotation_weeks (social/data/cast.json). Falls back to a 'to-create' presenter when only one is active
    and it was used last week, so the cast grows inside the credit budget."""
    cast = json.loads((DATA / "cast.json").read_text(encoding="utf-8"))
    d = dt.date.fromisoformat(date)
    past = [(p["date"], p.get("cast", {})) for p in used if p.get("cast")]
    def last(pid):
        return max([dd for dd, c in past if c.get("presenter") == pid] + [""])
    pool = [x for x in cast["presenters"] if x["status"] == "active"]
    pick = sorted(pool, key=lambda x: last(x["id"]))[0]
    if last(pick["id"]) and (d - dt.date.fromisoformat(last(pick["id"]))).days <= 7:
        new = [x for x in cast["presenters"] if x["status"] == "to-create"]
        if new:
            pick = new[0]
    window = d - dt.timedelta(weeks=cast["rotation_weeks"])
    taken = {c.get("setting") for dd, c in past if c.get("presenter") == pick["id"] and dt.date.fromisoformat(dd) >= window}
    def set_last(s):
        return max([dd for dd, c in past if c.get("setting") == s] + [""])
    setting = sorted((s for s in cast["settings"] if s not in taken), key=set_last)[0]
    return {"presenter": pick["id"], "voice": pick["voice"], "persona": pick["persona"], "look": pick["look"],
            "setting": setting, "new_presenter": pick["status"] == "to-create"}


def roles_post(pid, date, series, hook, count, stats):
    plain = series == "role-single"
    slides = ([{"t": "jobs", "count": 1, "worldwide_only": True}] if plain else [
        {"t": "cover", "kicker": "Open beyond one country", "title": hook.rstrip("."), "sub": "Each is open worldwide, or across a whole region. Swipe for the details."},
        {"t": "jobs", "count": count},
        {"t": "cta", "title": "Find yours on the board", "sub": "Type where you live and see only the jobs open to you."}])
    body = ("Where you can apply from, the posted date and the pay (if the posting states it) are on the card. The original posting is one tap away on the board."
            if plain else "Each is open worldwide or across a whole region, and we opened every posting to check it's still live. Swipe for where you can apply from, the posted date and the pay, if stated.")
    caption = f"{hook}\n\n{body}\n\nLink in bio. Check each employer's rules for your country before you apply.\n\n{TAGS['roles']}"
    return {"id": pid, "date": date, "pillar": "jobs", "format": "image" if plain else "carousel", "series": series,
            "title": f"Real roles ({'single image' if plain else 'carousel'})", "hook": hook, "caption": caption,
            "visuals": "Role cards picked on the day from the live feed (renderer rules).", "render": {"slides": slides},
            "variable": "Hook wording (rotated from the bank).", "featured_jobs": [], "measured_on": stats["measured_on"],
            "number_dated_on_screen": True}


def build(thursday: str, jobs: list[dict], state: dict) -> dict:
    t = dt.date.fromisoformat(thursday)
    if t.weekday() != 3:
        raise SystemExit(f"{thursday} is not a Thursday")
    stats = feed.stats(jobs)
    used = history(exclude=f"{thursday}.posts.json")
    wk = f"w{t.isocalendar()[1]}"
    posts = []
    for n, (offset, series, opts) in enumerate(SLOTS, 1):
        date = (t + dt.timedelta(days=offset)).isoformat()
        pid = f"{wk}-p{n}"
        hook = pick_hook(series, date, used + posts, stats)
        if series == "country-carousel":
            country = pick_country(jobs, used + posts, date)
            if not country:
                p = {"id": pid, "date": date, "series": series, "needs_writing": "no country has enough qualifying roles: pick one by hand"}
            else:
                h = (hook or "Remote jobs open to applicants in {country}.").format(country=country, **{k: v for k, v in stats.items() if k != "country"})
                p = country_post(pid, date, country, h, stats, opts.get("platforms", PLATFORMS))
        elif series in ("roles-carousel", "role-single"):
            p = roles_post(pid, date, series, hook or "Remote roles open beyond one country.", 3, stats)
            if not hook:
                p["needs_writing"] = "hook bank exhausted for this series: write a new hook and add it to hook_bank.json"
        elif series in ("tips", "safety"):
            ts = pick_tip_set(series, used + posts)
            if not ts:
                p = {"id": pid, "date": date, "series": series, "needs_writing": "no tip set for this series: write one"}
            else:
                key, s = ts
                h = hook or s["slides"][0].get("title", "")
                s = json.loads(json.dumps(s))
                if s["slides"] and s["slides"][0].get("t") == "cover":
                    s["slides"][0]["title"] = h.rstrip(".")   # the image's first slide carries the new hook too
                p = {"id": pid, "date": date, "pillar": "tips", "format": "carousel", "series": series, "tip_set": key,
                     "title": f"Tip: {key.replace('-', ' ')}", "hook": h,
                     "caption": f"{h}\n\n{s['caption_body']}\n\n{s['hashtags']}",
                     "visuals": "Tip carousel from the library.", "variable": "Hook wording on a reused tip set.",
                     "render": {"date_line": "Yireh Careers tips", "slides": s["slides"]}}
        else:  # weekly video
            p = {"id": pid, "date": date, "pillar": "proof", "format": "video", "series": series, "hook": hook or "",
                 "title": "Weekly video", "ai_presenter": True, "ai_voice": True, "ai_label": True,
                 "needs_writing": "script, on-screen lines and caption (Monday session, video recipe); or the free screen-only version. Card-first recipe (9 Dec growth review): a real card on screen from the first second with the hook over it; the first spoken words are the specific promise (e.g. 'Three remote jobs open to applicants in <country>', or a pay or employer fact); about 20-25 s; the board named once, at the end",
                 "caption": "", "script": "", "on_screen": [], "visuals": "Presenter hook and close, live-board footage in the middle.",
                 "variable": "Opening line.", "measured_on": stats["measured_on"], "number_dated_on_screen": True,
                 "cast": pick_cast(date, used + posts)}
            p["needs_writing"] += (f" Write it for {p['cast']['presenter']} ({p['cast']['persona']}) in this setting: "
                                   f"{p['cast']['setting']}." + (" New presenter: generate the look and audition the voice first, then add the BHuman ids to cast.json." if p['cast']['new_presenter'] else ""))
        p.setdefault("platforms", opts.get("platforms", PLATFORMS))
        p.setdefault("time_utc", state.get("posting_time_utc", "15:00"))
        p["day"] = dt.date.fromisoformat(date).strftime("%a")
        p.setdefault("funnel", GOALS[series][0])
        p.setdefault("goal_metric", GOALS[series][1])
        posts.append(p)
    return {"week": thursday, "title": f"Week of Thursday {t.day} {t:%B %Y}",
            "status": f"DRAFT by plan_week.py ({dt.date.today().isoformat()}). Mode: {state.get('mode')}. Posts marked needs_writing are finished in the Monday session.",
            "measured_on": stats["measured_on"], "test": "Hook wording per series (rotated); see each post.", "posts": posts}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("thursday")
    ap.add_argument("--feed")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    out = CAL / f"{a.thursday}.posts.json"
    if out.exists() and not a.force:
        raise SystemExit(f"{out.name} exists (use --force to replace a draft)")
    state = json.loads((ROOT / "social" / "state.json").read_text(encoding="utf-8"))
    week = build(a.thursday, feed.load(a.feed), state)
    out.write_text(json.dumps(week, indent=2, ensure_ascii=False), encoding="utf-8")
    todo = [p["id"] for p in week["posts"] if p.get("needs_writing")]
    print(out, f"{len(week['posts'])} posts;", "needs writing: " + (", ".join(todo) if todo else "none"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
