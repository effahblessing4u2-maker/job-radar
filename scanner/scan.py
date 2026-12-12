#!/usr/bin/env python3
"""Job Radar: checks remote job sources every run and alerts on roles it has never seen.

Runs on GitHub Actions every 30 minutes. Standard library only.
- First run seeds state silently (no alert flood).
- Each later run alerts (Telegram and/or email) on new matching roles only.
- Every new match is appended to data/jobs.csv, newest last.
"""
import csv, html, json, os, re, smtplib, ssl, sys, time, urllib.parse, urllib.request
from datetime import datetime, timezone
from email.mime.text import MIMEText
from xml.etree import ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(ROOT, "state", "seen.json")
CSV_PATH = os.path.join(ROOT, "data", "jobs.csv")
UA = "Mozilla/5.0 (JobRadar personal alert bot; +https://github.com)"
NOW = datetime.now(timezone.utc)
MAX_AGE_DAYS = 3  # ignore anything a source says is older than this

# ---------------------------------------------------------------- sources
# Agencies on applicant-tracking systems (public, no login). Add more with the slug from the careers URL:
#   apply.workable.com/<slug>/   jobs.lever.co/<slug>   boards.greenhouse.io/<slug>   jobs.ashbyhq.com/<slug>   <slug>.breezy.hr
WORKABLE = ["crewbloom", "pavago", "pearltalent", "freedup", "impact-clients", "quickteam", "reworkssolutions",
            "delegate-solutions-2", "outsource-access", "cherry-assistant", "coconut", "zirtual", "wing-assistant"]
LEVER = ["assist-world"]
GREENHOUSE = ["crisprecruit", "extenteam"]
ASHBY = ["rwazi"]
BREEZY = ["20four7va"]
HIMALAYAS_QUERIES = ["virtual assistant", "executive assistant", "operations assistant", "administrative assistant",
                     "operations coordinator", "customer support", "client success", "personal assistant"]
WWR_FEEDS = ["remote-customer-support-jobs", "all-other-remote-jobs", "remote-management-and-finance-jobs"]

# ---------------------------------------------------------------- filters
INCLUDE = re.compile(r"assistant|\bVA\b|\bEA\b|executive support|chief of staff|operations (coordinator|associate|specialist|manager|admin)"
                     r"|\badmin|coordinator|scheduler|scheduling|customer (support|success|service|care|experience)"
                     r"|client (success|services?|support|care|relations|operations)|support specialist|intake|appointment setter"
                     r"|community (assistant|specialist|manager)|project (coordinator|manager)|receptionist|back.?office|data entry", re.I)
EXCLUDE = re.compile(r"engineer|developer|programmer|devops|data scientist|\bAI/ML\b|machine learning|architect|designer|video editor"
                     r"|animator|nurse|therapist|physician|doctor|pharmac|dental|paralegal|attorney|lawyer|accountant|bookkeeper"
                     r"|controller|\bCFO\b|bilingual|spanish|french|portuguese|mandarin|german|dutch|italian|japanese|korean|arabic"
                     r"|cantonese|tagalog|construction|medical coder|\bRN\b|licensed", re.I)
# Locations he cannot take (region-locked to one of these and nothing else). Agencies ignore this: he applies anyway.
LOCKED = re.compile(r"^\s*(us|usa|u\.s\.|united states|us only|usa only|united states only|canada|australia|india|"
                    r"united states of america|north america)\s*$", re.I)


def wanted(title, location="", agency=False):
    if not title or not INCLUDE.search(title) or EXCLUDE.search(title):
        return False
    if not agency and location and LOCKED.match(location.strip()):
        return False
    return True


# ---------------------------------------------------------------- http
def get(url, as_json=True, tries=2):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json, text/html, */*"})
            with urllib.request.urlopen(req, timeout=25) as r:
                body = r.read().decode("utf-8", "replace")
            return json.loads(body) if as_json else body
        except Exception as e:  # noqa: BLE001
            if i == tries - 1:
                raise
            time.sleep(4)


def age_ok(dt):
    if dt is None:
        return True
    return (NOW - dt).days <= MAX_AGE_DAYS


def parse_dt(s):
    if not s:
        return None
    if isinstance(s, (int, float)):
        return datetime.fromtimestamp(s / 1000 if s > 1e11 else s, timezone.utc)
    s = str(s).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%a, %d %b %Y %H:%M:%S %z"):
        try:
            d = datetime.strptime(s.replace("Z", "+0000") if "Z" in s else s, fmt)
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def job(source, title, company, location, url, posted=None, agency=False):
    return {"source": source, "title": (title or "").strip(), "company": (company or "").strip(),
            "location": (location or "").strip() or "Not stated", "url": url, "posted": posted, "agency": agency}


# ---------------------------------------------------------------- collectors
def c_workable():
    for s in WORKABLE:
        d = get(f"https://apply.workable.com/api/v1/widget/accounts/{s}?details=true")
        name = d.get("name") or s
        seen_codes = set()
        for j in d.get("jobs", []):
            code = j.get("shortcode")
            if code in seen_codes:
                continue
            seen_codes.add(code)
            locs = "; ".join(sorted({(l.get("country") or l.get("city") or "") for l in j.get("locations") or [] if l}))
            yield job(f"Workable/{s}", j.get("title"), name, locs, f"https://apply.workable.com/{s}/j/{code}/",
                      parse_dt(j.get("published_on")), agency=True)
        time.sleep(1.5)


def c_lever():
    for s in LEVER:
        for j in get(f"https://api.lever.co/v0/postings/{s}?mode=json"):
            yield job(f"Lever/{s}", j.get("text"), s.replace("-", " ").title(), (j.get("categories") or {}).get("location"),
                      j.get("hostedUrl"), parse_dt(j.get("createdAt")), agency=True)
        time.sleep(1)


def c_greenhouse():
    for s in GREENHOUSE:
        for j in get(f"https://boards-api.greenhouse.io/v1/boards/{s}/jobs").get("jobs", []):
            yield job(f"Greenhouse/{s}", j.get("title"), s, (j.get("location") or {}).get("name"), j.get("absolute_url"),
                      parse_dt(j.get("first_published") or j.get("updated_at")), agency=True)
        time.sleep(1)


def c_ashby():
    for s in ASHBY:
        for j in get(f"https://api.ashbyhq.com/posting-api/job-board/{s}").get("jobs", []):
            yield job(f"Ashby/{s}", j.get("title"), s, j.get("location"), j.get("jobUrl"), parse_dt(j.get("publishedAt")), agency=True)
        time.sleep(1)


def c_breezy():
    for s in BREEZY:
        for j in get(f"https://{s}.breezy.hr/json"):
            yield job(f"Breezy/{s}", j.get("name"), s, (j.get("location") or {}).get("name"), j.get("url"),
                      parse_dt(j.get("published_date")), agency=True)
        time.sleep(1)


def c_himalayas():
    seen = set()
    for q in HIMALAYAS_QUERIES:
        for page in (1, 2):
            d = get(f"https://himalayas.app/jobs/api/search?q={urllib.parse.quote(q)}&page={page}")
            for j in d.get("jobs", []):
                u = (j.get("applicationLink") or "").replace("?utm_source=api", "")
                if u in seen:
                    continue
                seen.add(u)
                locs = j.get("locationRestrictions") or []
                loc = "; ".join(l if isinstance(l, str) else (l.get("name") or "") for l in locs) or "Worldwide"
                yield job("Himalayas", j.get("title"), j.get("companyName"), loc, u, parse_dt(j.get("pubDate")))
            time.sleep(1.5)


def c_remoteok():
    d = get("https://remoteok.com/api")
    for j in d[1:]:
        yield job("RemoteOK", j.get("position"), j.get("company"), j.get("location"), j.get("url"), parse_dt(j.get("date")))


def c_jobicy():
    d = get("https://jobicy.com/api/v2/remote-jobs?count=100")
    for j in d.get("jobs", []):
        yield job("Jobicy", html.unescape(j.get("jobTitle") or ""), j.get("companyName"), j.get("jobGeo"), j.get("url"),
                  parse_dt(j.get("pubDate")))


def c_wwr():
    for feed in WWR_FEEDS:
        root = ET.fromstring(get(f"https://weworkremotely.com/categories/{feed}.rss", as_json=False))
        for it in root.iter("item"):
            raw = it.findtext("title") or ""
            company, _, title = raw.partition(": ")
            link = (it.findtext("link") or "").split("?")[0]
            yield job("We Work Remotely", title or raw, company, it.findtext("region"), link, parse_dt(it.findtext("pubDate")))
        time.sleep(1)


def c_remote_latinos():
    base = "https://remote-latino-backend-skw3xphdsq-uc.a.run.app/api/v1/posts?take=50&page=1&sort=most_recent:true"
    for p in get(base)["data"]["result"]:
        t = p.get("job_title") or ""
        slug = re.sub(r"[^a-z0-9]+", "-", t.lower().replace("&", "and")).strip("-")
        regions = "; ".join(sorted({(r.get("name") if isinstance(r, dict) else str(r)) for r in p.get("regions") or []})) or "Worldwide"
        yield job("Remote Latinos", t, (p.get("company") or {}).get("name"), regions,
                  f"https://app.remotelatinos.com/job/{slug}-id{p['_id']}", parse_dt(p.get("createdAt")), agency=True)


def c_remote4africa():
    """Latest feed, page 1 and 2. Job pages are fetched only for slugs never seen before."""
    for page in ("", "?page=2"):
        body = get(f"https://remote4africa.com/jobs{page}", as_json=False)
        for slug in dict.fromkeys(re.findall(r'href="/jobs/([a-z0-9][a-z0-9-]+)"', body)):
            if slug in ("search", "title", "plans") or slug.startswith(("search", "title/", "plans")):
                continue
            yield {"lazy_r4a": slug}
        time.sleep(1.5)


def r4a_detail(slug):
    body = get(f"https://remote4africa.com/jobs/{slug}", as_json=False)
    title = company = loc = None
    posted = None
    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', body, re.S):
        try:
            d = json.loads(block)
        except ValueError:
            continue
        for x in d if isinstance(d, list) else [d]:
            if isinstance(x, dict) and x.get("@type") == "JobPosting":
                title = x.get("title")
                company = (x.get("hiringOrganization") or {}).get("name")
                posted = parse_dt(x.get("datePosted"))
                jl = x.get("jobLocation") or x.get("applicantLocationRequirements") or []
                jl = jl if isinstance(jl, list) else [jl]
                names = []
                for l in jl:
                    if isinstance(l, dict):
                        a = l.get("address") or {}
                        names.append(l.get("name") or (a.get("addressCountry") if isinstance(a, dict) else "") or "")
                loc = "; ".join(n for n in names if n) or ("Anywhere in the World" if x.get("jobLocationType") == "TELECOMMUTE" else "")
    if not title:
        m = re.search(r"<h1[^>]*>(.*?)</h1>", body, re.S)
        title = html.unescape(re.sub("<[^>]+>", "", m.group(1))).strip() if m else slug
    return job("Remote4Africa", title, company, loc, f"https://remote4africa.com/jobs/{slug}", posted, agency=False)


def c_remotive():
    """Remotive public API (boards list: free, worldwide roles common)."""
    for cat in ("customer-support", "all-others", "business"):
        d = get(f"https://remotive.com/api/remote-jobs?category={cat}&limit=150")
        for x in d.get("jobs", []):
            yield job("Remotive", x.get("title"), x.get("company_name"), x.get("candidate_required_location"), x.get("url"),
                      parse_dt(x.get("publication_date")))
        time.sleep(1.5)


def c_workingnomads():
    d = get("https://www.workingnomads.com/api/exposed_jobs/")
    for x in d if isinstance(d, list) else []:
        yield job("Working Nomads", x.get("title"), x.get("company_name"), x.get("location"), x.get("url"),
                  parse_dt(x.get("pub_date")))


def c_workable_search():
    """Jobs by Workable: one search across every company on Workable (tens of thousands)."""
    for q in ("executive assistant", "virtual assistant", "operations assistant", "administrative assistant",
              "customer support", "client success", "operations coordinator", "personal assistant"):
        d = get(f"https://jobs.workable.com/api/v1/jobs?query={urllib.parse.quote(q)}&workplace=remote")
        for x in d.get("jobs", []) if isinstance(d, dict) else []:
            comp = x.get("company") or {}
            locs = x.get("locations") or ([x.get("location")] if x.get("location") else [])
            loc = "; ".join((l.get("countryName") or l.get("country") or l.get("city") or "") if isinstance(l, dict) else str(l)
                            for l in locs) or ("Remote" if x.get("remote") else "")
            yield job("Jobs by Workable", x.get("title"), comp.get("title") or comp.get("name"), loc,
                      x.get("url") or x.get("applyUrl"), parse_dt(x.get("created") or x.get("updated")))
        time.sleep(2)


# ---------------------------------------------------------------- LinkedIn (public guest search, no login)
# Blessing's location rule for the big boards: the role must list Ghana, an African country or region (or EMEA),
# or be a contract role. "Remote" alone is usually US-only, so it is not enough.
LINKEDIN_QUERIES = ["executive assistant", "virtual assistant", "operations assistant", "administrative assistant",
                    "operations coordinator", "customer support", "client success", "personal assistant",
                    "project coordinator", "onboarding coordinator"]
LINKEDIN_PLACES = ["Ghana", "Africa", "Europe, Middle East and Africa"]
AFRICA = re.compile(r"\bghana\b|accra|kumasi|africa|\bemea\b|nigeria|lagos|kenya|nairobi|egypt|morocco|rwanda|uganda"
                    r"|tanzania|ethiopia|zambia|zimbabwe|botswana|namibia|senegal|cameroon|ivory coast|c[oô]te d.ivoire"
                    r"|tunisia|algeria|mauritius|malawi|mozambique|sierra leone|liberia|gambia|togo|benin", re.I)
LINKEDIN_EVERY_HOURS = 3  # LinkedIn rate-limits hard: search every 3 hours, past 24 hours only


def _li_cards(params):
    url = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?" + urllib.parse.urlencode(params)
    body = get(url, as_json=False, tries=1)
    for card in body.split('data-entity-urn="urn:li:jobPosting:')[1:]:
        jid = re.match(r"(\d+)", card)

        def grab(cls, card=card):
            m = re.search(r'class="[^"]*' + cls + r'[^"]*"[^>]*>(.*?)</(?:h3|h4|span)>', card, re.S)
            return html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""
        t = re.search(r'<time[^>]*datetime="([0-9-]+)"', card)
        if jid:
            yield {"id": jid.group(1), "title": grab("base-search-card__title"), "company": grab("base-search-card__subtitle"),
                   "location": grab("job-search-card__location"), "posted": parse_dt(t.group(1)) if t else None}


def c_linkedin():
    if os.environ.get("LINKEDIN_FORCE") != "1" and (NOW.hour % LINKEDIN_EVERY_HOURS or NOW.minute >= 30):
        return
    seen = set()
    searches = [(q, {"location": p}, False) for q in LINKEDIN_QUERIES for p in LINKEDIN_PLACES]
    searches += [(q, {"f_JT": "C"}, True) for q in LINKEDIN_QUERIES]  # contract roles, any location
    for q, extra, contract in searches:
        params = {"keywords": q, "f_WT": "2", "f_TPR": "r86400", "start": "0", **extra}
        try:
            cards = list(_li_cards(params))
        except Exception as e:  # noqa: BLE001
            if "429" in str(e):
                raise RuntimeError("LinkedIn rate limit (429), will retry next window") from e
            raise
        for c in cards:
            if c["id"] in seen:
                continue
            seen.add(c["id"])
            loc = c["location"] or "Not stated"
            if AFRICA.search(loc) or (not contract and AFRICA.search(extra.get("location", "")) and
                                       not re.search(r"united states|\bUSA?\b|canada|united kingdom|india|philippines", loc, re.I)):
                tag = "[Africa/Ghana]"
            elif contract:
                tag = "[Contract]"
            else:
                continue
            yield job("LinkedIn", c["title"], c["company"], f"{tag} {loc}", f"https://www.linkedin.com/jobs/view/{c['id']}",
                      c["posted"])
        time.sleep(4)


COLLECTORS = [c_breezy, c_workable, c_lever, c_greenhouse, c_ashby, c_remote_latinos, c_remote4africa,
              c_himalayas, c_wwr, c_jobicy, c_remoteok, c_remotive, c_workingnomads, c_workable_search, c_linkedin]


# ---------------------------------------------------------------- state, alerts
def norm(s):
    s = re.sub(r"\b(cpt|id|job id)[-:\s]*[a-z0-9-]+", " ", (s or "").lower())
    return re.sub(r"[^a-z]+", " ", s).strip()


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"urls": [], "keys": {}, "r4a": []}


def save_state(st):
    st["urls"], st["r4a"] = st["urls"][-30000:], st["r4a"][-5000:]
    cutoff = time.time() - 14 * 86400  # same company + title counts as a new role again after 14 days
    st["keys"] = {k: v for k, v in st["keys"].items() if v > cutoff}
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w") as f:
        json.dump(st, f)


def telegram(text):
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (tok and chat):
        return False
    for chunk in [text[i:i + 3800] for i in range(0, len(text), 3800)]:
        data = urllib.parse.urlencode({"chat_id": chat, "text": chunk, "disable_web_page_preview": "true"}).encode()
        urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data=data, timeout=20)
    return True


def github_issue(title, text):
    """Open an issue in this repo and @mention the owner: GitHub then emails/pushes the alert. No secrets needed."""
    tok, repo, owner = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_REPOSITORY_OWNER")
    if not (tok and repo):
        return False
    body = (f"@{owner} new roles to apply for:\n\n" if owner else "") + text
    data = json.dumps({"title": title, "body": body[:60000]}).encode()
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/issues", data=data, method="POST",
                                 headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json",
                                          "User-Agent": UA})
    urllib.request.urlopen(req, timeout=20)
    return True


def email(subject, text):
    user, pw, to = os.environ.get("SMTP_USER"), os.environ.get("SMTP_APP_PASSWORD"), os.environ.get("ALERT_EMAIL_TO")
    if not (user and pw and to):
        return False
    msg = MIMEText(text)
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context()) as s:
        s.login(user, pw)
        s.send_message(msg)
    return True


def main():
    st = load_state()
    first_run = not st["urls"]
    urls, keys, r4a_seen = set(st["urls"]), dict(st["keys"]), set(st.get("r4a", []))
    new, errors = [], []
    for fn in COLLECTORS:
        try:
            for j in fn():
                if "lazy_r4a" in j:
                    slug = j["lazy_r4a"]
                    if slug in r4a_seen:
                        continue
                    r4a_seen.add(slug)
                    if first_run:
                        continue
                    if re.search(r"cpt-\d+", slug):  # 20four7VA repost, Breezy covers it
                        continue
                    time.sleep(1)
                    try:
                        j = r4a_detail(slug)
                    except Exception as e:  # noqa: BLE001
                        errors.append(f"Remote4Africa {slug}: {e}")
                        continue
                if not j.get("url") or j["url"] in urls:
                    continue
                key = norm(j["company"]) + "|" + norm(j["title"])
                urls.add(j["url"])
                if key in keys:
                    continue
                keys[key] = time.time()
                if first_run or not wanted(j["title"], j["location"], j["agency"]) or not age_ok(j["posted"]):
                    continue
                new.append(j)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{fn.__name__[2:]}: {str(e)[:120]}")
    st.update(urls=list(urls), keys=keys, r4a=list(r4a_seen))
    save_state(st)

    stamp = NOW.strftime("%Y-%m-%d %H:%M")
    if new:
        os.makedirs(os.path.dirname(CSV_PATH), exist_ok=True)
        fresh = not os.path.exists(CSV_PATH)
        with open(CSV_PATH, "a", newline="") as f:
            w = csv.writer(f)
            if fresh:
                w.writerow(["found_utc", "posted", "source", "title", "company", "location", "url"])
            for j in new:
                w.writerow([stamp, j["posted"].strftime("%Y-%m-%d %H:%M") if j["posted"] else "", j["source"],
                            j["title"], j["company"], j["location"], j["url"]])
        lines = [f"{len(new)} new role(s), {stamp} UTC (Accra time)"]
        for j in new[:40]:
            lines.append(f"\n- **{j['title']}** | {j['company']} | {j['location']} | {j['source']}\n  {j['url']}")
        if len(new) > 40:
            lines.append(f"\n...and {len(new) - 40} more in data/jobs.csv")
        text = "\n".join(lines)
        subject = f"{len(new)} new role(s): " + ", ".join(j["title"] for j in new[:3])[:200]
        sent = False
        for fn_alert in (lambda: github_issue(subject, text), lambda: telegram(text), lambda: email(subject, text)):
            try:
                sent = fn_alert() or sent
            except Exception as e:  # noqa: BLE001
                errors.append(f"alert failed: {e}")
        print(text if not sent else f"Alerted on {len(new)} roles")
    else:
        print("first run: state seeded" if first_run else "no new roles")
    if errors:
        print("Source errors:\n" + "\n".join(errors), file=sys.stderr)
        if os.environ.get("ALERT_ON_ERRORS") == "1" and len(errors) >= 4:
            telegram("Job Radar: several sources failed this run:\n" + "\n".join(errors[:8]))


if __name__ == "__main__":
    main()
