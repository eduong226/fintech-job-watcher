import html
import json
import os
import re
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
import requests

SEEN_FILE = "seen_jobs.json"
JOBS_FILE = "jobs.json"
HEADERS = {"User-Agent": "fintech-job-watcher/2.1"}

# Drop any job whose minimum required YoE exceeds this number
# 3 = keeps 0-3 YoE (drops 4+ and 5+ YoE). Change to 2 or 4 if preferred.
MAX_MIN_YOE = 3

GREENHOUSE_COMPANIES = ["stripe", "coinbase", "block", "robinhood", "affirm", "brex", "chime", "gusto"]
LEVER_COMPANIES = ["plaid"]
ASHBY_COMPANIES = ["ramp", "mercury", "moderntreasury"]

TITLE_INCLUDE = [
    "software engineer", "software developer", "test engineer", "sdet",
    "automation engineer", "quality engineer", "backend engineer",
    "frontend engineer", "full stack", "fullstack", "new grad",
    "developer productivity", "infrastructure engineer"
]

SENIORITY_EXCLUDE_RE = re.compile(
    r"\b("
    r"senior|sr\.?|staff|principal|distinguished|fellow|lead|tech lead|tlm|"
    r"manager|director|vp|head of|chief|architect|intern|internship|co-op|"
    r"iii|iv|v|vi|l3|l4|l5|l6|l7|ic5|ic6|ic7|e5|e6|e7|level\s*[5-9]"
    r")\b",
    re.IGNORECASE,
)

LOCATION_INCLUDE = [
    "united states", "san francisco", "bay area", "remote",
    "california", "seattle", "new york", "nyc", "us", "usa", "hybrid"
]

# Matches "5+ years of ... experience", "4-6 years building ...", "at least 5 years of ..."
YOE_RE = re.compile(
    r"\b(?:at least\s+|minimum(?:\s+of)?\s+)?"
    r"(\d{1,2})\s*(?:\+|(?:\s*(?:-|–|—|to)\s*\d{1,2}\+?))?\s*"
    r"(?:years?|yrs?)\s+(?:of\s+)?"
    r"(?:[a-z0-9/&-]+\s+){0,5}?"
    r"(?:experience|software|engineering|development|programming|coding|"
    r"industry|professional|production|building|designing|working)\b",
    re.IGNORECASE,
)

# Matches "$150,000 - $210,000", "$150,000 to $210,000", "$150k - $210k"
SALARY_RE = re.compile(
    r"\$\s*(\d{2,3}(?:,\d{3})+|\d{2,3}\s*[kK])\s*"
    r"(?:-|–|—|to)\s*"
    r"\$?\s*(\d{2,3}(?:,\d{3})+|\d{2,3}\s*[kK])"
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
    # Greenhouse sometimes double-escapes HTML entities
    text = html.unescape(html.unescape(raw_text))
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_dollar(token):
    t = token.lower().replace(",", "").replace(" ", "")
    if t.endswith("k"):
        return int(t[:-1]) * 1000
    return int(t)


def extract_salary(text, structured_summary=None):
    if structured_summary:
        # Try to normalize Ashby's structured summary if it contains a range
        m = SALARY_RE.search(structured_summary)
        if m:
            low, high = parse_dollar(m.group(1)), parse_dollar(m.group(2))
            if 60_000 <= low <= high <= 900_000:
                return f"${low:,} – ${high:,}"
        return structured_summary

    candidates = []
    for m in SALARY_RE.finditer(text):
        low = parse_dollar(m.group(1))
        high = parse_dollar(m.group(2))
        if 60_000 <= low <= high <= 900_000:
            candidates.append((low, high))

    if not candidates:
        return "Not listed"

    # Prefer the highest pay band (typically SF Bay Area / Zone 1)
    low, high = max(candidates, key=lambda pair: pair[1])
    return f"${low:,} – ${high:,}"


def exceeds_max_yoe(text):
    if not text:
        return False
    for m in YOE_RE.finditer(text):
        min_years = int(m.group(1))
        if MAX_MIN_YOE < min_years <= 20:
            return True
    return False


def matches_criteria(title, location, description):
    t = title.lower()
    loc = (location or "").lower()
    if not any(k in t for k in TITLE_INCLUDE):
        return False
    if SENIORITY_EXCLUDE_RE.search(title):
        return False
    if loc and not any(k in loc for k in LOCATION_INCLUDE):
        return False
    if exceeds_max_yoe(description):
        return False
    return True


def fetch_jobs():
    found = []

    # 1. Greenhouse (?content=true returns full description)
    for slug in GREENHOUSE_COMPANIES:
        try:
            url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
            r = requests.get(url, headers=HEADERS, timeout=20)
            if r.status_code != 200:
                print(f"[WARN] Greenhouse {slug}: HTTP {r.status_code}")
                continue
            for job in r.json().get("jobs", []):
                title = job.get("title", "")
                loc = job.get("location", {}).get("name", "")
                desc = clean_html(job.get("content", ""))
                if matches_criteria(title, loc, desc):
                    found.append({
                        "id": f"gh_{slug}_{job['id']}",
                        "company": slug.capitalize(),
                        "title": title,
                        "location": loc or "Unspecified",
                        "salary": extract_salary(desc),
                        "url": job.get("absolute_url", ""),
                    })
        except Exception as e:
            print(f"[ERR] Greenhouse {slug}: {e}")

    # 2. Lever
    for slug in LEVER_COMPANIES:
        try:
            url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
            r = requests.get(url, headers=HEADERS, timeout=20)
            if r.status_code != 200:
                print(f"[WARN] Lever {slug}: HTTP {r.status_code}")
                continue
            for job in r.json():
                title = job.get("text", "")
                loc = job.get("categories", {}).get("location", "")
                parts = [
                    job.get("descriptionPlain", ""),
                    " ".join(clean_html(item.get("content", "")) for item in job.get("lists", [])),
                    job.get("additionalPlain", ""),
                ]
                desc = " ".join(parts)
                if matches_criteria(title, loc, desc):
                    found.append({
                        "id": f"lever_{slug}_{job['id']}",
                        "company": slug.capitalize(),
                        "title": title,
                        "location": loc or "Unspecified",
                        "salary": extract_salary(desc),
                        "url": job.get("hostedUrl", ""),
                    })
        except Exception as e:
            print(f"[ERR] Lever {slug}: {e}")

    # 3. Ashby (?includeCompensation=true returns structured pay + description)
    for slug in ASHBY_COMPANIES:
        try:
            url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
            r = requests.get(url, headers=HEADERS, timeout=20)
            if r.status_code != 200:
                print(f"[WARN] Ashby {slug}: HTTP {r.status_code}")
                continue
            display_name = "Modern Treasury" if slug == "moderntreasury" else slug.capitalize()
            for job in r.json().get("jobs", []):
                title = job.get("title", "")
                loc = job.get("location", "")
                desc = job.get("descriptionPlain") or clean_html(job.get("descriptionHtml", ""))
                comp_summary = (job.get("compensation") or {}).get("compensationTierSummary")
                if matches_criteria(title, loc, desc):
                    found.append({
                        "id": f"ashby_{slug}_{job['id']}",
                        "company": display_name,
                        "title": title,
                        "location": loc or "Unspecified",
                        "salary": extract_salary(desc, structured_summary=comp_summary),
                        "url": job.get("jobUrl", ""),
                    })
        except Exception as e:
            print(f"[ERR] Ashby {slug}: {e}")

    return found


def send_email(new_jobs):
    user = os.environ["GMAIL_USER"]
    pw = os.environ["GMAIL_APP_PASSWORD"]

    companies = sorted({j["company"] for j in new_jobs})
    msg = EmailMessage()
    msg["Subject"] = f"🚀 {len(new_jobs)} New Entry-Level Fintech Role(s): {', '.join(companies)}"
    msg["From"] = user
    msg["To"] = user

    lines = ["New entry-level roles (≤3 YoE) found in the last 6 hours:\n"]
    for j in new_jobs:
        lines.append(
            f"• [{j['company']}] {j['title']}\n"
            f"  Location: {j['location']} | Salary: {j['salary']}\n"
            f"  Apply: {j['url']}\n"
        )
    msg.set_content("\n".join(lines))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(user, pw)
        smtp.send_message(msg)


if __name__ == "__main__":
    now_iso = datetime.now(timezone.utc).isoformat()
    seen = set(load_json(SEEN_FILE, []))
    prev_jobs_by_id = {j["id"]: j for j in load_json(JOBS_FILE, {}).get("jobs", [])}

    current_jobs = fetch_jobs()
    new_jobs = []

    for job in current_jobs:
        if job["id"] in prev_jobs_by_id:
            job["first_seen"] = prev_jobs_by_id[job["id"]].get("first_seen", now_iso)
        else:
            job["first_seen"] = now_iso
        if job["id"] not in seen:
            new_jobs.append(job)

    current_jobs.sort(key=lambda j: (j["first_seen"], j["company"]), reverse=True)
    save_json(JOBS_FILE, {"updated_at": now_iso, "count": len(current_jobs), "jobs": current_jobs})

    if not seen:
        save_json(SEEN_FILE, sorted(j["id"] for j in current_jobs))
        print(f"Seeded {len(current_jobs)} entry-level roles.")
    elif new_jobs:
        send_email(new_jobs)
        seen.update(j["id"] for j in new_jobs)
        save_json(SEEN_FILE, sorted(seen))
        print(f"Sent alert for {len(new_jobs)} new roles.")
    else:
        print(f"No new roles. {len(current_jobs)} active roles synced to {JOBS_FILE}.")