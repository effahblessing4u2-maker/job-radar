#!/usr/bin/env python3
"""Daily company sweep: checks every company careers page in data/companies.csv (about 32,000 boards on
12 applicant tracking systems) and keeps only new, fitting, remote roles that Blessing can apply for.

Rules applied to every role (his four checks, adjusted to his situation):
 1. Where he can work from: label each role Worldwide / Africa-Ghana / UK-Europe-EMEA / Remote (region not stated).
    Roles locked to another country or region are dropped, except at VA staffing agencies, where he applies anyway.
    On-site and hybrid roles are dropped.
 2. Date and level: posted within MAX_AGE_DAYS; senior, lead, director, head-of and VP titles are dropped.
 3. Pay and hours: pay is recorded when the system publishes it.
 4. Apply on the company's own site: every link is the company's own careers page.

Results go to data/company_roles.csv (full detail) and data/jobs.csv (the feed his scheduled tasks read).
Standard library only. Runs once a day on GitHub Actions.
"""
import csv, json, os, re, sys, threading, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from xml.etree import ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scan import INCLUDE, EXCLUDE, norm, parse_dt, github_issue, telegram  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMPANIES = os.path.join(ROOT, "data", "companies.csv")
PROBE_NAMES = os.path.join(ROOT, "data", "probe_names.txt")
STATE = os.path.join(ROOT, "state", "sweep.json")
RADAR_STATE = os.path.join(ROOT, "state", "seen.json")
OUT_FULL = os.path.join(ROOT, "data", "company_roles.csv")
OUT_FEED = os.path.join(ROOT, "data", "jobs.csv")
UA = "Mozilla/5.0 (JobRadar personal job alert; one daily pass)"
NOW = datetime.now(timezone.utc)
MAX_AGE_DAYS = 21          # rule 2: skip anything more than three weeks old
FIRST_RUN_AGE_DAYS = 7     # first run: only report the last week, seed the rest silently
TIME_BUDGET = 140 * 60     # stop starting new requests after this many seconds
START = time.time()

# per-system parallel limits (polite: these are free public endpoints)
LIMITS = {"greenhouse": 10, "lever": 6, "ashby": 8, "workable": 3, "smartrecruiters": 6, "recruitee": 8,
          "personio": 3, "teamtailor": 6, "bamboohr": 10, "breezy": 6, "pinpoint": 4, "rippling": 6}
SEMS = {k: threading.Semaphore(v) for k, v in LIMITS.items()}
PAUSE = {"workable": 0.4, "personio": 0.3}

SENIOR = re.compile(r"\bsenior\b|\bsr\.?\b|\blead\b|principal|director|head of|vice president|\bvp\b|\bsvp\b|\bevp\b"
                    r"|chief (?!of staff)|\bstaff (engineer|accountant)|\bpartner\b|\bintern(ship)?\b|\bstudent\b", re.I)
WORLD = re.compile(r"worldwide|anywhere|global|international|all countries|any (country|location)|world\b|everywhere"
                   r"|fully distributed|location independent|\bremote\s*\(?\s*(any|all)\b", re.I)
AFRICA = re.compile(r"(?<!south )africa|ghana|accra|\bwat\b", re.I)
EMEA_UK = re.compile(r"\bemea\b|europe|\beu\b|united kingdom|\buk\b|great britain|england|\bgmt\b|\bcet\b|\butc\s*[+-]?\s*[0-2]\b"
                     r"|\bbst\b|western europe", re.I)
REMOTE = re.compile(r"remote|anywhere|worldwide|distributed|work from home|\bwfh\b|virtual|telecommut|home.?based", re.I)
USONLY = re.compile(r"\busa?\b|united states|u\.s\.|america|canada|\bcst\b|\best\b|\bpst\b|\bmst\b", re.I)
HYBRID = re.compile(r"hybrid|on.?site|in.?office|office.?based", re.I)
AGENCY = re.compile(r"assist|virtual|\bva\b|\bvas\b|outsourc|delegat|\bbpo\b|offshore|nearshore|remote (team|staff)|concierge", re.I)
FILLER = re.compile(r"remote|fully|100%|work from home|wfh|virtual|telecommute|home.?based|first|friendly|only|position|role"
                    r"|job|based|location|flexible|team|distributed|[^a-z]", re.I)


def get(url, as_json=True, timeout=40):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json, application/xml, */*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read().decode("utf-8", "replace")
            return json.loads(body) if as_json else body
        except urllib.error.HTTPError as e:
            if e.code in (429, 502, 503, 504) and attempt < 2:
                time.sleep(int(e.headers.get("Retry-After") or 0) or (8 if attempt == 0 else 25))
                continue
            raise
        except (TimeoutError, urllib.error.URLError, ConnectionError):
            if attempt < 2:
                time.sleep(5)
                continue
            raise


def j(title, location, url, posted=None, remote=None, pay=""):
    return {"title": (title or "").strip(), "location": (location or "").strip(), "url": url, "posted": posted,
            "remote": remote, "pay": pay or ""}


# ------------------------------------------------------------------ fetchers, one per system
def f_greenhouse(s):
    for x in get(f"https://boards-api.greenhouse.io/v1/boards/{s}/jobs").get("jobs", []):
        yield j(x.get("title"), (x.get("location") or {}).get("name"), x.get("absolute_url"),
                parse_dt(x.get("first_published") or x.get("updated_at")))


def f_lever(s):
    for x in get(f"https://api.lever.co/v0/postings/{s}?mode=json"):
        c = x.get("categories") or {}
        locs = c.get("allLocations") or [c.get("location")]
        sr = x.get("salaryRange") or {}
        pay = f"{sr.get('currency', '')} {sr.get('min')}-{sr.get('max')} {sr.get('interval', '')}".strip() if sr.get("min") else ""
        wt = (x.get("workplaceType") or "").lower()
        yield j(x.get("text"), "; ".join(l for l in locs if l), x.get("hostedUrl"), parse_dt(x.get("createdAt")),
                True if wt == "remote" else (False if wt in ("onsite", "on-site", "hybrid") else None), pay)


def f_ashby(s):
    for x in get(f"https://api.ashbyhq.com/posting-api/job-board/{s}?includeCompensation=true").get("jobs", []):
        if x.get("isListed") is False:
            continue
        locs = [x.get("location") or ""] + [(l or {}).get("location", "") for l in x.get("secondaryLocations") or []]
        wt = (x.get("workplaceType") or "").lower()
        rem = x.get("isRemote")
        if wt in ("onsite", "hybrid"):
            rem = False
        yield j(x.get("title"), "; ".join(l for l in locs if l), x.get("jobUrl"), parse_dt(x.get("publishedAt")), rem,
                ((x.get("compensation") or {}).get("compensationTierSummary") or ""))


def f_workable(s):
    d = get(f"https://apply.workable.com/api/v1/widget/accounts/{s}")
    for x in d.get("jobs", []):
        locs = x.get("locations") or [{"country": x.get("country"), "city": x.get("city")}]
        loc = "; ".join(sorted({", ".join(v for v in ((l or {}).get("city"), (l or {}).get("country")) if v) for l in locs}))
        code = x.get("shortcode")
        url = x.get("url") or x.get("shortlink") or (f"https://apply.workable.com/{s}/j/{code}/" if code else None)
        rem = True if x.get("telecommuting") or x.get("remote") else None
        if (x.get("workplace") or "").lower() in ("on_site", "onsite", "hybrid"):
            rem = False
        yield j(x.get("title"), loc, url, parse_dt(x.get("published_on") or x.get("created_at")), rem)


def f_smartrecruiters(s):
    for x in get(f"https://api.smartrecruiters.com/v1/companies/{s}/postings?limit=100").get("content", []):
        l = x.get("location") or {}
        loc = ", ".join(v for v in (l.get("city"), l.get("region"), l.get("country")) if v)
        rem = True if l.get("remote") else (False if l.get("hybrid") else None)
        if rem and loc and not REMOTE.search(loc) and (l.get("city") or "").strip():
            rem = None  # flag set on a city-based role: not trusted
        yield j(x.get("name"), loc, f"https://jobs.smartrecruiters.com/{s}/{x.get('id')}", parse_dt(x.get("releasedDate")), rem)


def f_recruitee(s):
    for x in get(f"https://{s}.recruitee.com/api/offers/").get("offers", []):
        loc = x.get("location") or ", ".join(v for v in (x.get("city"), x.get("country")) if v)
        rem = True if x.get("remote") else (False if x.get("hybrid") or x.get("on_site") else None)
        sal = x.get("salary") or {}
        pay = f"{sal.get('currency', '')} {sal.get('min')}-{sal.get('max')} {sal.get('period', '')}".strip() if isinstance(sal, dict) and sal.get("min") else ""
        yield j(x.get("title"), loc, x.get("careers_url") or x.get("url"), parse_dt(x.get("published_at") or x.get("created_at")), rem, pay)


def f_personio(s):
    root = ET.fromstring(get(f"https://{s}.jobs.personio.de/xml", as_json=False))
    for p in root.iter("position"):
        pid = p.findtext("id")
        offices = "; ".join(o.text or "" for o in p.iter("office")) or (p.findtext("office") or "")
        yield j(p.findtext("name"), offices, f"https://{s}.jobs.personio.de/job/{pid}", parse_dt(p.findtext("createdAt")))


def f_teamtailor(s):
    root = ET.fromstring(get(f"https://{s}.teamtailor.com/jobs.rss", as_json=False))
    for it in root.iter("item"):
        extra = " ".join((e.text or "") for e in it if e.tag not in ("title", "description", "link", "guid", "pubDate"))
        rs = " ".join((e.text or "") for e in it if "remote" in e.tag.lower())
        rem = True if re.search(r"fully|remote", rs, re.I) and not re.search(r"none|hybrid", rs, re.I) else None
        yield j(it.findtext("title"), extra, (it.findtext("link") or "").split("?")[0], parse_dt(it.findtext("pubDate")), rem)


def f_bamboohr(s):
    d = get(f"https://{s}.bamboohr.com/careers/list")
    for x in d.get("result", []) if isinstance(d, dict) else []:
        l = x.get("location") or {}
        loc = ", ".join(v for v in (l.get("city"), l.get("state"), l.get("country")) if v) if isinstance(l, dict) else str(l)
        rem = True if x.get("isRemote") or str(x.get("locationType")) == "1" else None
        yield j(x.get("jobOpeningName"), loc, f"https://{s}.bamboohr.com/careers/{x.get('id')}", None, rem)


def f_breezy(s):
    for x in get(f"https://{s}.breezy.hr/json"):
        l = x.get("location") or {}
        rem = True if l.get("is_remote") else None
        loc = l.get("name") or ((l.get("country") or {}).get("name") if isinstance(l.get("country"), dict) else "")
        yield j(x.get("name"), loc, x.get("url"), parse_dt(x.get("published_date")), rem)


def f_pinpoint(s):
    for x in get(f"https://{s}.pinpointhq.com/postings.json").get("data", []):
        l = x.get("location") or {}
        wt = (x.get("workplace_type") or "").lower()
        yield j(x.get("title"), l.get("name") if isinstance(l, dict) else str(l), x.get("url"), parse_dt(x.get("created_at")),
                True if wt == "remote" else (False if wt in ("onsite", "hybrid") else None))


def f_rippling(s):
    d = get(f"https://api.rippling.com/platform/api/ats/v1/board/{s}/jobs")
    for x in d if isinstance(d, list) else d.get("items", []) if isinstance(d, dict) else []:
        wl = x.get("workLocation") or x.get("workLocations") or {}
        loc = wl.get("label") if isinstance(wl, dict) else "; ".join(str((w or {}).get("label", w)) for w in wl)
        yield j(x.get("name") or x.get("title"), loc, x.get("url") or f"https://ats.rippling.com/{s}/jobs/{x.get('uuid')}", None)


FETCH = {"greenhouse": f_greenhouse, "lever": f_lever, "ashby": f_ashby, "workable": f_workable,
         "smartrecruiters": f_smartrecruiters, "recruitee": f_recruitee, "personio": f_personio, "teamtailor": f_teamtailor,
         "bamboohr": f_bamboohr, "breezy": f_breezy, "pinpoint": f_pinpoint, "rippling": f_rippling}


# ------------------------------------------------------------------ rules
def eligibility(title, location, remote, agency):
    """Rule 1. Returns a label, or None to drop the role. Region words are read from the location only."""
    loc = location or ""
    if remote is False or HYBRID.search(loc) or HYBRID.search(title):
        return None
    if not (remote or REMOTE.search(loc) or REMOTE.search(title)):
        return None  # no sign it is remote: treat as on-site
    if WORLD.search(loc) and not USONLY.search(loc):
        return "Worldwide"
    if AFRICA.search(loc):
        return "Africa/Ghana"
    if EMEA_UK.search(loc):
        return "UK/Europe/EMEA"
    leftover = FILLER.sub("", loc)
    if len(leftover) >= 2:  # names a specific country, state or city that is not his region
        return "Agency (region listed, apply anyway)" if agency else None
    return "Remote (region not stated: check)"


LANG = re.compile(r"russian|polish|swedish|norwegian|danish|finnish|turkish|hebrew|greek|czech|hungarian|romanian|vietnamese"
                  r"|\bthai\b|indonesian|bahasa|malay|hindi|urdu|farsi|persian|ukrainian|slovak|bulgarian|croatian|serbian"
                  r"|estonian|latvian|lithuanian|swahili|\bdach\b|nordic|francophone|hispanic|multilingual", re.I)


NOT_HIM = re.compile(r"(?<!office )(?<!community )manager|clinical|clinician|\blpn\b|\blcsw\b|\bmedical assistant\b|nurse|pharm"
                     r"|payroll|benefits|credential|procore|workday|\bepic\b|salesforce admin|system(s)? admin|platform admin"
                     r"|technical|tier ?[23]|\bit\b|finance|financial|accounting|trader|underwrit|insurance agent|licensed"
                     r"|warehouse|driver|technician|mechanic|\bcook\b|chef|caregiver|care assistant|teacher|tutor|security"
                     r"|engineer|analyst|scientist|\bqa\b|quality assurance|counsel|legal assistant.*(attorney|bar)", re.I)


def level_ok(title):
    return not SENIOR.search(title) and not LANG.search(title) and not NOT_HIM.search(title)


# ------------------------------------------------------------------ probing names with no known careers page
def slug_variants(name):
    base = re.sub(r"\(.*?\)|\b(inc|llc|ltd|limited|co|corp|gmbh)\b\.?", "", name.lower())
    a = re.sub(r"[^a-z0-9]", "", base)
    b = re.sub(r"[^a-z0-9]+", "-", base).strip("-")
    return [v for v in dict.fromkeys([a, b]) if len(v) >= 3]


def probe(name):
    found = []
    for s in slug_variants(name):
        for ats, url in (("greenhouse", f"https://boards-api.greenhouse.io/v1/boards/{s}/jobs"),
                         ("lever", f"https://api.lever.co/v0/postings/{s}?mode=json"),
                         ("ashby", f"https://api.ashbyhq.com/posting-api/job-board/{s}"),
                         ("workable", f"https://apply.workable.com/api/v1/widget/accounts/{s}")):
            try:
                with SEMS[ats]:
                    d = get(url, timeout=15)
                    time.sleep(PAUSE.get(ats, 0))
                jobs = d if isinstance(d, list) else d.get("jobs", [])
                if jobs:
                    found.append([ats, s])
            except Exception:  # noqa: BLE001
                pass
    return name, found


# ------------------------------------------------------------------ main
def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def check_board(ats, slug, name, agency):
    if time.time() - START > TIME_BUDGET:
        return ats, slug, name, agency, None, "skipped: time budget"
    try:
        with SEMS[ats]:
            out = list(FETCH[ats](slug))
            time.sleep(PAUSE.get(ats, 0))
        return ats, slug, name, agency, out, None
    except urllib.error.HTTPError as e:
        return ats, slug, name, agency, None, f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        return ats, slug, name, agency, None, type(e).__name__


def main():
    st = load_json(STATE, {"seen": {}, "probed": {}, "dead": {}})
    first_run = not st["seen"]
    radar_keys = set(load_json(RADAR_STATE, {}).get("keys", {}).keys())

    boards = []
    with open(COMPANIES) as f:
        for r in csv.DictReader(f):
            boards.append((r["ats"], r["slug"], r["name"], r["source"] == "tracker" or bool(AGENCY.search(r["name"] or ""))))

    # probe tracker companies that have no known careers system (once, results cached)
    try:
        names = [n.strip() for n in open(PROBE_NAMES) if n.strip() and n.strip() not in st["probed"]]
    except FileNotFoundError:
        names = []
    if names:
        with ThreadPoolExecutor(24) as ex:
            for name, found in ex.map(probe, names):
                st["probed"][name] = found
    have = {(a, s.lower()) for a, s, _, _ in boards}
    for name, found in st["probed"].items():
        for ats, s in found:
            if (ats, s.lower()) not in have:
                boards.append((ats, s, name, True))
                have.add((ats, s.lower()))

    # skip boards that failed (404) on 3 runs in a row
    dead = st.get("dead", {})
    boards = [b for b in boards if dead.get(f"{b[0]}:{b[1]}", 0) < 3]

    seen = st["seen"]
    boards_ok = set(st.get("boards_ok", []))
    new, stats, errors = [], {"boards": len(boards), "ok": 0, "failed": 0, "jobs_read": 0}, {}
    stamp = NOW.strftime("%Y-%m-%d %H:%M")
    pools = {a: ThreadPoolExecutor(LIMITS[a]) for a in LIMITS}
    if True:
        futs = [pools[b[0]].submit(check_board, *b) for b in boards if b[0] in pools]
        for fu in as_completed(futs):
            ats, slug, name, agency, jobs, err = fu.result()
            key_b = f"{ats}:{slug}"
            if err:
                stats["failed"] += 1
                ek = f"{ats} {err}"
                errors[ek] = errors.get(ek, 0) + 1
                if err.startswith("HTTP 404") or err.startswith("HTTP 410"):
                    dead[key_b] = dead.get(key_b, 0) + 1
                continue
            dead.pop(key_b, None)
            new_board = key_b not in boards_ok
            boards_ok.add(key_b)
            stats["ok"] += 1
            stats["jobs_read"] += len(jobs)
            for x in jobs:
                t = x["title"]
                if not t or not x["url"] or not INCLUDE.search(t) or EXCLUDE.search(t) or not level_ok(t):
                    continue
                elig = eligibility(t, x["location"], x["remote"], agency)
                if not elig:
                    continue
                k = f"{ats}:{slug}:{x['url']}"
                ck = norm(name) + "|" + norm(t)
                if k in seen:
                    continue
                seen[k] = time.time()
                posted = x["posted"]
                age = (NOW - posted).days if posted else None
                if age is not None and age > MAX_AGE_DAYS:
                    continue
                if (first_run or new_board) and (age is None or age > FIRST_RUN_AGE_DAYS):
                    continue
                if ck in radar_keys:
                    continue  # the 30-minute radar already reported it
                new.append({"found": stamp, "posted": posted.strftime("%Y-%m-%d") if posted else "not shown",
                            "eligibility": elig, "title": t, "company": name, "location": x["location"] or "Remote",
                            "pay": x["pay"], "ats": ats, "url": x["url"], "agency": agency})

    for pl in pools.values():
        pl.shutdown(wait=False)
    cutoff = time.time() - 60 * 86400
    st["seen"] = {k: v for k, v in seen.items() if v > cutoff}
    st["dead"] = dead
    st["boards_ok"] = sorted(boards_ok)
    st["last_run"] = {"utc": stamp, **stats, "new": len(new), "errors_by_system": errors,
                      "seconds": int(time.time() - START)}
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w") as f:
        json.dump(st, f)

    order = {"Worldwide": 0, "Africa/Ghana": 1, "UK/Europe/EMEA": 2, "Agency (region listed, apply anyway)": 3,
             "Remote (region not stated: check)": 4}
    new.sort(key=lambda r: (order.get(r["eligibility"], 9), r["posted"] == "not shown", r["posted"]), reverse=False)
    new.sort(key=lambda r: order.get(r["eligibility"], 9))

    if new:
        fresh = not os.path.exists(OUT_FULL)
        with open(OUT_FULL, "a", newline="") as f:
            w = csv.writer(f)
            if fresh:
                w.writerow(["found_utc", "posted", "eligibility", "title", "company", "location", "pay", "system", "url"])
            for r in new:
                w.writerow([r["found"], r["posted"], r["eligibility"], r["title"], r["company"], r["location"], r["pay"],
                            r["ats"], r["url"]])
        fresh = not os.path.exists(OUT_FEED)
        with open(OUT_FEED, "a", newline="") as f:
            w = csv.writer(f)
            if fresh:
                w.writerow(["found_utc", "posted", "source", "title", "company", "location", "url"])
            for r in new:
                w.writerow([r["found"], "" if r["posted"] == "not shown" else r["posted"], f"Company sweep/{r['ats']}",
                            r["title"], r["company"], f"[{r['eligibility']}] {r['location']}"
                            + (f" | pay {r['pay']}" if r["pay"] else ""), r["url"]])

    print(json.dumps(st["last_run"], indent=1))
    if new:
        lines = [f"Daily company sweep: {len(new)} new role(s) from {stats['ok']:,} company careers pages, {stamp} UTC"]
        cur = None
        for r in new[:80]:
            if r["eligibility"] != cur:
                cur = r["eligibility"]
                lines.append(f"\n### {cur}")
            lines.append(f"- **{r['title']}** | {r['company']} | {r['location']} | posted {r['posted']}"
                         + (f" | {r['pay']}" if r["pay"] else "") + f"\n  {r['url']}")
        if len(new) > 80:
            lines.append(f"\n...and {len(new) - 80} more in data/company_roles.csv")
        text = "\n".join(lines)
        subject = f"Company sweep: {len(new)} new role(s)"
        for fn in (lambda: github_issue(subject, text), lambda: telegram(text)):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                print(f"alert failed: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
