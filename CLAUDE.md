# Apollo → SignalHire → Google Sheets Pipeline

## Overview

This pipeline enriches contacts from Apollo.io with contact information from SignalHire, storing results in Google Sheets.

## Architecture (v7 - Dedup + Multi-Contact)

```
┌─────────────────────────────────────────────────────────────────────┐
│  CRON 1: Every 10 mins (:00, :10, :20...) - apollo_sync.py          │
│                                                                     │
│  1. Load skip_urls = Enriched URLs + Apollo URLs (dedup)            │
│  2. Fetch contacts from Apollo API                                  │
│  3. Filter: skip if LinkedIn in skip_urls                           │
│  4. For each new contact:                                           │
│     → Write to Apollo tab                                           │
│     → Trigger SignalHire API                                        │
│     → Update requestId in Apollo tab                                │
└─────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────┐
│  FLASK SERVER (always running) - callback_server.py                 │
│                                                                     │
│  Receive callback → Write to SignalHire tab → Return 200            │
│  Captures: 2 work emails, 2 personal emails, 3 phones               │
└─────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────┐
│  CRON 2: Every 10 mins offset (:05, :15, :25...) - merge.py         │
│                                                                     │
│  1. Find SignalHire rows older than 2 min (settled)                 │
│  2. Match with Apollo rows by requestId                             │
│  3. Write to Enriched tab (all emails + phones)                     │
│  4. Delete from both raw tabs                                       │
└─────────────────────────────────────────────────────────────────────┘
```

### Key Features
- **Dedup against both tabs**: Checks Enriched + Apollo to prevent re-triggering
- **Cron offset**: Jobs run 5 mins apart to avoid race conditions
- **Multi-contact capture**: Up to 2 work emails, 2 personal emails, 3 phones
- **Dynamic pagination**: Page offset calculated from Enriched count

## Key Files

| File | Purpose | Run As |
|------|---------|--------|
| `apollo_sync.py` | Fetches Apollo → dedup → writes to sheet → triggers SignalHire | Cron (*/10) |
| `callback_server.py` | Flask server - writes callbacks to SignalHire tab | systemd service |
| `merge.py` | Merges Apollo + SignalHire → Enriched, handles cleanup | Cron (5-55/10) |
| `clients/apollo.py` | Apollo API client with retry logic | - |
| `clients/signalhire.py` | SignalHire API client with retry + validation | - |
| `clients/sheets.py` | Google Sheets client with batch ops + retry | - |

## Google Sheets Structure

### Tab 1: "Apollo" (Pending - deleted after merge)
| Col | Field | Source |
|-----|-------|--------|
| A | RequestId | SignalHire API response |
| B | Timestamp | apollo_sync.py |
| C | Name | Apollo |
| D | Email | Apollo |
| E | LinkedIn URL | Apollo |
| F | Company | Apollo |
| G | Title | Apollo |

### Tab 2: "SignalHire" (Callback data - deleted after merge)
| Col | Field | Source |
|-----|-------|--------|
| A | RequestId | Callback header |
| B | Timestamp | callback_server.py |
| C | Work Email 1 | Callback |
| D | Work Email 2 | Callback |
| E | Personal Email 1 | Callback |
| F | Personal Email 2 | Callback |
| G | Phone 1 | Callback |
| H | Phone 2 | Callback |
| I | Phone 3 | Callback |
| J | Status | success/failure |

### Tab 3: "Enriched" (Final - append only)
| Col | Field |
|-----|-------|
| A | Timestamp |
| B | Name |
| C | Apollo Email |
| D | LinkedIn URL |
| E | Company |
| F | Title |
| G | Work Email 1 |
| H | Work Email 2 |
| I | Personal Email 1 |
| J | Personal Email 2 |
| K | Phone 1 |
| L | Phone 2 |
| M | Phone 3 |
| N | Status |

## Environment Variables (.env)

```
APOLLO_API_KEY=your_apollo_key
SIGNALHIRE_API_KEY=your_signalhire_key
GOOGLE_SHEET_ID=your_sheet_id
CALLBACK_URL=https://your-server-url/callback
```

## Usage

### Manual Execution

```bash
# 1. Start callback server (keep running)
python callback_server.py

# 2. Run Apollo sync
python apollo_sync.py              # Fetch + dedup + trigger
python apollo_sync.py --dry-run    # Preview

# 3. Run merge (after callbacks arrive, ~2 min)
python merge.py                    # Merge with 2-min buffer
python merge.py --no-buffer        # Merge immediately
python merge.py --dry-run          # Preview
```

### Cron Schedule (Production)

```bash
# Apollo sync - every 10 mins at :00, :10, :20, :30, :40, :50
*/10 * * * * cd /app/signalhire && /app/signalhire/venv/bin/python apollo_sync.py >> /var/log/apollo.log 2>&1

# Merge job - every 10 mins at :05, :15, :25, :35, :45, :55 (offset by 5 min)
5-55/10 * * * * cd /app/signalhire && /app/signalhire/venv/bin/python merge.py >> /var/log/merge.log 2>&1
```

### Systemd Service (callback_server.py)

```bash
# Service file: /etc/systemd/system/signalhire-callback.service
sudo systemctl start signalhire-callback
sudo systemctl status signalhire-callback
sudo systemctl restart signalhire-callback
```

## Deduplication Logic

The pipeline prevents duplicate processing by checking BOTH tabs:

```python
enriched_urls = sheets.get_enriched_linkedin_urls()  # Already processed
pipeline_urls = sheets.get_apollo_linkedin_urls()    # Currently in pipeline
skip_urls = enriched_urls | pipeline_urls            # Union - skip these
```

This prevents race conditions when apollo_sync and merge run simultaneously.

## Pagination

Page offset is calculated dynamically from Enriched count:

```python
enriched_count = len(enriched_urls)
page_offset = (enriched_count // 100) + 1  # 100 contacts per page
```

- 14 enriched → page 1
- 150 enriched → page 2
- 250 enriched → page 3

## Retry Logic (tenacity)

All API clients include retry with exponential backoff:

```python
@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=30),
    retry=retry_if_exception_type((RequestException, Timeout, ConnectionError))
)
```

## Troubleshooting

### Callbacks Not Arriving
- Check: `sudo systemctl status signalhire-callback`
- Verify CALLBACK_URL in .env
- Check callback_log.json

### Duplicates in Enriched
- Ensure crons are offset (not running at same minute)
- Check dedup is working: should show "X enriched + Y in pipeline = Z to skip"

### Rate Limit Errors
- Retry logic handles automatically
- If persistent, wait 60 seconds

## Server Details

- **Server**: apollo-cron (EC2)
- **App path**: /app/signalhire
- **Logs**: /var/log/apollo.log, /var/log/merge.log
- **Callback URL**: http://13.201.74.226:5000/callback
