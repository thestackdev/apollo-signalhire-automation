# Apollo → SignalHire → Google Sheets Pipeline

Enriches contacts from Apollo.io with contact information from SignalHire, storing results in Google Sheets.

## Architecture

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

## Setup

### Prerequisites

- Python 3.8+
- Google Cloud project with Sheets API enabled
- Apollo.io API key
- SignalHire API key

### Installation

```bash
# Clone the repository
git clone <repo-url>
cd signalhire

# Create virtual environment
python -m venv venv
source venv/bin/activate  # Linux/Mac
# or: venv\Scripts\activate  # Windows

# Install dependencies
pip install -r requirements.txt
```

### Configuration

1. Copy `.env.example` to `.env` and fill in your credentials:

```
APOLLO_API_KEY=your_apollo_key
SIGNALHIRE_API_KEY=your_signalhire_key
GOOGLE_SHEET_ID=your_sheet_id
CALLBACK_URL=https://your-server-url/callback
```

2. Place your Google service account `credentials.json` in the project root.

3. Create a Google Sheet with three tabs: "Apollo", "SignalHire", "Enriched"

## Usage

### Manual Execution

```bash
# 1. Start callback server (keep running)
python callback_server.py

# 2. Run Apollo sync
python apollo_sync.py              # Fetch + dedup + trigger
python apollo_sync.py --dry-run    # Preview only

# 3. Run merge (after callbacks arrive, ~2 min)
python merge.py                    # Merge with 2-min buffer
python merge.py --no-buffer        # Merge immediately
python merge.py --dry-run          # Preview only
```

### Production (Cron + Systemd)

```bash
# Apollo sync - every 10 mins at :00, :10, :20, :30, :40, :50
*/10 * * * * cd /app/signalhire && /app/signalhire/venv/bin/python apollo_sync.py >> /var/log/apollo.log 2>&1

# Merge job - every 10 mins at :05, :15, :25, :35, :45, :55
5-55/10 * * * * cd /app/signalhire && /app/signalhire/venv/bin/python merge.py >> /var/log/merge.log 2>&1
```

Callback server runs as a systemd service:
```bash
sudo systemctl start signalhire-callback
sudo systemctl status signalhire-callback
```

## Project Structure

| File | Purpose |
|------|---------|
| `apollo_sync.py` | Fetches Apollo contacts, dedup, triggers SignalHire |
| `callback_server.py` | Flask server handling SignalHire callbacks |
| `merge.py` | Merges Apollo + SignalHire data into Enriched tab |
| `clients/apollo.py` | Apollo API client |
| `clients/signalhire.py` | SignalHire API client |
| `clients/sheets.py` | Google Sheets client |

## Google Sheets Structure

### Apollo Tab (temporary)
RequestId, Timestamp, Name, Email, LinkedIn URL, Company, Title

### SignalHire Tab (temporary)
RequestId, Timestamp, Work Email 1-2, Personal Email 1-2, Phone 1-3, Status

### Enriched Tab (final)
Timestamp, Name, Apollo Email, LinkedIn URL, Company, Title, Work Email 1-2, Personal Email 1-2, Phone 1-3, Status

## Troubleshooting

**Callbacks not arriving:**
- Check callback server: `sudo systemctl status signalhire-callback`
- Verify `CALLBACK_URL` in `.env`
- Check `callback_log.json`

**Duplicates in Enriched:**
- Ensure crons are offset (not running at same minute)
- Verify dedup logs show correct counts

**Rate limit errors:**
- Retry logic handles automatically
- If persistent, wait 60 seconds
