#!/usr/bin/env python3
"""
Job Digest — daily email digest of new job postings from target companies.

Fetches jobs from Greenhouse, Lever, and Ashby public APIs, filters by
keyword and location, tracks seen jobs in a JSON file, and sends an
HTML email digest via Gmail SMTP.

Usage:
    python3 job_digest.py                   # normal run
    python3 job_digest.py --dry-run         # skip sending email, print to stdout
    python3 job_digest.py --config alt.yaml # use alternate config
"""

import argparse
import datetime as dt
import html as html_mod
import json
import logging
import os
import re
import smtplib
import sys
import time
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Optional

import requests
import yaml

# ---------------------------------------------------------------------------
# Globals
# ---------------------------------------------------------------------------
SCRIPT_DIR = Path(__file__).resolve().parent
logger = logging.getLogger("job_digest")

# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def load_config(config_path: Path) -> dict:
    with open(config_path) as f:
        cfg = yaml.safe_load(f)

    # Allow env-var overrides for secrets
    email = cfg.get("email", {})
    email["sender_address"] = (
        os.environ.get("JOB_DIGEST_EMAIL_ADDRESS") or email.get("sender_address") or ""
    )
    email["sender_password"] = (
        os.environ.get("JOB_DIGEST_EMAIL_PASSWORD") or email.get("sender_password") or ""
    )
    if not email.get("recipient_address"):
        email["recipient_address"] = email["sender_address"]
    cfg["email"] = email
    return cfg


# ---------------------------------------------------------------------------
# Seen-jobs tracker
# ---------------------------------------------------------------------------

def load_seen(path: Path) -> set:
    if path.exists():
        with open(path) as f:
            return set(json.load(f))
    return set()


def save_seen(path: Path, seen: set):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump(sorted(seen), f, indent=2)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def strip_html(text: str, max_chars: int = 500) -> str:
    """Strip HTML tags from *text* and return a truncated plain-text snippet."""
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_mod.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rsplit(" ", 1)[0] + "…"
    return text


# ---------------------------------------------------------------------------
# API fetchers
# ---------------------------------------------------------------------------

def fetch_greenhouse(board: str, company_name: str) -> list[dict]:
    """Fetch all jobs from a Greenhouse job board."""
    url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"
    try:
        resp = requests.get(url, timeout=30)
        resp.raise_for_status()
    except requests.RequestException as e:
        logger.warning("Greenhouse %s (%s): %s", company_name, board, e)
        return []

    jobs = []
    for j in resp.json().get("jobs", []):
        departments = [d["name"] for d in j.get("departments", []) if d.get("name")]
        desc = strip_html(j.get("content", ""))
        jobs.append({
            "id": f"gh-{board}-{j['id']}",
            "title": j.get("title", ""),
            "url": j.get("absolute_url", ""),
            "location": (j.get("location") or {}).get("name", ""),
            "department": ", ".join(departments),
            "date": (j.get("updated_at") or "")[:10],
            "company": company_name,
            "description": desc,
        })
    logger.info("Greenhouse %s: fetched %d jobs", company_name, len(jobs))
    return jobs


def fetch_lever(board: str, company_name: str) -> list[dict]:
    """Fetch all jobs from a Lever job board (handles pagination)."""
    all_jobs: list[dict] = []
    skip = 0
    limit = 100

    while True:
        url = f"https://api.lever.co/v0/postings/{board}?mode=json&skip={skip}&limit={limit}"
        try:
            resp = requests.get(url, timeout=30)
            resp.raise_for_status()
        except requests.RequestException as e:
            logger.warning("Lever %s (%s): %s", company_name, board, e)
            break

        batch = resp.json()
        if not batch:
            break

        for j in batch:
            cats = j.get("categories", {})
            created_ms = j.get("createdAt", 0)
            date_str = ""
            if created_ms:
                date_str = dt.datetime.utcfromtimestamp(created_ms / 1000).strftime("%Y-%m-%d")
            desc = strip_html(j.get("descriptionPlain", "") or j.get("description", ""))
            all_jobs.append({
                "id": f"lever-{board}-{j['id']}",
                "title": j.get("text", ""),
                "url": j.get("hostedUrl", ""),
                "location": cats.get("location", ""),
                "department": cats.get("department", ""),
                "date": date_str,
                "company": company_name,
                "description": desc,
            })

        if len(batch) < limit:
            break
        skip += limit
        time.sleep(0.25)  # be polite

    logger.info("Lever %s: fetched %d jobs", company_name, len(all_jobs))
    return all_jobs


def fetch_ashby(board: str, company_name: str) -> list[dict]:
    """Fetch all jobs from an Ashby job board."""
    url = f"https://api.ashbyhq.com/posting-api/job-board/{board}"
    try:
        resp = requests.get(url, timeout=30)
        resp.raise_for_status()
    except requests.RequestException as e:
        logger.warning("Ashby %s (%s): %s", company_name, board, e)
        return []

    jobs = []
    for j in resp.json().get("jobs", []):
        date_str = (j.get("publishedAt") or "")[:10]
        location = j.get("location") or ""
        # Include secondary locations
        for sec in j.get("secondaryLocations", []):
            sec_loc = sec.get("location", "")
            if sec_loc:
                location += f" / {sec_loc}"
        desc = strip_html(j.get("descriptionPlain", "") or j.get("descriptionHtml", ""))
        jobs.append({
            "id": f"ashby-{board}-{j['id']}",
            "title": j.get("title", ""),
            "url": j.get("jobUrl", ""),
            "location": location,
            "department": j.get("department", "") or "",
            "date": date_str,
            "company": company_name,
            "description": desc,
        })
    logger.info("Ashby %s: fetched %d jobs", company_name, len(jobs))
    return jobs


# ---------------------------------------------------------------------------
# Filtering
# ---------------------------------------------------------------------------

def matches_keywords(job: dict, positive: list[str], negative: list[str]) -> bool:
    """Return True if the job title+department matches positive keywords and not negative."""
    text = f"{job['title']} {job['department']}".lower()

    if not any(kw.lower() in text for kw in positive):
        return False
    if any(kw.lower() in text for kw in negative):
        return False
    return True


def matches_location(job: dict, locations: list[str]) -> bool:
    """Return True if the job location matches any allowed location (or is empty)."""
    loc = job["location"].lower()
    if not loc:
        return True  # no location specified — include it
    return any(allowed.lower() in loc for allowed in locations)


def filter_jobs(jobs: list[dict], cfg: dict) -> list[dict]:
    kw = cfg.get("keywords", {})
    positive = kw.get("positive", [])
    negative = kw.get("negative", [])
    locations = cfg.get("locations", [])

    return [
        j for j in jobs
        if matches_keywords(j, positive, negative)
        and matches_location(j, locations)
    ]


# ---------------------------------------------------------------------------
# Resume portfolio loader
# ---------------------------------------------------------------------------

# Map filename fragments to human-readable resume labels
RESUME_LABELS = {
    "TPMOAI":        "Tech Policy / PM / Operations — AI",
    "RSP":           "Responsible AI / Safety Policy",
    "PublicPolicy":  "Public Policy",
    "IAPS":          "International Affairs / Policy / Security",
    "Atlassian_APM": "Associate Product Manager",
    "McKinsey":      "Consulting / Strategy",
    "GooglePA":      "Google Public Affairs",
    "Mercor":        "General / Mercor",
    "GE":            "Government / Energy",
    "MSIM":          "Morgan Stanley Investment Management",
}


def _label_for_resume(filename: str) -> str:
    """Derive a human-readable label from the resume filename."""
    for fragment, label in RESUME_LABELS.items():
        if fragment in filename:
            return label
    # Fall back to the filename stem cleaned up
    return Path(filename).stem.replace("_", " ")


def load_resume_portfolio(resume_dir: Path) -> dict[str, str]:
    """Read all resume PDFs from *resume_dir* and return {label: text}.

    Only loads the most recent version of each resume type (by date
    fragment in the filename, e.g. ``2.26``).  Non-resume PDFs
    (transcripts, cover letters) are skipped.
    """
    try:
        from pypdf import PdfReader
    except ImportError:
        logger.warning("pypdf not installed — cannot load resumes.")
        return {}

    if not resume_dir.is_dir():
        logger.warning("Resume directory not found: %s", resume_dir)
        return {}

    portfolio: dict[str, str] = {}
    for pdf_path in sorted(resume_dir.glob("*.pdf")):
        name = pdf_path.name
        # Skip cover letters, transcripts, writing samples
        lower = name.lower()
        if any(skip in lower for skip in ("coverletter", "cover_letter",
                                           "transcript", "writing")):
            continue
        # Must contain "resume" or a known label key in filename
        if "resume" not in lower and not any(k.lower() in lower for k in RESUME_LABELS):
            continue

        label = _label_for_resume(name)
        try:
            reader = PdfReader(pdf_path)
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
            text = text.strip()
            if text:
                portfolio[label] = text
                logger.info("Loaded resume: %s (%s)", label, name)
        except Exception as exc:
            logger.warning("Failed to read %s: %s", name, exc)

    logger.info("Resume portfolio: %d variants loaded", len(portfolio))
    return portfolio


# ---------------------------------------------------------------------------
# Claude-powered fit assessment
# ---------------------------------------------------------------------------

def assess_jobs_batch(
    jobs: list[dict],
    portfolio: dict[str, str],
    model: str,
    api_key: str,
    batch_size: int = 10,
) -> dict[str, dict]:
    """Score each job's fit and recommend a resume variant.

    Returns a dict keyed by job ``id`` with values::

        {"fit_score": int, "best_resume": str, "suggestion": str}
    """
    try:
        import anthropic
    except ImportError:
        logger.warning("anthropic SDK not installed — skipping assessment.")
        return {}

    client = anthropic.Anthropic(api_key=api_key)

    # Build the portfolio section once
    resume_block = "\n\n---\n\n".join(
        f"### Resume variant: {label}\n{text}" for label, text in portfolio.items()
    )
    resume_labels_list = ", ".join(f'"{l}"' for l in portfolio)

    results: dict[str, dict] = {}

    for i in range(0, len(jobs), batch_size):
        batch = jobs[i : i + batch_size]
        jobs_block = "\n\n---\n\n".join(
            f"### Job {idx+1} (id: {j['id']})\n"
            f"**Title:** {j['title']}\n"
            f"**Company:** {j['company']}\n"
            f"**Department:** {j.get('department', '')}\n"
            f"**Location:** {j.get('location', '')}\n"
            f"**Description:** {j.get('description', '')}"
            for idx, j in enumerate(batch)
        )

        prompt = f"""You are a brutally honest career advisor. You have the candidate's resume portfolio below and a batch of job postings.

For EACH job, evaluate how realistically the candidate could land this role and which resume variant they should submit.

SCORING RULES — be harsh and realistic:
- 9-10: Nearly perfect match — right experience type, right seniority, meets all key requirements
- 7-8: Strong match — relevant background, meets most requirements, minor gaps only
- 5-6: Moderate match — some relevant skills but notable gaps (e.g. missing 1-2 key qualifications)
- 3-4: Stretch — significant gaps in experience type, seniority, or hard requirements
- 1-2: Poor fit — fundamentally different career track, far too senior/junior, or missing critical qualifications

AUTOMATIC PENALTIES (these should cap the score):
- If the role requires 8+ years of experience the candidate doesn't have → cap at 4
- If the role requires 5+ years of specific domain experience the candidate lacks → cap at 5
- If the title starts with "Senior", "Staff", "Principal", "Director", "VP", "Head of" and the candidate's experience level doesn't match → cap at 4
- If the role requires specific credentials (PhD, JD, clearance, certifications) the candidate lacks → cap at 3
- If the role is primarily a software/ML engineering role → cap at 2

Return ONLY a JSON array (no markdown fences) with one object per job, in the same order. Each object must have exactly these keys:
- "id": the job id string (from the input)
- "fit_score": integer 1-10 (10 = perfect fit)
- "best_resume": one of [{resume_labels_list}]
- "suggestion": 1-2 sentence tailoring tip for that resume to better match this specific role

## Candidate's Resume Portfolio
{resume_block}

## Job Postings
{jobs_block}"""

        try:
            response = client.messages.create(
                model=model,
                max_tokens=4096,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = response.content[0].text.strip()
            # Strip markdown fences if present
            if raw.startswith("```"):
                raw = re.sub(r"^```\w*\n?", "", raw)
                raw = re.sub(r"\n?```$", "", raw)
            assessments = json.loads(raw)
            for a in assessments:
                results[a["id"]] = {
                    "fit_score": int(a.get("fit_score", 0)),
                    "best_resume": a.get("best_resume", ""),
                    "suggestion": a.get("suggestion", ""),
                }
            logger.info(
                "Assessed batch %d–%d (%d jobs)",
                i + 1, i + len(batch), len(batch),
            )
        except Exception as exc:
            logger.warning("Assessment API error on batch %d: %s", i // batch_size + 1, exc)

        # Small delay between batches to stay polite
        if i + batch_size < len(jobs):
            time.sleep(1)

    return results


# ---------------------------------------------------------------------------
# HTML email builder
# ---------------------------------------------------------------------------

def _score_badge(score: int) -> str:
    """Return an inline HTML badge for a fit score."""
    if score >= 8:
        bg, fg = "#c6f6d5", "#22543d"
    elif score >= 5:
        bg, fg = "#fefcbf", "#744210"
    else:
        bg, fg = "#e2e8f0", "#4a5568"
    return (
        f'<span style="display:inline-block; min-width:28px; text-align:center; '
        f'padding:2px 8px; border-radius:12px; font-weight:700; font-size:13px; '
        f'background:{bg}; color:{fg};">{score}</span>'
    )


def build_email_html(
    new_jobs: list[dict],
    run_date: str,
    assessments: Optional[dict] = None,
) -> str:
    """Build a clean HTML email body with jobs grouped by company.

    If *assessments* is provided, adds a Fit column, assessment details,
    and sorts jobs by fit score (highest first) within each company group.
    """
    has_scores = bool(assessments)

    # Group by company
    by_company: dict[str, list[dict]] = {}
    for j in new_jobs:
        by_company.setdefault(j["company"], []).append(j)

    col_count = 5 if has_scores else 4

    rows = []
    for company in sorted(by_company):
        rows.append(f"""
        <tr>
          <td colspan="{col_count}" style="background:#f0f4f8; padding:10px 14px; font-size:16px;
              font-weight:bold; color:#1a365d; border-bottom:2px solid #cbd5e0;">
            {company}
          </td>
        </tr>""")

        # Sort by fit score (desc) if available, else alphabetically by title
        company_jobs = by_company[company]
        if has_scores:
            company_jobs.sort(
                key=lambda x: assessments.get(x["id"], {}).get("fit_score", 0),
                reverse=True,
            )
        else:
            company_jobs.sort(key=lambda x: x["title"])

        for j in company_jobs:
            a = (assessments or {}).get(j["id"])

            # Fit column
            fit_cell = ""
            if has_scores:
                score = a["fit_score"] if a else 0
                fit_cell = f"""
          <td style="padding:8px 14px; border-bottom:1px solid #e2e8f0; text-align:center;">
            {_score_badge(score)}
          </td>"""

            # Assessment detail row (spans all columns)
            detail_row = ""
            if a:
                detail_row = f"""
        <tr>
          <td colspan="{col_count}" style="padding:4px 14px 10px 28px; border-bottom:1px solid #e2e8f0;
              font-size:12px; color:#4a5568; line-height:1.5;">
            <strong>Resume:</strong> {a['best_resume']}<br>
            <strong>Tip:</strong> {a['suggestion']}
          </td>
        </tr>"""

            rows.append(f"""
        <tr>
          <td style="padding:8px 14px; border-bottom:{'0' if detail_row else '1'}px solid #e2e8f0;">
            <a href="{j['url']}" style="color:#2b6cb0; text-decoration:none; font-weight:500;">
              {j['title']}
            </a>
          </td>
          <td style="padding:8px 14px; border-bottom:{'0' if detail_row else '1'}px solid #e2e8f0; color:#4a5568;">
            {j['department'] or '—'}
          </td>
          <td style="padding:8px 14px; border-bottom:{'0' if detail_row else '1'}px solid #e2e8f0; color:#4a5568;">
            {j['location'] or '—'}
          </td>
          <td style="padding:8px 14px; border-bottom:{'0' if detail_row else '1'}px solid #e2e8f0; color:#718096; white-space:nowrap;">
            {j['date'] or '—'}
          </td>{fit_cell}
        </tr>{detail_row}""")

    table_rows = "\n".join(rows)

    # Optional legend
    legend = ""
    if has_scores:
        legend = """
  <p style="color:#4a5568; font-size:12px; margin-top:0; margin-bottom:16px;">
    <strong>Fit score:</strong>
    <span style="background:#c6f6d5; color:#22543d; padding:1px 7px; border-radius:10px; font-weight:700;">8-10</span> strong match &nbsp;
    <span style="background:#fefcbf; color:#744210; padding:1px 7px; border-radius:10px; font-weight:700;">5-7</span> moderate &nbsp;
    <span style="background:#e2e8f0; color:#4a5568; padding:1px 7px; border-radius:10px; font-weight:700;">1-4</span> stretch
  </p>"""

    fit_header = ""
    if has_scores:
        fit_header = '<th style="padding:8px 14px; text-align:center;">Fit</th>'

    return f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
             color:#2d3748; margin:0; padding:20px; background:#ffffff;">
  <h2 style="color:#1a202c; margin-bottom:4px;">Job Digest &mdash; {run_date}</h2>
  <p style="color:#718096; margin-top:0;">{len(new_jobs)} new role{'s' if len(new_jobs) != 1 else ''} found</p>
  {legend}
  <table style="width:100%; border-collapse:collapse; font-size:14px;">
    <tr style="background:#edf2f7; text-transform:uppercase; font-size:12px; color:#4a5568;">
      <th style="padding:8px 14px; text-align:left;">Title</th>
      <th style="padding:8px 14px; text-align:left;">Department</th>
      <th style="padding:8px 14px; text-align:left;">Location</th>
      <th style="padding:8px 14px; text-align:left;">Date</th>
      {fit_header}
    </tr>
    {table_rows}
  </table>

  <p style="color:#a0aec0; font-size:12px; margin-top:24px;">
    Generated by job_digest.py &middot; {run_date}
  </p>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Email sender
# ---------------------------------------------------------------------------

def send_email(html: str, subject: str, cfg: dict):
    email_cfg = cfg["email"]
    sender = email_cfg["sender_address"]
    password = email_cfg["sender_password"]
    recipient = email_cfg["recipient_address"]
    smtp_server = email_cfg.get("smtp_server", "smtp.gmail.com")
    smtp_port = email_cfg.get("smtp_port", 587)

    if not sender or not password:
        logger.error("Email credentials not configured. Set them in config.yaml or env vars.")
        sys.exit(1)

    msg = MIMEMultipart("alternative")
    msg["From"] = sender
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.attach(MIMEText(html, "html"))

    with smtplib.SMTP(smtp_server, smtp_port) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(sender, password)
        server.sendmail(sender, recipient, msg.as_string())

    logger.info("Email sent to %s", recipient)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Daily job posting digest")
    parser.add_argument("--config", default=str(SCRIPT_DIR / "config.yaml"),
                        help="Path to config YAML file")
    parser.add_argument("--dry-run", action="store_true",
                        help="Don't send email; print HTML to stdout")
    args = parser.parse_args()

    # Load .env file if present (for ANTHROPIC_API_KEY, etc.)
    try:
        from dotenv import load_dotenv
        load_dotenv(SCRIPT_DIR / ".env")
    except ImportError:
        pass

    config_path = Path(args.config).resolve()
    cfg = load_config(config_path)

    # Resolve relative paths against config file location
    config_dir = config_path.parent
    paths = cfg.get("paths", {})
    seen_path = config_dir / paths.get("seen_jobs", "data/seen_jobs.json")
    log_path = config_dir / paths.get("log_file", "logs/job_digest.log")

    # Set up logging
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-8s  %(message)s",
        handlers=[
            logging.FileHandler(log_path),
            logging.StreamHandler(sys.stdout),
        ],
    )

    run_date = dt.date.today().isoformat()
    logger.info("=== Job Digest run started (%s) ===", run_date)

    # --- Fetch all jobs ---
    all_jobs: list[dict] = []
    companies = cfg.get("companies", {})

    for co in companies.get("greenhouse", []):
        all_jobs.extend(fetch_greenhouse(co["board"], co["name"]))

    for co in companies.get("lever", []):
        all_jobs.extend(fetch_lever(co["board"], co["name"]))

    for co in companies.get("ashby", []):
        all_jobs.extend(fetch_ashby(co["board"], co["name"]))

    logger.info("Total jobs fetched across all boards: %d", len(all_jobs))

    # --- Filter ---
    matched = filter_jobs(all_jobs, cfg)
    logger.info("Jobs matching keyword + location filters: %d", len(matched))

    # --- Deduplicate against seen ---
    seen = load_seen(seen_path)
    new_jobs = [j for j in matched if j["id"] not in seen]
    logger.info("New (unseen) matching jobs: %d", len(new_jobs))

    # --- Mark all matched jobs as seen (even if not new, in case IDs reappear) ---
    for j in matched:
        seen.add(j["id"])
    save_seen(seen_path, seen)

    # --- Build + send digest ---
    if not new_jobs:
        logger.info("No new jobs today. Skipping email.")
        print("No new matching jobs found.")
        return

    # --- Fit assessment (optional) ---
    assessments: Optional[dict] = None
    assess_cfg = cfg.get("assessment", {})
    if assess_cfg.get("enabled", False):
        api_key = (
            os.environ.get("ANTHROPIC_API_KEY")
            or assess_cfg.get("api_key")
            or ""
        )
        if not api_key:
            logger.warning(
                "Assessment enabled but ANTHROPIC_API_KEY not set — skipping fit scoring."
            )
        else:
            resume_dir = config_dir / assess_cfg.get("resume_dir", "Resumes and Cover Letters")
            portfolio = load_resume_portfolio(resume_dir)
            if portfolio:
                model = assess_cfg.get("model", "claude-sonnet-4-5-20250929")
                assessments = assess_jobs_batch(new_jobs, portfolio, model, api_key)
                if assessments:
                    logger.info("Fit assessment complete: %d jobs scored", len(assessments))
                else:
                    logger.warning("Fit assessment returned no results.")
            else:
                logger.warning("No resumes loaded — skipping fit scoring.")

    subject = f"Job Digest: {len(new_jobs)} new role{'s' if len(new_jobs) != 1 else ''} — {run_date}"
    html = build_email_html(new_jobs, run_date, assessments=assessments)

    if args.dry_run:
        print(html)
        logger.info("Dry run — email not sent.")
    else:
        send_email(html, subject, cfg)

    logger.info("=== Run complete ===")


if __name__ == "__main__":
    main()
