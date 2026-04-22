# Job Digest

A Python script that runs daily, fetches job postings from target company career pages (Greenhouse, Lever, Ashby), filters them by keyword and location, and emails you a digest of new matches.

## Quick Start

```bash
# 1. Install dependencies
pip3 install -r requirements.txt

# 2. Create your local config from the template
cp config.example.yaml config.yaml

# 3. Configure email credentials (see Gmail Setup below)
#    Edit config.yaml — fill in sender_address, sender_password, recipient_address
#    OR set environment variables:
export JOB_DIGEST_EMAIL_ADDRESS="you@gmail.com"
export JOB_DIGEST_EMAIL_PASSWORD="abcd efgh ijkl mnop"  # App Password

# 3. Test run (prints email to terminal, doesn't send)
python3 job_digest.py --dry-run

# 4. Real run
python3 job_digest.py

# 5. Schedule daily at 9 AM
./setup_schedule.sh
```

## File Structure

```
jobsearch/
├── job_digest.py        # Main script
├── config.yaml          # All settings (companies, keywords, email, paths)
├── requirements.txt     # Python dependencies
├── setup_schedule.sh    # Installs launchd (macOS) or cron (Linux) job
├── README.md
├── data/
│   └── seen_jobs.json   # Auto-created; tracks jobs you've already seen
└── logs/
    └── job_digest.log   # Auto-created; log of each run
```

## Configuration

All settings live in `config.yaml`. You can edit it without touching the script.

### Adding Companies

Add entries under the appropriate API section:

```yaml
companies:
  greenhouse:
    - { name: "Acme Corp", board: "acmecorp" }  # board slug from their careers URL
  lever:
    - { name: "Initech", board: "initech" }
  ashby:
    - { name: "Globex", board: "globex" }
```

To find a company's board slug:
- **Greenhouse**: go to `boards.greenhouse.io/SLUG` — the SLUG is what you need
- **Lever**: go to `jobs.lever.co/SLUG`
- **Ashby**: go to `jobs.ashbyhq.com/SLUG`

### Editing Keywords / Locations

Edit the `keywords.positive`, `keywords.negative`, and `locations` lists in `config.yaml`.

## Gmail App Password Setup

Gmail requires an **App Password** (not your regular password) for SMTP access.

### Step-by-step

1. **Enable 2-Factor Authentication** (required first)
   - Go to [myaccount.google.com/security](https://myaccount.google.com/security)
   - Under "How you sign in to Google", click **2-Step Verification**
   - Follow the prompts to enable it

2. **Generate an App Password**
   - Go to [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords)
   - You may need to sign in again
   - Under "App name", type `Job Digest` (or anything descriptive)
   - Click **Create**
   - Google will show a 16-character password like `abcd efgh ijkl mnop`
   - **Copy it immediately** — you won't see it again

3. **Add it to config.yaml**
   ```yaml
   email:
     sender_address: "you@gmail.com"
     sender_password: "abcd efgh ijkl mnop"
     recipient_address: "you@gmail.com"
   ```
   Or use environment variables instead (more secure):
   ```bash
   export JOB_DIGEST_EMAIL_ADDRESS="you@gmail.com"
   export JOB_DIGEST_EMAIL_PASSWORD="abcd efgh ijkl mnop"
   ```

## Scheduling

### macOS (launchd)

`./setup_schedule.sh` creates a launchd agent that runs at 9:00 AM daily.

```bash
# Check if it's loaded
launchctl list | grep jobdigest

# Disable
launchctl unload ~/Library/LaunchAgents/com.jobdigest.daily.plist

# Re-enable
launchctl load ~/Library/LaunchAgents/com.jobdigest.daily.plist
```

If your Mac is asleep at 9 AM, the job runs when it next wakes up.

### Linux (cron)

`./setup_schedule.sh` adds a cron entry. Verify with `crontab -l`.

### Manual / one-off run

```bash
python3 job_digest.py             # send email
python3 job_digest.py --dry-run   # just print, don't email
```

## CLI Options

| Flag | Description |
|------|-------------|
| `--dry-run` | Print HTML email to stdout; don't send |
| `--config PATH` | Use an alternate config file |

## Resetting Seen Jobs

To get re-notified about all current postings, delete the seen-jobs file:

```bash
rm data/seen_jobs.json
```

The next run will treat every matching job as new.
