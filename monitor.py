import json
import os
import smtplib
from email.message import EmailMessage
import requests

STATE_FILE = "seen_jobs.json"

# Target companies mapped to their ATS endpoints
GREENHOUSE_COMPANIES = ["stripe", "coinbase", "plaid", "block"]
ASHBY_COMPANIES = ["ramp"]

# Title & location filters (case-insensitive)
TITLE_KEYWORDS = ["software engineer", "test engineer", "sdet", "automation", "quality", "developer productivity", "infrastructure"]
EXCLUDE_KEYWORDS = ["staff", "principal", "director", "manager", "intern", "senior staff"]
LOCATION_KEYWORDS = ["united states", "san francisco", "bay area", "remote", "us", "california", "seattle", "new york"]

def load_seen():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            return set(json.load(f))
    return set()

def save_seen(seen_ids):
    with open(STATE_FILE, "w") as f:
        json.dump(sorted(list(seen_ids)), f, indent=2)

def matches_criteria(title, location):
    t = title.lower()
    loc = location.lower()
    if not any(k in t for k in TITLE_KEYWORDS):
        return False
    if any(k in t for k in EXCLUDE_KEYWORDS):
        return False
    if location and not any(k in loc for k in LOCATION_KEYWORDS):
        return False
    return True

def fetch_jobs():
    found = []
    # 1. Poll Greenhouse APIs
    for company in GREENHOUSE_COMPANIES:
        url = f"https://boards-api.greenhouse.io/v1/boards/{company}/jobs"
        resp = requests.get(url, timeout=15)
        if resp.status_code == 200:
            for job in resp.json().get("jobs", []):
                job_id = f"gh_{company}_{job['id']}"
                title = job.get("title", "")
                loc = job.get("location", {}).get("name", "")
                if matches_criteria(title, loc):
                    found.append((job_id, company.capitalize(), title, loc, job.get("absolute_url")))

    # 2. Poll Ashby APIs
    for company in ASHBY_COMPANIES:
        url = f"https://api.ashbyhq.com/posting-api/job-board/{company}"
        resp = requests.get(url, timeout=15)
        if resp.status_code == 200:
            for job in resp.json().get("jobs", []):
                job_id = f"ashby_{company}_{job['id']}"
                title = job.get("title", "")
                loc = job.get("location", "")
                if matches_criteria(title, loc):
                    found.append((job_id, company.capitalize(), title, loc, job.get("jobUrl")))
    return found

def send_email(new_jobs):
    user = os.environ["GMAIL_USER"]
    pw = os.environ["GMAIL_APP_PASSWORD"]

    msg = EmailMessage()
    msg["Subject"] = f"🚨 {len(new_jobs)} New Fintech Eng Role(s): {', '.join(set(j[1] for j in new_jobs))}"
    msg["From"] = user
    msg["To"] = "eduong226@gmail.com"

    body_lines = ["New matching roles detected just now:\n"]
    for _, company, title, loc, url in new_jobs:
        body_lines.append(f"• [{company}] {title} ({loc})\n  Apply: {url}\n")

    msg.set_content("\n".join(body_lines))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(user, pw)
        smtp.send_message(msg)

if __name__ == "__main__":
    seen = load_seen()
    current_jobs = fetch_jobs()
    new_jobs = [j for j in current_jobs if j[0] not in seen]

    # On first run, seed the file without spamming your inbox
    if not seen:
        save_seen({j[0] for j in current_jobs})
        print(f"Seeded {len(current_jobs)} existing roles.")
    elif new_jobs:
        send_email(new_jobs)
        for j in new_jobs:
            seen.add(j[0])
        save_seen(seen)
        print(f"Sent alert for {len(new_jobs)} new roles.")