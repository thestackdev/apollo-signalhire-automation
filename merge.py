#!/usr/bin/env python3
"""
Merge Job - Merges Apollo + SignalHire data into Enriched tab.

v3 - File-based callbacks:
1. Reads callbacks from callbacks.jsonl file (0 API calls)
2. Loads Apollo data from sheet (1 API call)
3. Matches records in memory (0 API calls)
4. Batch writes to Enriched (1 API call)
5. Batch clears Apollo rows (1 API call)
6. Removes processed entries from callbacks file (0 API calls)

Total: 3 API calls regardless of row count

Usage:
    python merge.py                  # Run merge with buffer
    python merge.py --dry-run        # Preview without making changes
    python merge.py --no-buffer      # Merge all callbacks immediately

Schedule via cron (every 5 mins, offset from apollo sync):
    5-55/10 * * * * cd /app && python merge.py >> /var/log/merge.log 2>&1
"""
import os
import sys
import json
import argparse
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Dict
from dotenv import load_dotenv

from clients.sheets import SheetsClient

load_dotenv()

# Project root for file paths
PROJECT_ROOT = Path(__file__).parent.resolve()

# Callbacks file (shared with callback_server.py)
CALLBACKS_FILE = PROJECT_ROOT / "callbacks.jsonl"

# Wait 2 minutes after callback before merging (buffer time)
MERGE_BUFFER_MINUTES = 2


def load_callbacks_from_file() -> List[Dict]:
    """Load all callbacks from JSONL file."""
    callbacks = []
    if not CALLBACKS_FILE.exists():
        return callbacks

    with open(CALLBACKS_FILE, "r") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    callbacks.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return callbacks


def save_callbacks_to_file(callbacks: List[Dict]):
    """Save callbacks back to JSONL file (overwrites)."""
    with open(CALLBACKS_FILE, "w") as f:
        for record in callbacks:
            f.write(json.dumps(record) + "\n")


def is_old_enough(row: dict, minutes: int) -> bool:
    """Check if row timestamp is older than specified minutes."""
    try:
        timestamp = datetime.fromisoformat(row.get("timestamp", ""))
        cutoff = datetime.now() - timedelta(minutes=minutes)
        return timestamp <= cutoff
    except (ValueError, TypeError):
        # Invalid timestamp, include it (old format)
        return True


def main():
    parser = argparse.ArgumentParser(
        description="Merge Apollo + SignalHire data to Enriched tab"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview what would be merged without making changes"
    )
    parser.add_argument(
        "--no-buffer",
        action="store_true",
        help="Merge all callbacks immediately (ignore buffer time)"
    )
    args = parser.parse_args()

    # Load configuration
    sheet_id = os.getenv("GOOGLE_SHEET_ID")

    if not sheet_id:
        print("Error: GOOGLE_SHEET_ID not set in .env")
        sys.exit(1)

    print(f"[Merge] Started at {datetime.now().isoformat()}")

    # Step 1: Load callbacks from file (0 API calls)
    print("[Merge] Loading callbacks from file...")
    all_callbacks = load_callbacks_from_file()
    print(f"[Merge] Loaded {len(all_callbacks)} callbacks from {CALLBACKS_FILE.name}")

    if not all_callbacks:
        print("[Merge] No callbacks to process")
        print(f"\n[Merge] Finished at {datetime.now().isoformat()}")
        return

    # Step 2: Filter by age if buffer is enabled (in memory, 0 API calls)
    if args.no_buffer:
        print("[Merge] No buffer mode - processing all callbacks")
        eligible_callbacks = all_callbacks
    else:
        print(f"[Merge] Filtering callbacks older than {MERGE_BUFFER_MINUTES} minutes...")
        eligible_callbacks = [r for r in all_callbacks if is_old_enough(r, MERGE_BUFFER_MINUTES)]

    if not eligible_callbacks:
        print("[Merge] No callbacks eligible for merge (all too recent)")
        print(f"\n[Merge] Finished at {datetime.now().isoformat()}")
        return

    print(f"[Merge] Found {len(eligible_callbacks)} callback(s) eligible for merge")

    # Initialize sheets client (only now, after we know we have work to do)
    sheets = SheetsClient(
        credentials_file="credentials.json",
        sheet_id=sheet_id
    )

    # Step 3: Load Apollo data (1 API call)
    print("[Merge] Loading Apollo data...")
    apollo_dict = sheets.get_all_apollo_rows_as_dict()
    print(f"[Merge] Loaded {len(apollo_dict)} Apollo rows")

    # Step 4: Match records in memory (0 API calls)
    to_merge = []  # List of (apollo_data, callback_data) tuples
    apollo_rows_to_clear = []
    processed_request_ids = set()
    no_match = 0

    for callback in eligible_callbacks:
        request_id = callback.get("request_id", "")

        # Skip duplicates in the file
        if request_id in processed_request_ids:
            continue

        if request_id in apollo_dict:
            apollo_row = apollo_dict[request_id]
            to_merge.append((apollo_row, callback))
            apollo_rows_to_clear.append(apollo_row["row_number"])
            processed_request_ids.add(request_id)
        else:
            no_match += 1

    print(f"[Merge] Matched {len(to_merge)} rows, {no_match} without Apollo match")

    if not to_merge:
        print("[Merge] Nothing to merge")
        print(f"\n[Merge] Finished at {datetime.now().isoformat()}")
        return

    # Dry run mode
    if args.dry_run:
        for apollo_row, callback in to_merge:
            name = apollo_row.get("name", "Unknown")
            request_id = callback.get("request_id", "")
            status = callback.get("status", "")
            print(f"  {request_id}: {name} ({status}) [DRY RUN]")
        print(f"\n[Merge] [DRY RUN] Would merge {len(to_merge)} rows")
        print(f"[Merge] Finished at {datetime.now().isoformat()}")
        return

    # Step 5: Batch write to Enriched (1 API call)
    print(f"[Merge] Writing {len(to_merge)} records to Enriched tab...")
    try:
        sheets.write_enriched_batch(to_merge)
        for apollo_row, callback in to_merge:
            name = apollo_row.get("name", "Unknown")
            request_id = callback.get("request_id", "")
            print(f"  {request_id}: {name} merged")
    except Exception as e:
        print(f"[Merge] Error batch writing to Enriched: {e}")
        print(f"\n[Merge] Finished at {datetime.now().isoformat()}")
        return

    # Step 6: Batch clear Apollo rows (1 API call)
    print(f"\n[Merge] Clearing {len(apollo_rows_to_clear)} Apollo rows...")
    try:
        sheets.clear_rows_batch("apollo", apollo_rows_to_clear)
        print(f"  Cleared {len(apollo_rows_to_clear)} Apollo rows")
    except Exception as e:
        print(f"  Warning: Error clearing Apollo rows: {e}")

    # Step 7: Remove processed callbacks from file (0 API calls)
    remaining_callbacks = [c for c in all_callbacks if c.get("request_id") not in processed_request_ids]
    save_callbacks_to_file(remaining_callbacks)
    print(f"  Removed {len(processed_request_ids)} processed callbacks from file")
    print(f"  Remaining callbacks: {len(remaining_callbacks)}")

    print(f"\n[Merge] Complete: {len(to_merge)} merged")
    print(f"[Merge] API calls: 1 (read Apollo) + 1 (write Enriched) + 1 (clear Apollo) = 3 total")
    print(f"\n[Merge] Finished at {datetime.now().isoformat()}")


if __name__ == "__main__":
    main()
