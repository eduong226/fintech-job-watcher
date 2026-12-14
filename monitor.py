import html
import json
import os
import re
import smtplib
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import requests

SEEN_FILE = "seen_jobs.json"
JOBS_FILE = "jobs.json"
HEADERS = {"User-Agent": "fintech-job-watcher/5.0"}

# Base board limits
BASE_MAX_MIN_YOE = 4       # Keep up to 4 YoE on the wider board (drop 5+ YoE)
BASE_MAX_RANGE_UPPER = 7   # Drop wide ranges like "2-12 YoE", allow "2-5" / "3-6"
BASE_MAX_AGE_DAYS = 30     # Purge listings older than 30 days

# Strict "⭐ RECOMMENDED" limits
REC_MAX_MIN_YOE = 3        # Strictly 0-3 YoE minimum
REC_MAX_RANGE_UPPER = 5    # Allow ranges like "1-4" or "2-5", block wider

# Set to True to ONLY email when a ⭐ RECOMMENDED role drops
EMAIL_RECOMMENDED_ONLY = False

GREENHOUSE_COMPANIES = [
    "stripe", "coinbase", "block", "robinhood", "affirm", "brex",
    "chime", "gusto", "adyen", "carta", "upstart", "fireblocks",
]
ASHBY_COMPANIES = [
    "plaid", "ramp", "mercury", "moderntreasury", "marqeta-inc",
    "zip", "column", "kalshi", "kraken.com",
]

DISPLAY_NAMES = {
    "moderntreasury": "Modern Treasury",
    "marqeta-inc": "Marqeta",
    "kraken.com": "Kraken",
}

TITLE_INCLUDE = [
    "software engineer", "software developer", "software eng",
    "test engineer", "sdet", "automation engineer", "quality engineer",
    "backend engineer", "back-end engineer", "frontend engineer", "front-end engineer",
    "full stack", "full-stack", "fullstack", "product engineer",
    "new grad", "early career", "associate software", "junior software",
    "developer productivity", "developer experience", "build engineer",
    "release engineer", "tools engineer", "platform engineer",
    "infrastructure engineer", "cloud engineer", "devops", "site reliability", "sre",
    "systems engineer", "ai engineer", "applied ai",
]

SENIORITY_EXCLUDE_RE = re.compile(
    r"\b("
    r"senior|sr\.?|staff|principal|distinguished|fellow|lead|tech lead|tlm|"
    r"manager|director|vp|head of|chief|architect|intern|internship|co-op|"
    r"iii|iv|v|vi|l4|l5|l6|l7|ic5|ic6|ic7|e5|e6|e7|level\s*[5-9]"
    r")\b",
    re.IGNORECASE,
)

# Used to decide ⭐ RECOMMENDED fit (does not hard-drop from the wider board)
DOMAIN_NONFIT_RE = re.compile(
    r"\b("
    r"ios|android|mobile|swift|kotlin|flutter|react native|"
    r"security|vulnerability|appsec|infosec|pentest|red team|threat|cryptography|iam|"
    r"embedded|firmware|hardware|robotics|kernel|fpga|asic|silicon|"
    r"machine learning|ml|deep learning|computer vision|data scientist|data science|"
    r"research scientist|quant|quantitative|data engineer|analytics engineer|"
    r"blockchain|smart contract|solidity|web3|consensus|defi|zero knowledge|"
    r"graphics|game|3d|ar/vr|forward deployed|solutions engineer|sales engineer|"
    r"customer engineer|support engineer|salesforce|workday|netsuite|sap|erp|it engineer"
    r")\b",
    re.IGNORECASE,
)

RESUME_SKILLS = [
    ("Python", r"\bpython\b"),
    ("Java", r"\bjava\b"),
    ("Spring Boot", r"\bspring\s*boot\b"),
    ("C# / .NET", r"\b(?:c#|\.net)\b"),
    ("C / C++", r"\b(?:c\+\+)\b"),
    ("TypeScript", r"\btypescript\b"),
    ("JavaScript", r"\bjavascript\b"),
    ("React", r"\breact\b"),
    ("Node.js", r"\bnode\.?js\b"),
    ("Electron", r"\belectron\b"),
    ("Pytest", r"\bpytest\b"),
    ("Playwright", r"\bplaywright\b"),
    ("Selenium", r"\bselenium\b"),
    ("CI/CD", r"\b(?:ci/cd|github actions|jenkins)\b"),
    ("Docker", r"\bdocker\b"),
    ("Kubernetes", r"\bkubernetes|k8s\b"),
    ("REST APIs", r"\brest\s*api|restful|\bapis?\b"),
    ("Django", r"\bdjango\b"),
    ("AWS", r"\baws\b"),
    ("Azure", r"\bazure\b"),
    ("Linux / Bash", r"\b(?:linux|bash|shell)\b"),
    ("Networking / SSH", r"\b(?:dhcp|sftp|ftps|ssh|tcp/ip)\b"),
    ("Payments", r"\bpayments?\b"),
    ("Test Automation", r"\b(?:test automation|automated test|qa|sdet|regression test)\b"),
    ("AI / Agents / MCP", r"\b(?:mcp|agentic|ai agent|llm|claude)\b"),
]
COMPILED_SKILLS = [(label, re.compile(pat, re.IGNORECASE)) for label, pat in RESUME_SKILLS]

YOE_RE = re.compile(
    r"\b(?:at least\s+|minimum(?:\s+of)?\s+)?"
    r"(\d{1,2})\s*"
    r"(?:(?:\s*(?:-|–|—|to)\s*(\d{1,2})\+?)|\+)?"
    r"\s*(?:years?|yrs?)\s+(?:of\s+)?"
    r"(?:[a-z0-9/&-]+\s+){0,5}?"
    r"(?:experience|software|engineering|development|programming|coding|"
    r"industry|professional|production|building|designing|working)\b",
    re.IGNORECASE,
)

SALARY_RE = re.compile(
    r"\$\s*(\d{2,3}(?:,\d{3})+|\d{2,3}\s*[kK])\s*"
    r"(?:-|–|—|to)\s*"
    r"\$?\s*(\d{2,3}(?:,\d{3})+|\d{2,3}\s*[kK])"
)

US_LOCATION_RE = re.compile(
    r"\b("
    r"united states|usa|u\.s\.a\.|u\.s\.|us|"
    r"san francisco|sf|bay area|silicon valley|palo alto|mountain view|"
    r"menlo park|foster city|san jose|sunnyvale|oakland|los angeles|san diego|california|ca|"
    r"new york|nyc|ny|seattle|bellevue|wa|washington|dc|chicago|il|"
    r"austin|dallas|houston|tx|texas|boston|ma|denver|colorado|atlanta|ga|"
    r"miami|fl|portland|oregon|phoenix|az|salt lake|ut|charlotte|nc|raleigh|virginia"
    r")\b",
    re.IGNORECASE,
)

NON_US_RE = re.compile(
    r"\b("
    r"canada|toronto|vancouver|montreal|ottawa|waterloo|"
    r"uk|united kingdom|london|dublin|ireland|europe|emea|"
    r"germany|berlin|munich|france|paris|spain|madrid|barcelona|"
    r"poland|warsaw|netherlands|amsterdam|switzerland|zurich|sweden|"
    r"india|bengaluru|bangalore|hyderabad|mumbai|singapore|apac|"
    r"japan|tokyo|australia|sydney|melbourne|brazil|mexico|latam|israel|tel aviv"
    r")\b",
    re.IGNORECASE,
)


def load_json(path, default):
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def clean_html(raw_text):
    if not raw_text:
        return ""
    text = html.unescape(html.unescape(raw_text))
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_iso_utc(ts_str, fallback):
    if not ts_str:
        return fallback
    try:
        dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return fallback


def parse_dollar(token):
    t = token.lower().replace(",", "").replace(" ", "")
    return int(t[:-1]) * 1000 if t.endswith("k") else int(t)


def extract_salary(text, structured_summary=None):
    if structured_summary:
        m = SALARY_RE.search(structured_summary)
        if m:
            low, high = parse_dollar(m.group(1)), parse_dollar(m.group(2))
            if 60_000 <= low <= high <= 900_000:
                return f"${low:,} –${high:,}"
        return structured_summary

    candidates = []
    for m in SALARY_RE.finditer(text):
        low, high = parse_dollar(m.group(1)), parse_dollar(m.group(2))
        if 60_000 <= low <= high <= 900_000:
            candidates.append((low, high))

    if not candidates:
        return "Not listed"
    low, high = max(candidates, key=lambda pair: pair[1])
    return f"${low:,} –${high:,}"


def is_us_location(location):
    if not location:
        return False
    if US_LOCATION_RE.search(location):
        return True
    if "remote" in location.lower() and not NON_US_RE.search(location):
        return True
    return False


def get_yoe_bounds(text):
    """
    Returns (lowest_min_yoe, highest_explicit_range_upper).
    Taking the lowest minimum avoids false drops from clauses like
    '2+ years with a CS degree or 6+ years equivalent experience',
    while explicit range uppers still catch wide bands like '2-12 years'.
    """
    mins = []
    range_uppers = []
    for m in YOE_RE.finditer(text or ""):
        low = int(m.group(1))
        high = int(m.group(2)) if m.group(2) else None
        if low <= 15:
            mins.append(low)
        if high and high <= 25:
            range_uppers.append(high)

    min_req = min(mins) if mins else 0
    max_range_upper = max(range_uppers) if range_uppers else 0
    return min_req, max_range_upper


def match_resume_skills(title, description):
    combined = f"{title} {description}"
    return [label for label, regex in COMPILED_SKILLS if regex.search(combined)]


def evaluate_job(title, location, description):
    t = title.lower()
    if not any(k in t for k in TITLE_INCLUDE):
        return None
    if SENIORITY_EXCLUDE_RE.search(title):
        return None
    if not is_us_location(location):
        return None

    min_yoe, range_upper = get_yoe_bounds(description)
    if min_yoe > BASE_MAX_MIN_YOE or range_upper > BASE_MAX_RANGE_UPPER:
        return None

    matched_skills = match_resume_skills(title, description)
    is_new_grad = any(k in t for k in ("new grad", "early career", "university", "junior", "associate"))
    is_test_role = any(k in t for k in ("test", "sdet", "quality", "automation"))

    # Criteria for ⭐ RECOMMENDED badge
    strict_yoe_ok = (min_yoe <= REC_MAX_MIN_YOE and range_upper <= REC_MAX_RANGE_UPPER)
    domain_fit = not bool(DOMAIN_NONFIT_RE.search(title))
    min_skills = 1 if (is_new_grad or is_test_role) else 2
    skill_fit = len(matched_skills) >= min_skills

    recommended = strict_yoe_ok and domain_fit and skill_fit

    return {
        "skills": matched_skills[:5],
        "recommended": recommended,
    }


def deduplicate_jobs(jobs):
    """Merge identical (company, title) multi-location clones into one card."""
    merged = {}
    for job in jobs:
        key = (job["company"], job["title"].strip().lower())
        if key not in merged:
            merged[key] = job
            merged[key]["_locs"] = [job["location"]]
        else:
            existing = merged[key]
            if job["location"] not in existing["_locs"]:
                existing["_locs"].append(job["location"])
            if job["posted_at"] > existing["posted_at"]:
                existing["posted_at"] = job["posted_at"]
            existing["recommended"] = existing["recommended"] or job["recommended"]
            if existing["salary"] == "Not listed" and job["salary"] != "Not listed":
                existing["salary"] = job["salary"]

    result = []
    for job in merged.values():
        locs = job.pop("_locs")
        job["location"] = " · ".join(locs[:3]) + (f" (+{len(locs)-3})" if len(locs) > 3 else "")
        result.append(job)
    return result


def fetch_jobs(now):
    cutoff = now - timedelta(days=BASE_MAX_AGE_DAYS)
    found = []

    # 1. Greenhouse
    for slug in GREENHOUSE_COMPANIES:
        try:
            url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
            r = requests.get(url, headers=HEADERS, timeout=20)
            if r.status_code != 200:
                print(f"[WARN] Greenhouse {slug}: HTTP {r.status_code}")
                continue
            name = DISPLAY_NAMES.get(slug, slug.capitalize())
            for job in r.json().get("jobs", []):
                posted_dt = parse_iso_utc(job.get("first_published") or job.get("updated_at"), now)
                if posted_dt < cutoff:
                    continue
                title = job.get("title", "")
                loc = job.get("location", {}).get("name", "")
                desc = clean_html(job.get("content", ""))
                eval_res = evaluate_job(title, loc, desc)
                if eval_res:
                    found.append({
                        "id": f"gh_{slug}_{job['id']}",
                        "company": name,
                        "title": title,
                        "location": loc,
                        "salary": extract_salary(desc),
                        "skills": eval_res["skills"],
                        "recommended": eval_res["recommended"],
                        "posted_at": posted_dt.isoformat(),
                        "url": job.get("absolute_url", ""),
                    })
        except Exception as e:
            print(f"[ERR] Greenhouse {slug}: {e}")

    # 2. Ashby
    for slug in ASHBY_COMPANIES:
        try:
            url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
            r = requests.get(url, headers=HEADERS, timeout=20)
            if r.status_code != 200:
                print(f"[WARN] Ashby {slug}: HTTP {r.status_code}")
                continue
            name = DISPLAY_NAMES.get(slug, slug.capitalize())
            for job in r.json().get("jobs", []):
                posted_dt = parse_iso_utc(job.get("publishedAt"), now)
                if posted_dt < cutoff:
                    continue
                title = job.get("title", "")
                loc = job.get("location", "")
                desc = job.get("descriptionPlain") or clean_html(job.get("descriptionHtml", ""))
                comp_summary = (job.get("compensation") or {}).get("compensationTierSummary")
                eval_res = evaluate_job(title, loc, desc)
                if eval_res:
                    found.append({
                        "id": f"ashby_{slug}_{job['id']}",
                        "company": name,
                        "title": title,
                        "location": loc,
                        "salary": extract_salary(desc, structured_summary=comp_summary),
                        "skills": eval_res["skills"],
                        "recommended": eval_res["recommended"],
                        "posted_at": posted_dt.isoformat(),
                        "url": job.get("jobUrl", ""),
                    })
        except Exception as e:
            print(f"[ERR] Ashby {slug}: {e}")

    return deduplicate_jobs(found)


def send_email(new_jobs):
    user = os.environ["GMAIL_USER"]
    pw = os.environ["GMAIL_APP_PASSWORD"]

    new_jobs = sorted(new_jobs, key=lambda j: (not j["recommended"], j["posted_at"]), reverse=False)
    rec_count = sum(1 for j in new_jobs if j["recommended"])
    companies = sorted({j["company"] for j in new_jobs})

    msg = EmailMessage()
    prefix = f"⭐ {rec_count} Recommended · " if rec_count else ""
    msg["Subject"] = f"🚀 {prefix}{len(new_jobs)} New Fintech Role(s): {', '.join(companies)}"
    msg["From"] = user
    msg["To"] = user

    lines = ["New matching US early-career roles:\n"]
    for j in new_jobs:
        tag = "⭐ [RECOMMENDED] " if j["recommended"] else ""
        skill_str = ", ".join(j.get("skills", [])) or "General SWE"
        lines.append(
            f"• {tag}[{j['company']}] {j['title']}\n"
            f"  Location: {j['location']} | Salary: {j['salary']}\n"
            f"  Skills: {skill_str}\n"
            f"  Apply: {j['url']}\n"
        )
    msg.set_content("\n".join(lines))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(user, pw)
        smtp.send_message(msg)


if __name__ == "__main__":
    now = datetime.now(timezone.utc)
    seen = set(load_json(SEEN_FILE, []))

    current_jobs = fetch_jobs(now)
    current_jobs.sort(key=lambda j: j["posted_at"], reverse=True)

    counts = Counter(j["company"] for j in current_jobs)
    rec_total = sum(1 for j in current_jobs if j["recommended"])
    print(f"Summary: {len(current_jobs)} roles ({rec_total} recommended) -> {dict(sorted(counts.items()))}")

    save_json(JOBS_FILE, {
        "updated_at": now.isoformat(),
        "count": len(current_jobs),
        "recommended_count": rec_total,
        "jobs": current_jobs,
    })

    new_jobs = [j for j in current_jobs if j["id"] not in seen]
    jobs_to_email = [j for j in new_jobs if j["recommended"]] if EMAIL_RECOMMENDED_ONLY else new_jobs

    if not seen:
        save_json(SEEN_FILE, sorted(j["id"] for j in current_jobs))
        print(f"Seeded {len(current_jobs)} roles.")
    elif jobs_to_email:
        send_email(jobs_to_email)
        seen.update(j["id"] for j in new_jobs)
        save_json(SEEN_FILE, sorted(seen))
        print(f"Sent alert for {len(jobs_to_email)} new roles.")
    else:
        if new_jobs:
            seen.update(j["id"] for j in new_jobs)
            save_json(SEEN_FILE, sorted(seen))
        print(f"No email sent. {len(current_jobs)} active roles synced to {JOBS_FILE}.")