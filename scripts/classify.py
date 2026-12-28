"""Context-aware classifier for job listings.

Reads the title, location field, structured hints and the full description and
returns, for every listing: work arrangement, geographic eligibility, office
attendance, experience level, categories, quality flags, the evidence behind
each decision, a confidence, and any unresolved questions.

No single keyword decides the outcome. Evidence is gathered per sentence,
negations and company-level wording are recognised, and contradictions are
flagged for review rather than silently resolved.
"""

import html
import json
import re
import unicodedata
from pathlib import Path

LEXICON_PATH = Path(__file__).resolve().parent.parent / "data" / "geo_lexicon.json"

FULLY_REMOTE = "fully_remote"
REMOTE_RESTRICTED = "remote_geo_restricted"
REMOTE_UNCLEAR = "remote_unclear"
HYBRID = "hybrid"
ON_SITE = "on_site"

# ── Text helpers ──────────────────────────────────────────────────────

def clean_text(text):
    if not text:
        return ""
    t = html.unescape(text) if "&lt;" in text or "&amp;" in text else text
    t = re.sub(r"<\s*(br|/p|/li|/div|/h\d|/ul)\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = html.unescape(t)
    t = unicodedata.normalize("NFKC", t)
    t = t.replace("’", "'").replace("‘", "'").replace("–", "-").replace("—", "-")
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    t = re.sub(r"\n\s*\n+", "\n", t)
    return t.strip()[:30000]


def split_sentences(text):
    # "; " splits, except inside a list of "City, State" places: "reside in Atlanta, Georgia; Chicago, Illinois; ..."
    # (Oscar Health, card showed only Atlanta, found 25 Nov 2026)
    parts = re.split(r"(?<=[.!?])\s+|\n+|•|\s-\s|;\s(?![A-Z][a-z]+(?:\s[A-Z][a-z]+)*,\s[A-Z][a-z])", text)
    return [p.strip()[:420] for p in parts if p and len(p.strip()) > 2]


def _snip(s, n=170):
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


NEG_BEFORE = re.compile(r"\b(no|not|non|never|without|isn't|aren't|don't|doesn't|neither|nor|zero|cannot|can't)\b", re.I)
NEG_AFTER = re.compile(
    r"^\W{0,3}(?:is|are|will be|would be)?\s*(?:not|never)\s+(?:required|needed|expected|necessary|available|possible|permitted)"
    r"|^\W{0,3}(?:not required|not needed|is optional|isn't required|aren't required)", re.I)


def _negated(sentence, m):
    before = sentence[max(0, m.start() - 45): m.start()]
    after = sentence[m.end(): m.end() + 45]
    return bool(NEG_BEFORE.search(before)) or bool(NEG_AFTER.search(after))


# ── Geography ─────────────────────────────────────────────────────────

class _Geo:
    def __init__(self, path=LEXICON_PATH):
        lex = json.loads(Path(path).read_text(encoding="utf-8"))
        self.country_names = [c["name"] for c in lex["countries"]]
        self.regions = lex["regions"]
        self.us_states = lex["usStates"]
        self.us_abbr = set(lex["usStateAbbreviations"])
        self.abbr_to_state = {a: n.replace(" (US)", "") for a, n in zip(lex["usStateAbbreviations"], lex["usStates"])}
        self.cities = lex["cities"]
        self.provinces = lex["provinces"]
        self.timezones = lex["timezones"]
        ci, cs, self.map = [], [], {}
        for c in lex["countries"]:
            name = c["name"]
            if name in ("Georgia", "Jordan", "Chad"):
                continue
            ci.append(name)
            self.map[name.lower()] = ("country", name)
            for a in c["aliases"] + c["demonyms"]:
                if a == "us":
                    # the English pronoun; only the capitalised "US" counts as a country (added below)
                    pass
                elif a.isupper() or len(a) <= 3 or "." in a:
                    cs.append(a)
                else:
                    ci.append(a)
                self.map[a.lower()] = ("country", name)
        self.map["us"] = ("country", "United States")
        self.map["uk"] = ("country", "United Kingdom")
        self.map["uae"] = ("country", "United Arab Emirates")
        self.region_alias = {}
        for rname, r in self.regions.items():
            for a in r["aliases"]:
                self.region_alias[a.lower()] = rname
        reg_ci = [a for a in self.region_alias if len(a) > 3]
        reg_cs = ["EU", "EEA", "UK", "US", "UAE", "EMEA", "APAC", "DACH", "LATAM", "MENA", "GCC", "ANZ", "SEA"]
        for a in reg_cs:
            if a.lower() in self.region_alias:
                self.map.setdefault(a.lower(), ("region", self.region_alias[a.lower()]))
        for a in reg_ci:
            self.map[a] = ("region", self.region_alias[a])
        for s in self.us_states:
            nm = s.replace(" (US)", "")
            ci.append(nm)
            self.map[nm.lower()] = ("state", "United States")
        for p, c in self.provinces.items():
            ci.append(p)
            self.map[p.lower()] = ("state", c)
        for city, c in self.cities.items():
            ci.append(city)
            self.map[city.lower()] = ("city", c)
        ci += reg_ci
        ci = sorted(set(ci), key=len, reverse=True)
        self.re_ci = re.compile(r"(?<![A-Za-z])(" + "|".join(re.escape(x) for x in ci) + r")(?![A-Za-z])", re.I)
        cs_all = sorted(set(cs + ["US", "U.S.", "USA", "U.S.A.", "UK", "U.K.", "UAE", "EU", "EEA", "EMEA", "APAC", "DACH", "LATAM", "MENA", "GCC", "ANZ"]), key=len, reverse=True)
        self.re_cs = re.compile(r"(?<![A-Za-z])(" + "|".join(re.escape(x) for x in cs_all) + r")(?![A-Za-z])")
        self.re_state_abbr = re.compile(r",\s*([A-Z]{2})(?![A-Za-z])")

    def find_places(self, text, allow_state_abbr=False):
        """Return list of dicts {kind, name, raw} for places found in text."""
        found, seen = [], set()
        spans = []
        for m in self.re_ci.finditer(text):
            spans.append((m.start(), m.end(), m.group(1)))
        for m in self.re_cs.finditer(text):
            spans.append((m.start(), m.end(), m.group(1)))
        spans.sort()
        last_end = -1
        for s, e, raw in spans:
            if s < last_end:
                continue
            key = raw.lower().replace(".", "")
            hit = self.map.get(raw.lower()) or self.map.get(key)
            if not hit:
                continue
            kind, name = hit
            if raw.lower() in ("washington",) and "dc" not in text.lower():
                pass
            last_end = e
            k = (kind, name, raw.lower())
            if k not in seen:
                seen.add(k)
                found.append({"kind": kind, "name": name, "raw": raw})
        if allow_state_abbr:
            for m in self.re_state_abbr.finditer(text):
                if m.group(1) in self.us_abbr:
                    full = self.abbr_to_state[m.group(1)]
                    if any(f["kind"] == "state" and f["raw"].lower() == full.lower() for f in found):
                        continue
                    k = ("state", "United States", full.lower())
                    if k not in seen:
                        seen.add(k)
                        found.append({"kind": "state", "name": "United States", "raw": full})
        return found

    def expand(self, places):
        """Return (countries, regions) lists for a list of places."""
        countries, regions = [], []
        for p in places:
            if p["kind"] == "region":
                if p["name"] not in regions:
                    regions.append(p["name"])
                for c in self.regions[p["name"]]["members"]:
                    if c not in countries:
                        countries.append(c)
            else:
                if p["name"] not in countries:
                    countries.append(p["name"])
        return countries, regions


_GEO = None


def geo():
    global _GEO
    if _GEO is None:
        _GEO = _Geo()
    return _GEO


# ── Work arrangement ──────────────────────────────────────────────────

LOC_REMOTE = re.compile(r"\b(remote|anywhere|worldwide|work from home|wfh|home[- ]based|distributed|telecommut\w*|virtual|global)\b", re.I)
OR_REMOTE_RE = re.compile(r"\b(?:or|/)\s*remote\b|\bremote\s*(?:or|/)\s", re.I)
LOC_HYBRID = re.compile(r"\bhybrid\b", re.I)
LOC_ONSITE = re.compile(r"\b(on[- ]?site|in[- ]office|in[- ]person|office[- ]based)\b", re.I)

STRONG_REMOTE = [
    (r"\b(fully|100%|completely|entirely|totally|100 percent)[ -]remote\b", 3.0),
    (r"\bwork(?:ing)? (?:from|at) home\b", 3.0),
    (r"\bwork(?:ing)? from anywhere\b", 3.0),
    (r"\bwork remotely\b", 3.0),
    (r"\blocation[- ]independent\b", 3.0),
    (r"\btelecommut\w+", 3.0),
    (r"\bhome[- ]based\b", 3.0),
    (r"\bvirtual (?:position|role|job|opportunity|assistant position)\b", 3.0),
    (r"\bremote (?:position|role|job|opportunity)\b", 3.0),
    (r"\bremote work\b", 1.0),
    (r"\b(?:this|the) (?:position|role|job) is (?:fully |100% )?remote\b", 3.0),
    (r"\bremote,? (?:work|working) (?:environment|arrangement)\b", 3.0),
    (r"\b(?:work )?location\s*:?\s*[-]?\s*(?:fully\s+)?remote\b", 3.0),
    (r"\bremote[- ]first\b", 2.0),
    (r"\bfully[- ]distributed\b|\b(?:globally |geographically )?distributed (?:team|company|workforce|organi[sz]ation)\b", 1.5),
]
STRONG_REMOTE_RE = [(re.compile(p, re.I), w) for p, w in STRONG_REMOTE]
BARE_REMOTE_RE = re.compile(r"\bremote(?:ly)?\b", re.I)
WEAK_REMOTE_RE = re.compile(r"\bremote[- ]friendly\b|\bflexible (?:work )?(?:location|arrangement)s?\b|\bwork flexibility\b", re.I)

COMPANY_LEVEL_RE = re.compile(
    r"\b(?:some|certain|select|various|many|other|several|a number of|eligible|most)\s+(?:roles|positions|jobs|opportunities|teams)\b"
    r"|opportunities (?:are )?available|remote (?:and|or|/) ?(?:hybrid|on-?site|in-?office) (?:options|roles|positions|opportunities|working)"
    r"|(?:options|flexibility|ability|opportunity|opportunities) (?:for|to) work(?:ing)? remotely"
    r"|we (?:also )?offer (?:flexible|remote|hybrid)|remote work (?:options|policy|perks?|benefits?)"
    r"|depending on (?:the )?(?:role|position|team|location)|role[- ]dependent|varies (?:by|depending)|where (?:the )?(?:role|position) allows"
    r"|(?:we|our) (?:employees|team members|people)"
    r"|\bremote work,\s|\bremote work (?:stipend|budget|setup|allowance|equipment)|\bwork from home (?:stipend|budget|allowance|setup|equipment)", re.I)

HYBRID_PATTERNS = [
    (re.compile(r"#\s*LI\s*[-_]?\s*hybrid\b", re.I), 4.0, "#LI-Hybrid tag"),
    (re.compile(r"\b(?:required|expected|need(?:ed)?|must)\b[^.]{0,30}\bwork(?:ing)? (?:from|at|in) (?:a |an |our |the |one of our )?(?:[\w-]+\s){0,3}?(?:office|hq|headquarters)\b[^.]{0,40}\b(?:\d|one|two|three|four|five)\s*days?\s*(?:a|per|each|every)\s*(?:week|month)", re.I), 3.5, "set office days"),
    (re.compile(r"\(\s*hybrid\s*\)", re.I), 4.0, "(Hybrid) given as the location"),
    (re.compile(r"\bhybrid\b", re.I), 3.0, "hybrid wording"),
    (re.compile(r"\b(?:partially|partly) remote\b", re.I), 3.0, "partially remote"),
    # "Partial telecommuting permitted up to 3 days per week" beside a named job-site address is office work with some
    # home days, not a remote job (Langan Geotechnical Engineer, Tampa, Monday audit 7 Dec 2026). "Full-time telecommuting
    # is an option" (Reddit) stays remote evidence.
    (re.compile(r"\b(?:partial|part[- ]time)\s+telecommut\w+|\btelecommut\w+\s+(?:is\s+|are\s+)?(?:permitted|allowed|available|possible)\s+(?:for\s+)?up to\s+(?:\d|one|two|three|four)\s*days?\s*(?:a|per|each|/)\s*week", re.I), 3.5, "partial telecommuting"),
    (re.compile(r"(?<!\d)\d{1,2}\s?%\s*(?:of (?:the|your) time\s*)?(?:telecommut\w*|remote(?:ly)?|work(?:ing)? from home|wfh)\b", re.I), 3.5, "part-time telecommuting"),
    (re.compile(r"\b(?:\d|one|two|three|four|1-2|2-3|3-4)\s*(?:days?)\s*(?:a|per|each|/)\s*week\s*(?:in|at|on)[- ]?(?:the\s*)?(?:office|site)", re.I), 3.0, "set office days"),
    # one optional word between the number and "days": "three coordinated days in the office" (Brex, 25 Nov 2026)
    (re.compile(r"\b(?:in|at) the office\s+(?:\d|one|two|three|four)\b|\b(?:\d|one|two|three|four|five)\s+(?:[a-z]+\s+)?days?\s*(?:in|at) (?:the|our|an?) (?:[\w-]+\s)?office", re.I), 3.0, "set office days"),
    (re.compile(r"\b(?:every|each)\s+(?:monday|tuesday|wednesday|thursday|friday|week|other week)\b[^.]{0,50}\b(?:office|on-?site|in person)", re.I), 3.0, "recurring office day"),
    (re.compile(r"\b(?:office|on-?site|in person)\b[^.]{0,40}\b(?:every|each)\s+(?:monday|tuesday|wednesday|thursday|friday|week)\b", re.I), 3.0, "recurring office day"),
    (re.compile(r"\bmust (?:attend|come|be present|report|be (?:in|at|on))[^.]{0,40}\b(?:office|on-?site|in person|headquarters|hq)\b", re.I), 2.5, "must attend office"),
    (re.compile(r"\bflexible hybrid\b|\bhybrid (?:work|schedule|model|arrangement)\b", re.I), 3.0, "hybrid wording"),
    (re.compile(r"\bwork(?:ing)? from home\s+(?:on\s+)?(?:\d|one|two|three|four|(?:mon|tues|wednes|thurs|fri)days?)\b|\b(?:\d|one|two|three|four)\s*days?\s*(?:a|per|each)\s*week\s*(?:from home|remote(?:ly)?|working remotely)\b", re.I), 3.0, "partial home working"),
]
ONSITE_PATTERNS = [
    (re.compile(r"\bon[- ]?site\b", re.I), 2.0, "on-site wording"),
    (re.compile(r"\bin[- ]?office\b|\boffice[- ]based\b", re.I), 2.0, "office-based wording"),
    (re.compile(r"\bin[- ]person\b", re.I), 1.5, "in-person wording"),
    (re.compile(r"\bwork(?:ing)? (?:from|at|in) (?:our|the) (?:\w+\s){0,2}?(?:office|headquarters|hq|clinic|hospital|store|branch|warehouse|facility|campus|site|premises|restaurant|lab)\b", re.I), 2.5, "works at a physical workplace"),
    (re.compile(r"\brelocat\w+", re.I), 1.5, "relocation mentioned"),
    (re.compile(r"\bcommut\w+", re.I), 1.0, "commute mentioned"),
    (re.compile(r"\bphysical presence\b|\bat our office\b", re.I), 2.0, "physical presence"),
]
NOT_REMOTE_RE = re.compile(r"\b(?:not|isn't|no)\s+(?:a\s+|an\s+)?(?:fully\s+)?remote\b(?![- ]only|[- ]first)|\bremote (?:work )?(?:is )?not (?:available|possible|permitted|offered|an option)\b|\bno remote\b|\bnot eligible for remote\b", re.I)
OCCASIONAL_RE = re.compile(
    r"\boccasional(?:ly)?\b|\b(?:quarterly|annual(?:ly)?|bi-?annual(?:ly)?|twice a year|once a year|a few times (?:a|per) year|periodic(?:ally)?|from time to time|infrequent(?:ly)?)\b"
    r"|\b(?:company|team)[- ](?:retreat|offsite|off-site|meetup|summit|get-together|gathering)s?\b|\b(?:retreat|offsite|off-site|meetup)s?\b|\bas needed\b|\bwhen needed\b|\bad[- ]?hoc\b|\bon occasion\b|\brarely\b|\b(?:team )?gatherings?\b|\bmay be (?:asked|required|invited|expected) to (?:report|attend|travel|come|meet)", re.I)
OFFICE_WORD_RE = re.compile(r"\b(?:office|on-?site|in[- ]person|headquarters|hq|retreat|offsite|off-site|meetups?)\b", re.I)
NO_OFFICE_RE = re.compile(
    r"\b(?:no|not(?!\s+(?:limited|only|just|necessarily|restricted)\b)|never|without|zero)\b[^.]{0,45}\b(?:office|on-?site|commut\w*|in[- ]person|headquarters)\b"
    r"|\b(?:office|on-?site|commut\w*|in[- ]person)\b[^.]{0,35}\b(?:not|never)\s+(?:required|needed|necessary|expected)\b", re.I)
RESIDENCY_NEAR_RE = re.compile(r"\b(?:live|reside|located|be based|residing|living)\s+(?:within|near|in commuting distance|close to|no more than)\b[^.]{0,40}\b(?:\d+\s*(?:miles|mi|km|kilometers|kilometres|minutes|hours)|commut\w+|the office|our office|an office)", re.I)
REMOTE_AFTER_RE = re.compile(r"\bremote\s+(?:after|following|upon|once)\b[^.]{0,50}\b(?:training|onboarding|probation|ramp|period|months?|weeks?)\b|\b(?:training|onboarding)\b[^.]{0,40}\b(?:is|will be|are)?\s*(?:held\s+)?(?:on-?site|in[- ]person|at (?:our|the) office)\b", re.I)
VIRTUAL_TRAINING_RE = re.compile(r"\b(?:virtual|online|remote)\s+(?:training|onboarding)\b", re.I)


MIXED_RE = re.compile(r"\b(?:office|in[- ]person|on-?site|in-?office|hybrid)\b", re.I)
ARR_CTX_RE = re.compile(r"\(\s*hybrid\s*\)|\b(?:this|the)\s+(?:role|position|job|opportunity)\s+(?:is|will be)\s+(?:an?\s+)?hybrid\b|\bhybrid\s+(?:role|position|job|opportunity|employee|worker)s?\b|\b(?:office|on-?site|remote(?:ly)?|days?|week|working|work (?:from|arrangement|model|schedule|policy)|schedule|commut\w*|in[- ]person|location|attend|presence)\b", re.I)
TECH_HYBRID_RE = re.compile(r"^hybrid[- ]?(?:cloud|multi-?cloud|analy\w+|go-to-market|gtm|search|deploy\w*|infra\w*|app\w*|vehicle|encrypt\w*|integration|sales|motion|approach|architecture|solutions?|environments?|talent|delivery|experiences?|formats?|engineering|events?|models? (?:of|for) (?:delivery|talent|consulting))", re.I)
COMPANY_HYBRID_RE = re.compile(
    r"\b(?:is|are) a (?:hybrid|remote|distributed) (?:organi[sz]ation|company|team|workplace)\b"
    r"|\bremote (?:or|and|/) ?hybrid\b|\bhybrid (?:or|and|/) ?remote\b|\bhybrid (?:expectations|requirements)\b[^.]{0,60}\b(?:will be|communicated|discussed)\b"
    r"|\b(?:any|if any)\b[^.]{0,50}\bhybrid\b", re.I)
COMM_MODE_RE = re.compile(r"\b(?:online|virtual(?:ly)?|writing|written|oral|verbal|phone|telephone|email|video|remotely|digital|chat)\b", re.I)
CUSTOMER_CTX_RE = re.compile(r"\b(?:customers?|clients?|prospects?|partners?|sales calls?|demos?|presentations?|events?|conferences?|trade ?shows?|users?)\b", re.I)
IN_PERSON_ONBOARDING_RE = re.compile(r"\bin[- ]person\s+(?:onboarding|training|orientation)\b|\b(?:onboarding|training|orientation)\b[^.]{0,25}\bin[- ]person\b", re.I)


def _hint_value(hint):
    if not hint:
        return None
    h = str(hint).strip().lower().replace("-", "").replace(" ", "").replace("_", "")
    if h in ("remote", "true", "fullyremote"):
        return "remote"
    if h == "hybrid":
        return "hybrid"
    if h in ("onsite", "inoffice", "false_onsite"):
        return "onsite"
    return None


def assess_work_arrangement(title, location, description, hint=None, remote_feed=False):
    ev = []              # list of dicts: signal, text, effect
    remote = 0.0
    office = 0.0
    unresolved = []
    attendance = "none_stated"
    flags = set()

    def add(signal, text, effect):
        ev.append({"signal": signal, "text": _snip(text), "effect": effect})

    # structured hint
    h = _hint_value(hint)
    if h == "remote":
        remote += 3.0; add("structured work-arrangement field", f"field says remote ({hint})", "remote")
    elif h == "hybrid":
        office += 3.0; add("structured work-arrangement field", f"field says hybrid ({hint})", "hybrid")
    elif h == "onsite":
        office += 3.0; add("structured work-arrangement field", f"field says on-site ({hint})", "on_site")

    # location field
    loc = location or ""
    if LOC_HYBRID.search(loc):
        office += 3.0; add("location field", loc, "hybrid")
    elif LOC_ONSITE.search(loc) or (re.search(r"\boffice\b", loc, re.I) and not LOC_REMOTE.search(loc)):
        office += 3.0; add("location field", loc, "on_site")
    if LOC_REMOTE.search(loc):
        remote += 3.0; add("location field", loc, "remote")

    # title
    ttl = title or ""
    if re.search(r"\bhybrid\b", ttl, re.I):
        office += 2.0; add("title", ttl, "hybrid")
    if re.search(r"\b(on[- ]?site|in[- ]office|office[- ]based)\b", ttl, re.I):
        office += 2.0; add("title", ttl, "on_site")
    if re.search(r"\b(remote|work from home|wfh|virtual|telecommut\w*|home[- ]based)\b", ttl, re.I):
        remote += 2.0; add("title", ttl, "remote")

    text = clean_text(description)
    sents = split_sentences(text)
    strong_hits = bare_hits = 0
    occasional_seen = False
    company_level_seen = False
    recurring_seen = False
    full_remote_explicit = False
    role_remote = h == "remote" or bool(LOC_REMOTE.search(loc)) or bool(re.search(r"\b(remote|work from home|wfh|virtual|telecommut\w*|home[- ]based)\b", ttl, re.I))
    virtual_training = bool(VIRTUAL_TRAINING_RE.search(text))

    for s in sents:
        company_level = bool(COMPANY_LEVEL_RE.search(s)) and bool(BARE_REMOTE_RE.search(s))
        if NOT_REMOTE_RE.search(s):
            office += 3.0; add("description", s, "on_site"); continue
        occasional_here = bool(OCCASIONAL_RE.search(s)) and bool(OFFICE_WORD_RE.search(s))
        company_hybrid = bool(COMPANY_HYBRID_RE.search(s))
        hy_hit = False
        for rx, w, label in HYBRID_PATTERNS:
            m = rx.search(s)
            if not m or _negated(s, m):
                continue
            if label in ("hybrid wording", "partially remote"):
                if TECH_HYBRID_RE.search(s[m.start(): m.start() + 40]) or re.search(r"(?:cloud|multi|self-?hosted|and)\s*$", s[max(0, m.start() - 14): m.start()], re.I):
                    continue
                if not ARR_CTX_RE.search(s):
                    continue
            if occasional_here and label == "must attend office":
                break
            if company_hybrid:
                office += 0.8; add("description (company-level wording)", s, "unclear")
                unresolved.append("The listing mentions hybrid arrangements in general terms; confirm what applies to this role.")
            else:
                office += w; add("description", s, "hybrid"); recurring_seen = True
            hy_hit = True
            break
        if hy_hit:
            continue
        mixed = bool(MIXED_RE.search(s))
        # remote evidence
        matched_strong = False
        for rx, wt in STRONG_REMOTE_RE:
            m = rx.search(s)
            if m and not _negated(s, m):
                matched_strong = True
                if company_level:
                    company_level_seen = True
                    add("description (company-level wording, not counted)", s, "unclear")
                elif strong_hits < 2:
                    strong_hits += 1
                    if wt >= 3.0 and not mixed:
                        role_remote = True
                    remote += 0.5 if mixed else wt
                    add("description (mixed office and remote wording)" if mixed else "description", s, "remote (weak)" if mixed else "remote")
                    if not mixed and re.search(r"(fully|100%|completely|entirely|totally)[ -]remote|remote[- ]first|work from anywhere|location[- ]independent", s, re.I):
                        full_remote_explicit = True
                break
        if not matched_strong:
            if company_level:
                company_level_seen = True
                add("description (company-level wording, not counted)", s, "unclear")
            elif WEAK_REMOTE_RE.search(s):
                remote += 0.8; add("description", s, "remote (weak)")
            elif BARE_REMOTE_RE.search(s) and bare_hits < 3:
                m = BARE_REMOTE_RE.search(s)
                if not _negated(s, m):
                    bare_hits += 1
                    remote += 0.5
                    if bare_hits == 1:
                        add("description", s, "remote (weak)")

        # office evidence (on-site wording, attendance)
        if NO_OFFICE_RE.search(s) and not occasional_here:
            remote += 1.0; add("description (explicitly no office)", s, "remote"); attendance = "explicitly_none"
            continue
        if occasional_here:
            occasional_seen = True
            add("description (occasional attendance)", s, "occasional")
            continue
        if IN_PERSON_ONBOARDING_RE.search(s) and not virtual_training:
            office += 1.0; flags.add("in_person_onboarding")
            unresolved.append("Mentions in-person onboarding or training; confirm how long and whether the ongoing role is remote.")
            add("description", s, "unclear")
            continue
        for rx, w, label in ONSITE_PATTERNS:
            m = rx.search(s)
            if not m:
                continue
            if _negated(s, m):
                remote += 1.0; add("description (explicitly no office)", s, "remote"); attendance = "explicitly_none"
                break
            if label in ("in-person wording", "on-site wording", "office-based wording") and (COMM_MODE_RE.search(s) or CUSTOMER_CTX_RE.search(s)):
                break
            if label == "works at a physical workplace" and CUSTOMER_CTX_RE.search(s) and re.search(r"\b(?:visit|meet|travel)", s, re.I):
                break
            office += w; add("description", s, "on_site")
            break

        if RESIDENCY_NEAR_RE.search(s):
            unresolved.append("Applicants must live near an office; confirm whether office attendance is expected.")
            flags.add("residency_near_office"); add("description", s, "unclear")
            office += 1.0
        if REMOTE_AFTER_RE.search(s) and not virtual_training:
            unresolved.append("Remote only after training or onboarding; confirm whether that period is on-site and how long it lasts.")
            flags.add("remote_after_training"); add("description", s, "unclear")

    # decision
    conflict = False
    arrangement = None
    confidence = "medium"
    r, o = remote, office

    if r >= 2 and o >= 2 and o >= 2 * r and o - r >= 3:
        arrangement = HYBRID if any(e["effect"] == "hybrid" for e in ev) else ON_SITE
        confidence = "medium"
    elif r >= 2 and o >= 2:
        conflict = True
        arrangement = HYBRID if o >= r else REMOTE_UNCLEAR
        confidence = "low"
        unresolved.append("The listing contradicts itself about remote versus office work; needs review.")
    elif o >= 3 and r < 2:
        arrangement = HYBRID if any(e["effect"] == "hybrid" for e in ev) else ON_SITE
        confidence = "high" if o >= 5 else "medium"
    elif r >= 3 and o < 2 and not role_remote:
        arrangement = REMOTE_UNCLEAR
        confidence = "low"
        unresolved.append("Remote is mentioned only in general terms about the company; the listing does not state this role is remote.")
    elif r >= 3 and o < 2:
        arrangement = FULLY_REMOTE
        confidence = "high" if (full_remote_explicit or r >= 5) and not flags else "medium"
        if o >= 1 and "residency_near_office" in flags:
            arrangement = REMOTE_UNCLEAR; confidence = "low"
    elif r >= 1 and o < 2:
        arrangement = REMOTE_UNCLEAR
        confidence = "low" if (r < 2 or not role_remote) else "medium"
    elif remote_feed and o < 2:
        arrangement = REMOTE_UNCLEAR
        confidence = "low"
        add("source", "listed on a remote-job feed; the listing itself does not say", "unclear")
    else:
        arrangement = ON_SITE
        confidence = "low"
        flags.add("no_remote_evidence")
        unresolved.append("No evidence in the listing that the role is remote.")

    if arrangement in (FULLY_REMOTE, REMOTE_UNCLEAR) and flags & {"remote_after_training", "residency_near_office"}:
        arrangement = REMOTE_UNCLEAR
        confidence = "low"
    if arrangement == FULLY_REMOTE and company_level_seen and not (h == "remote" or LOC_REMOTE.search(loc) or full_remote_explicit):
        arrangement = REMOTE_UNCLEAR; confidence = "low"
    if arrangement == REMOTE_UNCLEAR and company_level_seen:
        unresolved.append("The listing only mentions remote work in general company terms; it does not confirm this role.")

    if arrangement == HYBRID or (arrangement == ON_SITE and "no_remote_evidence" not in flags):
        attendance = "recurring" if arrangement == HYBRID else "required"
    elif occasional_seen:
        attendance = "occasional"
        unresolved.append("Occasional office or in-person attendance is mentioned; confirm how often.")
        if arrangement == FULLY_REMOTE:
            confidence = "medium"
    elif attendance == "none_stated" and arrangement in (FULLY_REMOTE, REMOTE_UNCLEAR):
        attendance = "none_stated"
    if recurring_seen and arrangement in (FULLY_REMOTE, REMOTE_UNCLEAR) and conflict:
        attendance = "recurring"

    return {
        "arrangement": arrangement,
        "attendance": attendance,
        "confidence": confidence,
        "conflict": conflict,
        "unresolved": list(dict.fromkeys(unresolved)),
        "evidence": ev,
        "flags": sorted(flags),
        "scores": {"remote": round(r, 1), "office": round(o, 1)},
    }


# ── Geographic eligibility ────────────────────────────────────────────

WW_COMPANY_LEVEL_RE = re.compile(r"\b(?:many|some|most|certain|select|several|various|other)\s+(?:of our\s+)?(?:roles|positions|jobs|teams|opportunities)\b|see (?:the )?individual (?:job )?listings?|depending on (?:the )?(?:role|position|team)|\b(?:employees|people|team members|colleagues|teammates|staff|Netlifers|members)\s+(?:working\s+|based\s+|located\s+|living\s+)?(?:across|in|from)\s+(?:over\s+|more than\s+)?\d+\+?\s+countries|\bglobally distributed (?:company|teams?|organi[sz]ation|workforce)\b", re.I)
TITLE_WORLDWIDE_RE = re.compile(r"\b(?:worldwide|world[- ]wide|anywhere|work from anywhere)\b", re.I)
WORLDWIDE_LOC = re.compile(r"\b(anywhere|worldwide|world[- ]wide|global(?:ly)?|all countries|any country|work from anywhere)\b", re.I)
WORLDWIDE_DESC = re.compile(
    r"\b(?:anywhere in the world|from anywhere in the world|any (?:country|location)|all countries|worldwide|world[- ]wide|globally|work from anywhere|"
    r"from anywhere|any time ?zone|all time ?zones|no location restrictions?|location[- ]independent|open to (?:candidates|applicants|talent) (?:from )?(?:anywhere|all|any|around the world|across the world))\b", re.I)
APPLICANT_CONTEXT = re.compile(r"\b(candidates?|applicants?|hir(?:e|ing)|apply|work from|located|based|open to|eligible|team members?|you can|join us|talent|employees?|contractors?)\b", re.I)
EXCLUSION_RE = re.compile(
    r"\b(?:exclud\w+|except(?: for)?|sanction\w*|embargo\w*|not (?:available|eligible|permitted|open|hiring|accepting))\b"
    r"|\b(?:unable|cannot|can't|can not|not able|do not|don't|does not|not currently)\b[^.;]{0,60}?\b(?:hire|hiring|employ\w*|engage|onboard\w*|accept\w*|consider\w*|work\w*|permanently)\b",
    re.I)
# Equal-opportunity and similar boilerplate says "does not discriminate ... in hiring" and
# often names a country; that is not a place the employer refuses to hire.
NON_RESTRICTION_RE = re.compile(r"\b(?:discriminat\w*|equal[- ]opportunity|equal employment|affirmative action|harass\w*|retaliat\w*|reasonable accommodations?|protected (?:class|characteristic|status)|background checks?|drug (?:test|screen)\w*|arrest|convictions?|criminal (?:history|records?)|fair chance|ordinance|pay transparency|salary history|local law(?:\s+\d+)?|automated employment decision\w*)\b|\bif you (?:are|reside|live)\b[^.]{0,40}\b(?:applicant|candidate|employee|resident|residing|located)", re.I)
# Pay tables list US states and cities ("Based in New York, New Jersey: $136,000"); those are pay zones, not where applicants may live.
PAY_SENT_RE = re.compile(r"\b(?:salary|pay\s+(?:range|band|scale|transparency|information|zone)s?|compensation|base\s+pay|estimated\s+pay|on-target earnings)\b|\bOTE\b|[$\u20ac\u00a3]\s?\d|\b\d{2,3},\d{3}\b", re.I)
PAY_TIER_LINE_RE = re.compile(r"\W*(?:based|residing|located|living)\s+in\b", re.I)
# Company-level descriptions of where its people are ("our employees based in the UK, Germany ...") say nothing about this job.
# A benefits line that names who gets a benefit is not a hiring restriction: "dental and vision for US based
# candidates" (Octopus Deploy, Western Australia roles labelled United States, found 25 Nov 2026). Only that
# clause is removed; the rest of the sentence is still read.
BENEFIT_WORD_RE = re.compile(r"\b(?:benefits?|health ?care|healthcare|dental|vision|medical|insurance|401\s?\(?k\)?|pension|retirement|perks?|stipends?|parental leave|annual leave|PTO)\b", re.I)
BENEFIT_FOR_PLACE_RE = re.compile(r"\bfor\s+(?:our\s+|all\s+)?(?:[A-Z][\w.]*\s?){1,3}[- ]?based\s+(?:candidates|employees|team members|staff|people|hires|colleagues|workers)\b")
PRESENCE_RE = re.compile(r"\b(?:our|its|the)\s+(?:employees|team members|people|colleagues|staff|teams?|offices?)\b[^.]{0,60}\b(?:based|located|spread|across)\b|\b(?:offices?|employees|team members)\s+(?:are\s+)?(?:based\s+)?(?:in|across)\b|\bheadquartered\b|\bour global presence\b|\bwith (?:offices|employees|teams) in\b", re.I)
# a work-authorisation sentence is a visa requirement, not a list of places the employer will not hire in
AUTH_SENTENCE_RE = re.compile(r"\b(?:work authori[sz]ation|authori[sz]ed to work|right to work|employment authori[sz]ation|(?:visa )?sponsorship)\b", re.I)
SKILL_CLAUSE_RE = re.compile(r"\b(?:(?:working|deep|strong|good|solid|proven)\s+)?(?:knowledge|familiarity|understanding)\s+(?:of|with)\b[^.;]*", re.I)
RESTRICTION_CUES = [
    re.compile(r"^\W{0,3}(?:work |job )?location\s*:", re.I),
    re.compile(r"\b(?:candidates|applicants|residents|those)\s+who\s+(?:reside|live|are (?:located|based|resident))\s+in\b", re.I),
    re.compile(r"\b(?:must|need to|have to|required to|should)\s+(?:be\s+)?(?:legally\s+)?(?:located|based|resid\w+|living|live)\s+(?:in|within)\b", re.I),
    re.compile(r"\b(?:candidates|applicants|you|we)\s+(?:must|should|need to|can only|are only able to)\s+(?:be\s+)?(?:legally\s+)?(?:authori[sz]ed|eligible|entitled|permitted|able|hire|accept|consider)", re.I),
    re.compile(r"\b(?:authori[sz]ed|eligible|legally entitled|right) to work (?:in|within|from)\b", re.I),
    re.compile(r"\bonly\s+(?:accepting|considering|hiring|open to|available to|available in|hire)\b", re.I),
    re.compile(r"\b(?:open|available)\s+(?:only\s+)?to\s+(?:candidates|applicants|residents)\s+(?:in|from|located)\b", re.I),
    re.compile(r"\bresidents? of\b", re.I),
    re.compile(r"\b(?:based|located|living|resident|residing)\s+in\s+(?:the\s+)?[A-Z]", re.I),
    re.compile(r"[A-Za-z.]+[- ]based\s+(?:candidates|applicants|employees|only|position|role)", re.I),
    re.compile(r"\bwe (?:currently )?(?:hire|employ|have (?:entities|employees))\b[^.]{0,40}\b(?:in|from)\s+the following\b", re.I),
    # "Experience hiring in Korea, India or ASEAN" is a skill the candidate brings, not where they may live (ClickHouse
    # recruiter in Singapore showed "Eligibility unclear", Monday audit 30 Nov 2026)
    re.compile(r"(?<!experience )(?<!record of )(?<!background )(?<!history of )\b(?:hiring|recruiting) (?:in|from)\b", re.I),
    # "Flexible remote work from anywhere in the US" is a restriction to the US, not worldwide (Clera, 25 Nov 2026)
    re.compile(r"\banywhere\s+(?:in|within|across)\s+(?:the\s+)?(?:(?:contiguous|continental|mainland|entire|whole)\s+)?(?-i:[A-Z])", re.I),
    # "Fully remote in the United States." / "remote within Canada" (Clera card showed "not specified", 25 Nov 2026)
    re.compile(r"\b(?:fully\s+|100%\s+)?remote\s+(?:in|within|from|across)\s+(?:the\s+)?(?-i:[A-Z])", re.I),
]
TIMEZONE_RE = re.compile(
    r"\b(?:overlap(?:ping)? (?:with|of)|within|in the|aligned with|working hours (?:in|of)?|available during)\b[^.]{0,40}\b(?:time ?zones?|UTC|GMT|EST|PST|CST|MST|EDT|PDT|CET|IST)\b"
    r"|\b(?:UTC|GMT)\s*[+-]\s*\d{1,2}\b|\b(?:EST|PST|CST|CET|EET)\s+(?:hours|time ?zone)\b", re.I)
AUTH_RE = re.compile(r"\b(?:existing|current|valid|legal)\s+(?:right|authori[sz]ation|work (?:permit|authori[sz]ation))|(?:will not|do not|does not|unable to)\s+(?:provide )?(?:sponsor|visa)|no (?:visa )?sponsorship|must (?:already )?have the right to work|authori[sz]ed to work", re.I)
CONTRACTOR_RE = re.compile(r"\b(?:international |overseas |global )?(?:independent )?contractors?\b[^.]{0,60}\b(?:worldwide|any country|anywhere|around the world|globally|international)\b|\b(?:hire|engage)s? (?:contractors?|freelancers?)[^.]{0,30}\b(?:worldwide|anywhere|globally|in (?:many|most|any|over \d+) countries)\b", re.I)


US_CLEARANCE_RE = re.compile(
    r"\b(?:U\.?S\.?|United States)\s+(?:government\s+|federal\s+)?(?:security\s+)?clearance\b"
    r"|\b(?:must|need to|required to)\s+(?:be\s+)?(?:a\s+)?(?:U\.?S\.?|United States)\s+citizens?\b"
    r"|\b(?:U\.?S\.?|United States)\s+citizenship\s+(?:is\s+)?(?:required|needed|mandatory)\b", re.I)
OPTIONAL_REQ_RE = re.compile(r"\b(?:preferred|a plus|nice[- ]to[- ]have|bonus|ideally|desirable|advantage)\b", re.I)


OTHER_FUNCTION_RE = re.compile(r"\bfor\s+(?:(?:remote|all|our)\s+)?(technical|engineering|software|sales|marketing|product|design|legal|finance|clinical|medical)\s+(?:positions?|roles?|jobs?)\b", re.I)


def _label_for(places_countries, regions, worldwide, tz, home_countries=()):
    if worldwide:
        return "Worldwide"
    parts = []
    for r in regions:
        parts.append(r)
    explicit_countries = places_countries
    if explicit_countries:
        if len(explicit_countries) <= 4:
            parts.extend(explicit_countries)
        else:
            home = sorted(set(home_countries))
            if len(home) == 1:
                # "Canada - Remote (ON, AB, BC, or NS Only)": the country is not a fifth location beside its own provinces
                # (Instacart, Monday audit 14 Dec 2026)
                n = len([c for c in explicit_countries if c != home[0]]) or len(explicit_countries)
                return f"{n} locations in {home[0]}"

            parts.extend(explicit_countries[:3])
            return ", ".join(parts) + f" +{len(explicit_countries) - 3} more"
    if parts:
        if len(parts) == 1 and not regions:
            return f"{parts[0]} only"
        return ", ".join(parts) + (" only" if len(parts) == 1 else "")
    if tz:
        return "Time zone requirement"
    return "Eligibility unclear"


def _us_states_listed(g, text):
    """US states named in an exclusion tail, in full ("CA, CT, NJ" or "Hawaii")."""
    names = [p["raw"].title() for p in g.find_places(text) if p["kind"] == "state" and p["name"] == "United States"]
    codes = [c for c in re.findall(r"\b([A-Z]{2})\b(?=\s*(?:,|and\b|or\b|&|\.|$))", text) if c in g.us_abbr]
    if len(codes) >= 2:
        names += [g.abbr_to_state[c] for c in codes]
    out = []
    for n in names:
        if n not in out:
            out.append(n)
    return out


def assess_eligibility(title, location, description, remote_evidence=False, remote_feed=False, remote_hint=False):
    g = geo()
    loc = location or ""
    # "Remote-United-States" (Acquia) is "Remote - United States": hyphens that join words with no spaces hid the country and
    # the card said "Eligibility unclear" (Monday audit 21 Dec 2026)
    loc = re.sub(r"(?i)\bremote-(?=[A-Za-z])", "Remote - ", loc)
    loc = re.sub(r"(?<=[A-Za-z])-(?=[A-Z][a-z])", " ", loc)
    text = clean_text(description)
    sents = split_sentences(text)
    ev = []
    conflict = False
    notes = []

    loc_ww = bool(WORLDWIDE_LOC.search(loc)) and not re.search(r"\b(?:global|anywhere)\b[^,;]*\b(?:in|within|across)\s+(?:the\s+)?[A-Z]", loc)
    loc_places = g.find_places(loc, allow_state_abbr=True)
    remote_countries = set()
    for seg in re.split(r"[;|]|,(?=\s*remote)", loc, flags=re.I):
        if re.search(r"\bremote\b", seg, re.I):
            remote_countries.update(p["name"] for p in g.find_places(seg) if p["kind"] == "country")
    if remote_countries:  # the cities beside "Remote in <country>" are office options, not the only eligible places
        loc_places = [p for p in loc_places if not (p["kind"] in ("city", "state") and p["name"] in remote_countries)]
    loc_has_remote = bool(LOC_REMOTE.search(loc))
    if not loc_has_remote and remote_evidence and loc_places and all(p["kind"] in ("country", "region") for p in loc_places):
        loc_has_remote = True
    if not loc_has_remote and remote_hint and loc_places:
        loc_has_remote = True

    # "Boston or Remote" / "Remote or Austin, TX": a city or state beside a bare "Remote" option is an office choice, and
    # the remote option is open in that place's country. Without this the card said "Boston only" for a remote-first
    # company that hires across the US (AcuityMD, Monday audit 7 Dec 2026).
    if OR_REMOTE_RE.search(loc) and any(p["kind"] in ("city", "state") for p in loc_places):
        office_countries = {p["name"] for p in loc_places if p["kind"] in ("city", "state")}
        loc_places = [p for p in loc_places if p["kind"] not in ("city", "state")] + \
                     [{"kind": "country", "name": n, "raw": n} for n in sorted(office_countries)]
    # title suffixes like "- Canada" or "(UK)"
    title_places = []
    m = re.search(r"[-,(]\s*([A-Za-z .&/]+?)\s*\)?\s*$", title or "")
    if m:
        title_kinds = ("country", "region") if loc_places else ("country", "region", "state")
        title_places = [p for p in g.find_places(m.group(1)) if p["kind"] in title_kinds]

    desc_ww, desc_places, tz_hit = [], [], None
    excluded_places = []
    skip_next_applicants = False
    has_pay_ctx = bool(re.search(r"\b(?:salary|pay)\s+(?:range|information)|estimated pay|pay ranges?|compensation (?:range|band)|base (?:salary|pay)", text, re.I))
    for s in sents:
        # a pay-table heading such as "Canadian employees (any location):" is not worldwide wording (Mercury, 25 Nov 2026)
        if has_pay_ctx and re.search(r"\b(?:employees|candidates|hires|residents)\s*\((?:any|all)\s+locations?\)", s, re.I):
            continue
        # "For remote technical positions located in Canada, we are only able to hire individuals who reside in Ontario"
        # is about technical roles; a customer service role does not inherit it (Kin, Monday audit 21 Dec 2026)
        if skip_next_applicants and re.match(r"\s*(?:applicants|candidates)\b", s, re.I):
            skip_next_applicants = False
            continue
        skip_next_applicants = False
        mfn = OTHER_FUNCTION_RE.search(s)
        if mfn and mfn.group(1).lower() not in (title or "").lower():
            skip_next_applicants = True
            continue
        if WORLDWIDE_DESC.search(s) and APPLICANT_CONTEXT.search(s) and not ANYWHERE_IN_PLACE_RE.search(s):
            m = WORLDWIDE_DESC.search(s)
            if not _negated(s, m) and not WW_COMPANY_LEVEL_RE.search(s) and not re.search(r"\b(?:customers?|users?|clients?|offices?|products?|brands?|companies|markets?|colleagues)\b[^.]{0,30}(?:worldwide|around the world|globally)|(?:worldwide|around the world|globally)\b[^.]{0,30}\b(?:customers?|users?|clients?)", s, re.I):
                desc_ww.append(s)
        if PAY_SENT_RE.search(s) or PRESENCE_RE.search(s) or (has_pay_ctx and PAY_TIER_LINE_RE.match(s) and len(g.find_places(s)) >= 3):
            continue
        if BENEFIT_WORD_RE.search(s):
            s = BENEFIT_FOR_PLACE_RE.sub(" ", s)
        m_ex = EXCLUSION_RE.search(s)
        if m_ex and not NON_RESTRICTION_RE.search(s) and not AUTH_SENTENCE_RE.search(s) and re.search(r"\b(?:hire|hiring|employ|apply|applicants?|candidates?|work|available|eligible|sanction\w*|embargo\w*|countries)\b", s, re.I):
            tail = s[m_ex.start():]
            gone, kept = [], []
            for p in g.find_places(tail):
                if p["kind"] not in ("country", "region"):
                    continue
                before = tail[:tail.lower().find(p["raw"].lower())]
                # "unable to accept applicants from outside the US" means the US IS where applicants must be
                if re.search(r"\b(?:outside|other than|apart from|aside from|not (?:located|based|residing) in)\s+(?:of\s+)?(?:the\s+)?$", before, re.I):
                    kept.append(p)
                else:
                    gone.append(p["name"])
            for p in kept:
                desc_places.append((s, [p]))
            # "not eligible to be hired in San Francisco, CA, Oakland, CA, San Jose, CA": the state codes belong to cities,
            # so the cities are what is excluded, not the whole state (Twilio, Monday audit 14 Dec 2026)
            tail_cities = []
            for cm in re.finditer(r"((?:[A-Z][a-z]+\.?\s?)+),\s*[A-Z]{2}\b", tail):
                nm = cm.group(1).strip()
                if nm and not any(q["kind"] == "state" for q in g.find_places(nm)) and nm not in tail_cities:
                    tail_cities.append(nm)
            tail_for_states = re.sub(r"(?:[A-Z][a-z]+\.?\s?)+,\s*[A-Z]{2}\b", lambda mm: " " if mm.group(0).split(",")[0].strip() in tail_cities else mm.group(0), tail)
            gone += [c for c in tail_cities if c not in gone]
            gone += _us_states_listed(g, tail_for_states)
            if gone and len(excluded_places) < 12:
                excluded_places.extend(x for x in gone if x not in excluded_places)
            s = s[:m_ex.start()]  # what comes before the cue (for example "must be based in X") is still read as a restriction
            if not s.strip():
                continue
        # "Based in Singapore, with working knowledge of APJ talent markets beyond Japan": the markets the candidate
        # knows are not where they may live (ClickHouse, Monday audit 30 Nov 2026); only the rest of the sentence is read.
        s = SKILL_CLAUSE_RE.sub(" ", s)
        if any(rx.search(s) for rx in RESTRICTION_CUES) and not NON_RESTRICTION_RE.search(s) and not WW_COMPANY_LEVEL_RE.search(s):
            places = [p for p in g.find_places(s) if p["kind"] in ("country", "region", "state", "city")]
            if places:
                desc_places.append((s, places))
        if tz_hit is None and TIMEZONE_RE.search(s):
            tz_hit = s

    # The job's own location list against the body (27 Nov 2026): Airwallex listed "UK - Manchester; UK - Birmingham"
    # while the body said "This role is remote in the EMEA region", and the card showed EMEA; Fastly listed
    # "San Francisco, CA" and the body said North America. When the location list names specific places, does not
    # say remote, and the body names places outside them, the employer has said two different things: neither wins.
    # Not a conflict: a body that stays inside the listed places ("New York, NY" + "remote within the United States"),
    # or one that widens on purpose and so explains the list ("remote across the European Union, with a preference for
    # Prague" with location "Prague", Wrike; "candidates based in Canada or the United States" with "Toronto, ON").
    loc_conflict = None
    spec_loc = [p for p in loc_places if p["kind"] in ("country", "state", "city")]
    # The list's own text decides, not a remote flag from the system: Ajax Systems' Lever roles (flagged remote, listing
    # Manchester, London ...) took Ukraine, Turkey and Vietnam from "factories ... located in Ukraine" into the label.
    if spec_loc and desc_places and not LOC_REMOTE.search(loc) and not loc_ww and len(spec_loc) == len(loc_places):
        loc_countries = {p["name"] for p in spec_loc}
        loc_raw = {p["raw"].lower() for p in spec_loc}

        def _explains_list(sent, ps):
            # "Fully Remote (Latin America)" over a field listing ten Latin American countries is the same statement twice
            # (Pragmatike, Monday audit 21 Dec 2026)
            if len(spec_loc) >= 3 and all(q["kind"] == "country" for q in spec_loc) and \
                    any(p["kind"] == "region" and loc_countries <= set(g.regions[p["name"]]["members"]) for p in ps):
                return True
            return bool(WIDE_REGION_RE.search(sent)) or any(
                (p["kind"] == "country" and p["name"] in loc_countries) or (p["kind"] in ("city", "state") and p["raw"].lower() in loc_raw)
                for p in ps)
        loc_conflict = next((sent for sent, ps in desc_places
                             if not set(g.expand(ps)[0]) <= loc_countries and not _explains_list(sent, ps)), None)
    # A title that says worldwide against a list of countries: Tether posts "Senior Devops Engineer (100% Remote,
    # Worldwide)" once per country with one country each; "Spain only" would contradict the employer's own title.
    # "Global" in a title is the job's scope ("Senior Director of Global Tax"), not where applicants may live.
    if spec_loc and not loc_ww and TITLE_WORLDWIDE_RE.search(title or "") and not g.find_places(title or ""):
        loc_conflict = loc_conflict or title

    restricted_places = []
    restricted_from = []
    if loc_places and (loc_has_remote or not loc_ww) and not (desc_places and not loc_has_remote):
        restricted_places.extend(loc_places)
        restricted_from.append(("location field", loc))
    for s, places in desc_places:
        restricted_places.extend(places)
        restricted_from.append(("description", s))
    if not restricted_places and title_places:
        restricted_places.extend(title_places)
        restricted_from.append(("title", title))

    worldwide_from = []
    if loc_ww and not loc_places:
        worldwide_from.append(("location field", loc))
    elif loc_ww and loc_places and re.search(r"\b(anywhere|worldwide|global)\b", loc, re.I):
        worldwide_from.append(("location field", loc))
    for s in desc_ww[:2]:
        worldwide_from.append(("description", s))

    # A region named beside a country inside it does not widen who can apply: "remote, open to those based in Australia
    # ... the APAC region (Singapore or Australia)", "part of the Asia Pacific team, based in Japan", "must be based in the
    # Philippines. If you are based in another location within APAC, we aren't able to hire" all mean the named country.
    # Without this, each was labelled APAC and shown to ~40 countries (Concentric, CircleCI, Sprout Social; 26 Nov 2026).
    # Only a region from the description is dropped: one the employer lists as its own location option ("Remote -
    # European Union; United Kingdom", "Remote - Canada, Remote Americas", "Remote (APAC)") is a real opening (old-vs-new
    # comparison on 12,887 postings, 26 Nov 2026).
    # A region the posting widens to on purpose ("from anywhere in Europe", "any other location in Europe or the EU",
    # ElevenLabs and Azul in the same comparison) is kept too.
    # A required US security clearance or US citizenship means only people in the US can do the job, whatever region
    # the location field names ("Home Based - Americas", Canonical federal sales, 26 Nov 2026).
    # Read the whole text: the sentence splitter breaks "U.S. government" at "U.S." and loses the country.
    clearance = None
    for m in US_CLEARANCE_RE.finditer(text):
        clause = re.split(r"\n|(?<=[a-z])\.\s", text[m.start(): m.end() + 160], maxsplit=1)[0]
        before = text[max(0, m.start() - 60): m.start()]
        if not OPTIONAL_REQ_RE.search(clause) and not OPTIONAL_REQ_RE.search(before.split("\n")[-1]):
            clearance = text[max(0, m.start() - 20): m.end() + 100]
            break
    if clearance:
        us = [p for p in g.find_places("United States") if p["kind"] == "country"][:1]
        if us:
            restricted_places = us
            restricted_from = [("description", clearance)]
            worldwide_from = []
            notes.append("Needs a US government security clearance or US citizenship.")
    named_countries = {p["name"] for p in restricted_places if p["kind"] == "country"}
    keep_regions = {p["name"] for p in loc_places if p["kind"] == "region"}
    for s in sents:
        if WIDE_REGION_RE.search(s) and not re.search(r"\b(?:not|unable|aren't|can't|cannot|won't|isn't|no longer)\b", s, re.I):
            keep_regions.update(p["name"] for p in g.find_places(s) if p["kind"] == "region")
    if named_countries:
        restricted_places = [p for p in restricted_places
                             if not (p["kind"] == "region" and p["name"] not in keep_regions
                                     and named_countries & set(g.regions[p["name"]]["members"]))]

    # A company line ("We hire globally", "you can do your best work from anywhere") beside a job whose location field
    # and own requirements both name a place: Supabase "Remote, EMEA" with "Must haves ... Located in EU region" was
    # shown as "Eligibility unclear" (Monday audit 30 Nov 2026). Two specific statements that agree outrank the blurb,
    # and the narrower one (the description's, inside the field's) is what the reader sees.
    # countries and regions, plus a city-state (Singapore is a city in the lexicon: Linear APAC "Australia or Singapore")
    desc_only = [p for _, ps in desc_places for p in ps
                 if p["kind"] in ("country", "region") or p["raw"].strip().lower() == p["name"].lower()]
    if worldwide_from and desc_only and loc_has_remote and not clearance and not loc_ww and any(src == "location field" for src, _ in restricted_from):
        field_c = set(g.expand(loc_places)[0])
        desc_c = set(g.expand(desc_only)[0])
        if desc_c and desc_c <= field_c:
            # replace only when the description is narrower: a state-licensed role ("Texas" field, "located in the
            # United States" body, Lyra Health) keeps the field's state rather than widening to the whole country
            if desc_c < field_c:
                restricted_places = desc_only
            worldwide_from = []
    # "Reside in mainland China" leaves out Hong Kong, Macau and Taiwan even when the location list names them (RWS, 28 Dec 2026)
    if re.search(r"\bmainland\s+China\b", text, re.I):
        restricted_places = [p for p in restricted_places if p["name"] not in ("Hong Kong", "Macau", "Taiwan")
                             and p["raw"].strip().lower() not in ("hong kong", "macau", "macao", "taiwan")]
    countries, regions = g.expand(restricted_places)
    explicit = []
    for p in restricted_places:
        if p["kind"] in ("state", "city"):
            label_name = re.sub(r"\s+", " ", p["raw"]).strip()
            label_name = label_name.upper() if len(label_name) <= 3 else label_name.title()
            if p["kind"] == "city" and any(q["kind"] == "country" for q in restricted_places) and not any(q["kind"] == "country" and q["name"] == p["name"] for q in restricted_places):
                label_name += f" ({p['name']})"
        elif p["kind"] == "country":
            label_name = p["name"]
        else:
            continue
        if label_name not in explicit:
            explicit.append(label_name)

    etype = "unclear"
    confidence = "low"
    if loc_conflict and not clearance:
        conflict = True
        notes.append("The location field and the description disagree about where applicants can be; check the employer's wording.")
        ev.append({"signal": "location field", "text": _snip(loc), "effect": "restricted"})
        ev.append({"signal": "description", "text": _snip(loc_conflict), "effect": "restricted"})
    elif worldwide_from and restricted_places and remote_feed and loc_places:
        etype = "region" if (regions and not explicit) else "countries"
        confidence = "medium"
        notes.append("The listing text mentions worldwide wording, but the job feed's location field limits applicants; the feed's field is shown.")
        for src, t in restricted_from[:2]:
            ev.append({"signal": src, "text": _snip(t), "effect": "restricted"})
    elif (worldwide_from and restricted_places and any(src == "location field" for src, _ in restricted_from)
          and all(src == "description" and not ROLE_OR_APPLICANT_RE.search(t) for src, t in worldwide_from)):
        # "Canada; United States" in the location field vs "we hire globally" in the company blurb (Certa, Oyster,
        # Alan and others, 106 cards on 25 Nov 2026): the job's own location field is the specific statement.
        etype = "region" if (regions and not explicit) else "countries"
        confidence = "medium"
        for src, t in restricted_from[:2]:
            ev.append({"signal": src, "text": _snip(t), "effect": "restricted"})
    elif worldwide_from and restricted_places:
        conflict = True
        etype = "unclear"
        notes.append("The location field and the description disagree about where applicants can be; check the employer's wording.")
        for src, t in restricted_from[:2]:
            ev.append({"signal": src, "text": _snip(t), "effect": "restricted"})
        for src, t in worldwide_from[:2]:
            ev.append({"signal": src, "text": _snip(t), "effect": "worldwide"})
    elif worldwide_from:
        etype = "worldwide"
        confidence = "high" if any(src == "description" for src, _ in worldwide_from) and loc_ww else "medium"
        for src, t in worldwide_from[:2]:
            ev.append({"signal": src, "text": _snip(t), "effect": "worldwide"})
    elif restricted_places:
        etype = "region" if (regions and not explicit) else "countries"
        in_loc = any(src == "location field" for src, _ in restricted_from)
        in_desc = any(src == "description" for src, _ in restricted_from)
        confidence = "high" if (in_loc and in_desc) else ("medium" if (in_loc and loc_has_remote) or in_desc else "low")
        if in_loc and not loc_has_remote and not in_desc:
            confidence = "low"
            notes.append("The location field names a place but does not say the role is remote there; confirm whether applicants elsewhere are accepted.")
            etype = "unclear"
        for src, t in restricted_from[:3]:
            ev.append({"signal": src, "text": _snip(t), "effect": "restricted"})
    elif tz_hit:
        etype = "timezone"; confidence = "low"
        ev.append({"signal": "description", "text": _snip(tz_hit), "effect": "time zone"})

    if etype == "unclear" and not conflict and not notes:
        notes.append("The listing does not state where applicants must live or be authorised to work.")

    if excluded_places:
        notes.append("The posting says it cannot hire in: " + ", ".join(excluded_places[:6]) + (" and others." if len(excluded_places) > 6 else "."))
    authorization = bool(AUTH_RE.search(text))
    contractor = None
    m = CONTRACTOR_RE.search(text)
    if m:
        contractor = _snip(m.group(0), 160)
    if authorization:
        notes.append("Applicants may need existing work authorisation; check the posting.")

    label = _label_for(explicit, regions, etype == "worldwide", tz_hit if etype == "timezone" else None,
                       [c for c in countries]) if etype not in ("unclear",) else "Eligibility unclear"
    if etype == "region" and regions:
        label = ", ".join(regions)

    return {
        "type": etype,
        "label": label,
        "countries": countries if etype in ("countries", "region") else [],
        "regions": regions if etype in ("countries", "region") else [],
        "statedLocation": _snip(loc, 120) if loc else None,
        "authorizationRequired": authorization,
        "contractorNote": contractor,
        "confidence": confidence,
        "conflict": conflict,
        "notes": notes,
        "evidence": ev,
    }


# ── Experience level ──────────────────────────────────────────────────

LEADERSHIP_TITLE = re.compile(r"\b(head of|director|vp\b|vice president|chief|c[teo]o\b|president|general manager|managing)\b", re.I)
MANAGER_TITLE = re.compile(r"\b(manager|lead(?!\s+(?:gen\w*|nurtur\w*|qualif\w*|research\w*|sourc\w*|scor\w*|captur\w*))|supervisor|team lead)\b", re.I)
PEOPLE_MGMT = re.compile(r"\b(direct reports?|manage (?:a )?team|lead (?:a )?team|people manager|line manage\w*|managing (?:a )?team|supervis\w+ (?:a )?team|manage and mentor|build and lead)\b", re.I)
SENIOR_TITLE = re.compile(r"\b(senior|sr\.?|staff|principal|distinguished|expert|architect|fellow)\b", re.I)
JUNIOR_TITLE = re.compile(r"\b(junior|jr\.?|associate)\b", re.I)
ENTRY_TITLE = re.compile(r"\b(entry[- ]level|trainee|apprentice|graduate|new grad|early career|fresher|graduate (?:program|scheme))\b", re.I)
INTERN_TITLE = re.compile(r"\b(intern(?:ship)?|working student|werkstudent|co-?op|student (?:assistant|worker|position)|placement year|summer (?:analyst|associate))\b", re.I)
NO_EXP_RE = re.compile(r"\bno (?:prior |previous |formal )?(?:work )?experience (?:is )?(?:required|needed|necessary)\b|\bwill (?:train|provide training)\b|\bentry[- ]level\b|\bfull training (?:is )?provided\b|\bno experience\b", re.I)
YEARS_RE = re.compile(r"(\d{1,2})\s*(?:\+|plus)?\s*(?:-|to|–)?\s*(\d{1,2})?\s*\+?\s*(?:years?|yrs?)\b", re.I)
# "Mandatory requirements 8+ years in product management" is a requirement even though it never says "experience"
YEARS_REQUIRED_RE = re.compile(r"\b(?:mandatory|required|requirements?|minimum|qualifications?|must have|you have|you've)\b[^.]{0,60}?(\d{1,2})\s*\+\s*(?:years?|yrs?)\s+(?:in|of|as)\b", re.I)
YEARS_IN_ROLE_RE = re.compile(r"\d{1,2}\s*\+?\s*(?:(?:-|to|–)\s*\d{1,2}\s*\+?\s*)?(?:years?|yrs?)\s+(?:in|of)\s+(?:an?\s+)?[^.]{0,80}?\b(?:roles?|positions?)\b", re.I)
EQUIV_RE = re.compile(r"\b(?:or )?equivalent (?:practical |relevant |work |professional )?experience\b|\bor equivalent\b|\bin lieu of\b|\bequivalent combination\b", re.I)
DEGREE_RE = re.compile(r"\b(bachelor'?s?|master'?s?|phd|doctorate|associate'?s? degree|degree|diploma|certification|licen[sc]e[ds]?|registered nurse|\bRN\b|CPA|CFA|ACCA|\bCA\b|bar (?:admission|exam))\b", re.I)


# A worldwide line about the company ("we hire globally", "no borders or HQ") is not a statement about this role;
# one that names the role, candidates, applicants or "you" is, and stays a genuine conflict.
# "anywhere in Europe", "any other location in Europe", "remote across the European Union, with a preference for Prague",
# "ideally ... the UK or Western Europe", "will consider applicants from European countries": the region itself is the opening.
WIDE_REGION_RE = re.compile(r"\banywhere\s+(?:in|within|across)\b|\bany\s+(?:other\s+)?(?:location|country|countries|place|where)\s+(?:in|within|across)\b|\b(?:an|any\s+)?other\s+(?:[\w-]+\s+){0,2}(?:country|countries|location)\b|\bremote\s+(?:across|throughout)\b|\b(?:with\s+a\s+)?preference\s+for\b|\bpreferabl[ey]\b|\bideally\b|\b(?:consider|accept|welcome)s?\s+(?:applicants|candidates|applications)\s+(?:from|in|across)\b|\bcan\s+be\s+(?:based|located)\s+(?:anywhere\s+)?in\b", re.I)
ANYWHERE_IN_PLACE_RE = re.compile(r"\banywhere\s+(?:in|within|across)\s+(?:the\s+)?(?:(?:contiguous|continental|mainland|entire|whole)\s+)?(?-i:[A-Z])", re.I)
ROLE_OR_APPLICANT_RE = re.compile(r"\b(?:this|the)\s+(?:role|position|job|opening)\b|\bcandidates?\b|\bapplicants?\b|\byou(?:'re|r)?\b", re.I)
EXPLICIT_EARLY_RE = re.compile(r"\b(?:intern(?:ship)?|junior|jr\.?|entry[- ]level|graduate|new grad|trainee|apprentice(?:ship)?)\b", re.I)
TITLE_LEVEL_NUM_RE = re.compile(r"\b(?:II|III|IV)\b|\b(?:engineer|analyst|specialist|scientist|developer|associate|representative|consultant)\s+[2-5]\b|\bSDE[- ]?[2-5]\b", re.I)


FELLOW_TITLE_RE = re.compile(r"\bfellow(?:ship)?\b", re.I)
FELLOW_SENIOR_RE = re.compile(r"\b(?:senior|sr\.?|staff|principal|distinguished|chief|lead|head|director|research|technology|engineering)\b", re.I)
FELLOW_TEXT_RE = re.compile(r"\b(?:law students?|students?|recent graduates?|undergraduate|graduate students?|\d+[- ]weeks?)\b", re.I)


def assess_experience(title, description):
    t = title or ""
    text = clean_text(description)
    sents = split_sentences(text)
    years = None
    for s in sents:
        if "experience" in s.lower() or re.search(r"\byears?\b", s, re.I):
            if re.search(r"\b(preferred|nice to have|bonus|a plus|ideally|desirable)\b", s, re.I) and years is not None:
                continue
            m = YEARS_RE.search(s)
            if m:
                y = int(m.group(1))
                # "4+ years in a high-ownership, customer-facing ... role" asks for experience without saying the word;
                # skipping it let a later "1-2 years of marketing" set the level to junior (RevenueCat, audit 30 Nov 2026)
                if y <= 25 and (re.search(r"experience|exp\b|background|working|work", s, re.I)
                                or YEARS_IN_ROLE_RE.match(s, m.start())):
                    years = y if years is None else years
    years_required = None  # the heading and the figure can sit in different "sentences" of a bulleted list
    if years is None:
        mr = YEARS_REQUIRED_RE.search(text)
        if mr and int(mr.group(1)) <= 25:
            years_required = int(mr.group(1))
    no_exp = bool(NO_EXP_RE.search(text)) or bool(NO_EXP_RE.search(t))
    people_mgmt = bool(PEOPLE_MGMT.search(text))
    notes = []
    level = "unspecified"
    basis = None
    if INTERN_TITLE.search(t):
        level, basis = "internship", "title"
    elif FELLOW_TITLE_RE.search(t) and not FELLOW_SENIOR_RE.search(t) and FELLOW_TEXT_RE.search(text):
        # a 12-week legal fellowship for law students is not a senior role: the word "fellow" in the senior-title list is for
        # "Distinguished Fellow" and the like (Wikimedia Legal Fellow, Monday audit 28 Dec 2026)
        level, basis = "internship", "title (fellowship for students)"
    elif LEADERSHIP_TITLE.search(t) and not re.search(r"\b(?:sales|customer success|account|community|product|project|program|content|social media|marketing|office|case|payroll|finance|operations|support) manager\b", t, re.I):
        level, basis = "leadership", "title"
    elif MANAGER_TITLE.search(t) and people_mgmt:
        level, basis = "leadership", "title and description"
    elif ENTRY_TITLE.search(t):
        level, basis = "entry", "title"
    elif years is not None:
        level = "entry" if years == 0 else "junior" if years <= 2 else "mid" if years <= 5 else "senior"
        basis = f"{years}+ years stated"
    elif no_exp:
        level, basis = "entry", "description"
    elif SENIOR_TITLE.search(t):
        level, basis = "senior", "title"
    elif JUNIOR_TITLE.search(t):
        level, basis = "junior", "title"
    elif MANAGER_TITLE.search(t):
        level, basis = "mid", "title (individual-contributor manager)"
    # A years figure under a "Requirements" heading sets the level only where nothing stronger decided it: a title that says
    # senior or leadership keeps its level (Tether's "Technical Product Manager" asked 8+ years and was labelled mid)
    if years_required is not None and (level == "unspecified" or basis == "title (individual-contributor manager)"):
        years = years_required
        level = "entry" if years == 0 else "junior" if years <= 2 else "mid" if years <= 5 else "senior"
        basis = f"{years}+ years stated"
    # A title that says senior/lead/manager outranks a low years figure, which is often about one skill
    # ("2+ years of React") rather than the whole role. Titles that say junior/associate/entry/intern keep their level.
    if level in ("entry", "junior") and basis and "years" in basis or (level == "entry" and basis == "description"):
        if not (INTERN_TITLE.search(t) or ENTRY_TITLE.search(t) or JUNIOR_TITLE.search(t)):
            if SENIOR_TITLE.search(t):
                level, basis = "senior", "title (description asks for little experience)"
                notes.append("Title says senior; the years figure in the description was not used for the level.")
            elif MANAGER_TITLE.search(t):
                level, basis = "mid", "title (individual-contributor manager or lead)"
                notes.append("Title says manager or lead; the years figure in the description was not used for the level.")
    # "Analyst II", "Engineer 2", "SDE-2", "Senior Sales Associate", "Lead Tax Associate" are not early-career
    # (16 cards labelled junior or entry on 25 Nov 2026). An explicit junior/intern/entry/graduate word keeps the level,
    # and a range such as "Analyst I/II/III" still includes the first step.
    if level in ("entry", "junior") and not EXPLICIT_EARLY_RE.search(t) and not re.search(r"\bI\s*/\s*II\b", t):
        if TITLE_LEVEL_NUM_RE.search(t) or re.search(r"\b(?:senior|sr\.?|lead(?!\s+gen)|staff|principal)\b", t, re.I):
            level, basis = "mid", "title (level number or seniority word)"
            notes.append("The title shows a level above early career; the years figure was not used.")
    if years is not None and level in ("entry", "junior") and ENTRY_TITLE.search(t) is None and JUNIOR_TITLE.search(t) and years >= 3:
        level = "mid"; basis = f"{years}+ years stated"; notes.append("Title says junior or associate but the description asks for more experience.")
    if years is not None and SENIOR_TITLE.search(t) and level in ("junior", "entry"):
        notes.append("Title says senior but the description asks for little experience.")
    if no_exp and years not in (None, 0) and level != "entry":
        notes.append("The description mentions both 'no experience' and a years requirement.")
    degrees = sorted({d.group(1).lower() for d in DEGREE_RE.finditer(text)})[:4]
    return {
        "level": level,
        "basis": basis,
        "yearsMin": years if years is not None else (0 if no_exp else None),
        "equivalentExperienceAccepted": bool(EQUIV_RE.search(text)),
        "qualificationsMentioned": degrees,
        "notes": notes,
    }


# ── Employment type ───────────────────────────────────────────────────

def assess_employment_type(title, declared, description):
    blob = " ".join([title or "", declared or "", clean_text(description)[:1500]]).lower()
    out = []
    if re.search(r"\bintern(ship)?\b", blob):
        out.append("Internship")
    if re.search(r"\bfreelance|\bfreelancer\b", blob):
        out.append("Freelance")
    # "Permanent, full-time employee (this is not a contractor position)" is not a contract (Webflow, audit 30 Nov 2026)
    # "from outbound prospecting to signed contract", "negotiate pricing, terms and contracts" are sales duties, not the
    # kind of job (Ema Enterprise Account Executive, Monday audit 21 Dec 2026)
    # (only the description is cleaned: a declared "Contract" next to a title such as "Reviewer" must stay)
    desc_c = re.sub(r"\b(?:signed|signing|negotiat\w+|execut\w+|review\w*|draft\w*)\b[^.;]{0,60}?\bcontracts?\b|\bto\s+(?:a\s+)?contract\b|\bcontracts?\s+(?:terms|negotiations?|renewals?|value|signature|cycle)\b|\bcontract(?:ing)?\s+signing\b|\bnegotiation and contracting\b", " ", clean_text(description)[:1500].lower())
    blob_c = " ".join([title or "", declared or "", desc_c]).lower()
    if re.search(r"\bcontract(or)?\b|\bfixed[- ]term\b", re.sub(r"\b(?:not|never|no)\s+(?:an?\s+)?(?:independent\s+)?contract(?:or)?\b", " ", blob_c)):
        out.append("Contract")
    if re.search(r"\bpart[- ]time\b", blob):
        out.append("Part-time")
    if re.search(r"\btemporary\b|\bseasonal\b", blob):
        out.append("Temporary")
    # "2 years of full-time professional translation experience" describes the candidate, not the job (Lilt, 28 Dec 2026)
    blob_ft = re.sub(r"\bfull[- ]time\s+(?:[\w-]+\s+){0,3}experience\b", " ", blob)
    if re.search(r"\bfull[- ]time\b", blob_ft) or not out:
        out.insert(0, "Full-time")
    return list(dict.fromkeys(out))


# ── Category taxonomy (multi-label) ───────────────────────────────────

TAXONOMY = {
    "Administration & Operations": r"virtual assistant|administrative|admin\b|executive assistant|personal assistant|office (manager|coordinator|assistant)|data entry|clerk|receptionist|operations (coordinator|associate|analyst|specialist|manager)|project coordinator|scheduling|appointment|dispatcher|coordinator|back office|secretar",
    "Customer Service & Support": r"customer (service|support|success|care|experience|happiness|advocate)|support (specialist|agent|representative|associate|engineer|analyst)|call cent|contact cent|help ?desk|live chat|client (success|service|support)|technical support|service desk|care (advisor|agent)|customer representative|\bcsr\b|\bcx\b",
    "Sales": r"\bsales\b|business development|account (executive|manager)|\bsdr\b|\bbdr\b|appointment setter|lead generation|inside sales|revenue|account development|partnerships? (manager|associate)",
    "Marketing & Communications": r"marketing|\bseo\b|social media|email market|brand|communications|public relations|\bpr\b|growth|demand gen|campaign|community manager|influencer|content strateg",
    "Writing & Editing": r"writer|copywrit|editor|proofread|content (writer|creator|editor)|technical writ|journalist|blog|transcri|ghostwrit|documentation",
    "Design & Creative": r"design|\bux\b|\bui\b|graphic|illustrat|video edit|animator|motion|creative|photograph|videograph",
    "Finance & Accounting": r"account(ant|ing| payable| receivable)|bookkeep|financ|payroll|billing|treasury|audit|\btax\b|\bfp&a\b|controller|accounts (payable|receivable)|credit (analyst|control)|collections|invoice|revenue (accountant|accounting)",
    "Business & Analysis": r"business analyst|management consult|strategy|business operations|operations analyst|process (analyst|improvement)|project manager|program manager|product owner|chief of staff",
    "Data & Analytics": r"data (analyst|scientist|engineer|annotator|labeler|labeller|specialist|quality)|analytics|business intelligence|\bbi\b|machine learning|\bml\b|\bai (trainer|tutor|specialist|data)|annotat|statistic",
    "Software & Engineering": r"software|developer|engineer(?!.*support)|frontend|front-end|backend|back-end|full[- ]?stack|devops|\bsre\b|\bqa\b|quality assurance|test (engineer|automation)|mobile (developer|engineer)|programmer|platform engineer|web developer",
    "IT & Security": r"\bit (support|technician|administrator|specialist|analyst)|help desk|systems? administrator|sysadmin|network|cyber|security (analyst|engineer|specialist)|infosec|cloud|infrastructure|soc analyst",
    "Product & Project": r"product (manager|owner|analyst|designer)|project manager|program manager|scrum|delivery manager|agile",
    "Healthcare & Life Sciences": r"health|medical|clinical|nurse|nursing|therap|physician|doctor|pharma|biotech|patient|telehealth|coding specialist|billing and coding|care coordinator|dental|psycholog|counsel|laborator|\brn\b|\bnp\b|\bpa-c\b",
    "Education & Language": r"teacher|tutor|instructor|educator|teaching|curriculum|instructional design|academic|e-?learning|lecturer|professor|language (teacher|coach|instructor)|\besl\b|\btefl\b|training (specialist|coordinator)|learning (designer|experience)",
    "Human Resources & Recruiting": r"recruit|talent (acquisition|sourc|partner)|\bhr\b|human resources|people (ops|operations|partner|team)|onboarding specialist|hris|compensation|benefits (specialist|admin)|sourcer",
    "Legal & Compliance": r"legal|paralegal|attorney|lawyer|counsel\b|compliance|\baml\b|\bkyc\b|regulatory|contracts? (manager|specialist|administrator)|privacy|risk (analyst|manager)|fraud",
    "Translation & Interpretation": r"translat|interpret|linguist|localiz|subtitl|language specialist|bilingual",
    "Research": r"research(er)?\b|insight|user research|market research|policy analyst|scientist",
    "Supply Chain & Procurement": r"procurement|purchasing|supply chain|logistics|sourcing (specialist|manager)|buyer|vendor management|inventory|fulfil",
    "Trust, Safety & Moderation": r"moderat|trust (&|and) safety|content review|community (safety|support)|policy enforcement|abuse|investigations? analyst",
}
_TAX_RE = {k: re.compile(v, re.I) for k, v in TAXONOMY.items()}
_TAX_ORDER = list(TAXONOMY)


def assess_categories(title, description):
    t = title or ""
    desc = clean_text(description)[:900]
    scores = {}
    for cat, rx in _TAX_RE.items():
        s = 0
        s += 4 * len(rx.findall(t))
        s += min(2, len(rx.findall(desc))) * 0.6
        if s:
            scores[cat] = s
    if not scores:
        return "Other", ["Other"]
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], _TAX_ORDER.index(kv[0])))
    primary = ranked[0][0]
    cats = [c for c, s in ranked if s >= 3.0 or c == primary][:3]
    return primary, cats


# ── Quality / safety flags ────────────────────────────────────────────

COMMISSION_ONLY_RE = re.compile(r"\b(?:commission|performance)[- ]only\b|\b100% commission\b|\bstraight commission\b|\bno (?:base|fixed|guaranteed) (?:salary|pay|wage)\b|\bunpaid (?:trial|training|test)\b", re.I)
APPLICANT_FEE_RE = re.compile(
    r"\b(?:registration|application|processing|training|starter kit|onboarding|background check|equipment|admin)\s+fee\b"
    r"|\byou (?:will )?(?:need|have|must) to (?:pay|purchase|buy|invest|deposit)\b|\bpurchase (?:your own )?(?:equipment|kit|laptop|software)\b"
    r"|\bdeposit (?:is )?required\b|\b(?:send|wire|transfer) (?:us )?(?:money|funds)\b|\bcashier'?s? check\b|\bcheck to deposit\b|\bpay (?:a |an )?(?:small )?(?:fee|deposit)\b", re.I)
SCAM_CONTACT_RE = re.compile(r"\b(?:interview|apply|contact|hiring manager)\b[^.]{0,50}\b(?:telegram|whatsapp|signal|hangouts)\b|\b(?:telegram|whatsapp)\b[^.]{0,50}\b(?:interview|hiring|apply)\b|\b@(?:gmail|yahoo|outlook|hotmail)\.com\b", re.I)
UNREALISTIC_PAY_RE = re.compile(r"\bearn (?:up to )?\$?\d{3,}\s*(?:/|per|a)\s*(?:day|hour)\b.{0,40}\bno experience\b|\bget paid (?:daily|instantly)\b", re.I)


def assess_quality(title, description):
    text = clean_text(description) + " " + (title or "")
    flags, reason, exclude = [], None, False
    if COMMISSION_ONLY_RE.search(text):
        flags.append("commission_only_or_unpaid"); exclude = True; reason = "commission-only or unpaid work"
    if APPLICANT_FEE_RE.search(text):
        flags.append("applicant_fee"); exclude = True; reason = "asks applicants to pay or send money"
    if SCAM_CONTACT_RE.search(text):
        flags.append("suspicious_contact")
    if UNREALISTIC_PAY_RE.search(text):
        flags.append("unrealistic_pay_claim")
    return {"flags": flags, "exclude": exclude, "reason": reason, "review": bool(flags) and not exclude}


# ── Public API ────────────────────────────────────────────────────────

def classify_listing(title, location="", description="", hint=None, declared_type=None, remote_feed=False):
    work = assess_work_arrangement(title, location, description, hint=hint, remote_feed=remote_feed)
    elig = assess_eligibility(title, location, description,
                              remote_evidence=work["arrangement"] in (FULLY_REMOTE, REMOTE_UNCLEAR),
                              remote_feed=remote_feed,
                              remote_hint=_hint_value(hint) == "remote")
    if (work["arrangement"] == REMOTE_UNCLEAR and not remote_feed and elig["type"] in ("countries", "region")
            and elig["evidence"] and all(e["signal"] in ("location field", "title") for e in elig["evidence"])):
        elig["notes"].append(f"The location field lists {elig['statedLocation']}, but the listing does not confirm the role is remote there.")
        elig.update({"type": "unclear", "label": "Eligibility unclear", "countries": [], "regions": [], "confidence": "low"})
    exp = assess_experience(title, description)
    primary, cats = assess_categories(title, description)
    quality = assess_quality(title, description)
    etypes = assess_employment_type(title, declared_type, description)

    arrangement = work["arrangement"]
    if arrangement in (FULLY_REMOTE,) and elig["type"] in ("countries", "region", "timezone"):
        arrangement = REMOTE_RESTRICTED
    elif arrangement == REMOTE_UNCLEAR and elig["type"] in ("countries", "region") and work["confidence"] != "low":
        arrangement = REMOTE_UNCLEAR

    confidence = work["confidence"]
    unresolved = list(work["unresolved"]) + list(elig["notes"] if elig["type"] == "unclear" else [])
    if elig["conflict"]:
        unresolved.append("Eligibility wording conflicts inside the listing.")

    return {
        "workArrangement": arrangement,
        "officeAttendance": work["attendance"],
        "eligibility": elig,
        "evidence": work["evidence"][:6],
        "confidence": confidence,
        "unresolvedQuestions": list(dict.fromkeys(unresolved)),
        "conflict": work["conflict"],
        "flags": work["flags"],
        "experience": exp,
        "primaryCategory": primary,
        "categories": cats,
        "employmentTypes": etypes,
        "quality": quality,
        "scores": work["scores"],
    }


def feed_decision(result):
    """Return (decision, reason): decision is 'publish', 'review' or 'exclude'."""
    q = result["quality"]
    if q["exclude"]:
        return "exclude", q["reason"]
    arr = result["workArrangement"]
    if result["conflict"]:
        return "review", "contradictory remote/office information"
    if arr == HYBRID:
        return "exclude", "hybrid: office attendance required"
    if arr == ON_SITE:
        return "exclude", "on-site or no evidence of remote work"
    if q["review"]:
        return "review", "suspicious wording: " + ", ".join(q["flags"])
    return "publish", arr
