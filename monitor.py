import json
import os
import re
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
import requests

SEEN_FILE = "seen_jobs.json"
JOBS_FILE = "jobs.json"
HEADERS = {"User-Agent": "fintech-job-watcher/2.0"}

GREENHOUSE_COMPANIES = ["stripe", "coinbase", "block", "robinhood", "affirm", "brex", "chime", "gusto"]
LEVER_COMPANIES = ["plaid"]
ASHBY_COMPANIES = ["ramp", "mercury", "moderntreasury"]

TITLE_INCLUDE = [
    "software engineer", "software developer", "test engineer", "sdet",
    "automation engineer", "quality engineer", "backend engineer",
    "frontend engineer", "full stack", "fullstack", "new grad",
    "developer productivity", "infrastructure engineer"
]

# Word-boundary regex to block mid/senior/management levels without false positives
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


def load_json(path, default):
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def matches_criteria(title, location):
    t = title.lower()
    loc = (location or "").lower()
    if not any(k in t for k in TITLE_INCLUDE):
        return False
    if SENIORITY_EXCLUDE_RE.search(title):
        return False
    if loc and not any(k in loc for k in LOCATION_INCLUDE):
        return False
    return True


def fetch_jobs():
    found = []

    # 1. Greenhouse
    for slug in GREENHOUSE_COMPANIES:
        try:
            r = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", headers=HEADERS, timeout=15)
            if r.status_code != 200:
                print(f"[WARN] Greenhouse {slug}: HTTP {r.status_code}")
                continue
            for job in r.json().get("jobs", []):
                title = job.get("title", "")
                loc = job.get("location", {}).get("name", "")
                if matches_criteria(title, loc):
                    found.append({
                        "id": f"gh_{slug}_{job['id']}",
                        "company": slug.capitalize(),
                        "title": title,
                        "location": loc or "Unspecified",
                        "url": job.get("absolute_url", ""),
                    })
        except Exception as e:
            print(f"[ERR] Greenhouse {slug}: {e}")

    # 2. Lever
    for slug in LEVER_COMPANIES:
        try:
            r = requests.get(f"https://api.lever.co/v0/postings/{slug}?mode=json", headers=HEADERS, timeout=15)
            if r.status_code != 200:
                print(f"[WARN] Lever {slug}: HTTP {r.status_code}")
                continue
            for job in r.json():
                title = job.get("text", "")
                loc = job.get("categories", {}).get("location", "")
                if matches_criteria(title, loc):
                    found.append({
                        "id": f"lever_{slug}_{job['id']}",
                        "company": slug.capitalize(),
                        "title": title,
                        "location": loc or "Unspecified",
                        "url": job.get("hostedUrl", ""),
                    })
        except Exception as e:
            print(f"[ERR] Lever {slug}: {e}")

    # 3. Ashby
    for slug in ASHBY_COMPANIES:
        try:
            r = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", headers=HEADERS, timeout=15)
            if r.status_code != 200:
                print(f"[WARN] Ashby {slug}: HTTP {r.status_code}")
                continue
            display_name = "Modern Treasury" if slug == "moderntreasury" else slug.capitalize()
            for job in r.json().get("jobs", []):
                title = job.get("title", "")
                loc = job.get("location", "")
                if matches_criteria(title, loc):
                    found.append({
                        "id": f"ashby_{slug}_{job['id']}",
                        "company": display_name,
                        "title": title,
                        "location": loc or "Unspecified",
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

    lines = ["New entry-level / early-career roles found in the last 6 hours:\n"]
    for j in new_jobs:
        lines.append(f"• [{j['company']}] {j['title']} ({j['location']})\n  Apply: {j['url']}\n")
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

    # Sort newest-discovered roles to the top for the UI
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