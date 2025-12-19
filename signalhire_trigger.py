#!/usr/bin/env python3
"""
SignalHire Trigger Job - Triggers SignalHire enrichment for pending Apollo rows.

This is a decoupled job that:
1. Finds Apollo rows without requestId (pending enrichment)
2. Triggers SignalHire for each
3. Updates requestId immediately after each trigger

Usage:
    python signalhire_trigger.py              # Trigger pending enrichments
    python signalhire_trigger.py --dry-run    # Preview without making changes

Schedule via cron (30 seconds after apollo_sync):
    */10 * * * * cd /app && sleep 30 && python signalhire_trigger.py >> /var/log/signalhire.log 2>&1
"""
import os
import sys
import argparse
from datetime import datetime
from dotenv import load_dotenv

from clients.signalhire import SignalHireClient
from clients.sheets import SheetsClient

load_dotenv()


def main():
    parser = argparse.ArgumentParser(
        description="Trigger SignalHire enrichment for pending Apollo contacts"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview what would be triggered without making changes"
    )
    args = parser.parse_args()

    # Load configuration
    signalhire_api_key = os.getenv("SIGNALHIRE_API_KEY")
    callback_url = os.getenv("CALLBACK_URL")
    sheet_id = os.getenv("GOOGLE_SHEET_ID")

    # Validate configuration
    if not signalhire_api_key:
        print("Error: SIGNALHIRE_API_KEY not set in .env")
        sys.exit(1)

    if not callback_url:
        print("Error: CALLBACK_URL not set in .env")
        sys.exit(1)

    if not sheet_id:
        print("Error: GOOGLE_SHEET_ID not set in .env")
        sys.exit(1)

    # Initialize clients
    signalhire = SignalHireClient(signalhire_api_key)
    sheets = SheetsClient(
        credentials_file="credentials.json",
        sheet_id=sheet_id
    )

    print(f"[SignalHire Trigger] Started at {datetime.now().isoformat()}")
    print(f"[SignalHire Trigger] Callback URL: {callback_url}")

    # Find Apollo rows without requestId
    print("[SignalHire Trigger] Finding pending contacts...")
    pending_rows = sheets.get_apollo_rows_without_request_id()

    if not pending_rows:
        print("[SignalHire Trigger] No pending contacts to enrich")
        return

    print(f"[SignalHire Trigger] Found {len(pending_rows)} pending contact(s)")

    # Check credits
    try:
        credits = signalhire.get_credits()
        print(f"[SignalHire Trigger] Credits available: {credits}")
        if credits < len(pending_rows):
            print(f"[SignalHire Trigger] Warning: Only {credits} credits for {len(pending_rows)} contacts")
    except Exception as e:
        print(f"[SignalHire Trigger] Warning: Could not check credits: {e}")

    # Dry run mode
    if args.dry_run:
        for row in pending_rows:
            name = row.get("name", "Unknown")
            linkedin = row.get("linkedin_url", "")
            email = row.get("email", "")
            search_item = linkedin or email or "[none]"
            print(f"  Row {row['row_number']}: {name} → {search_item} [DRY RUN]")
        print(f"\n[SignalHire Trigger] [DRY RUN] Would trigger {len(pending_rows)} requests")
        return

    # Trigger SignalHire for each pending row
    triggered = 0
    failed = 0

    for row in pending_rows:
        name = row.get("name", "Unknown")
        linkedin_url = row.get("linkedin_url", "")
        email = row.get("email", "")
        row_number = row["row_number"]

        # Prefer LinkedIn URL, fallback to email
        search_item = linkedin_url if linkedin_url else email

        if not search_item:
            print(f"  Row {row_number}: {name} - No LinkedIn/email, skipping")
            continue

        try:
            # Trigger SignalHire
            result = signalhire.search([search_item], callback_url)
            request_id = result.get("requestId")

            if request_id:
                # Update requestId immediately (not in batch)
                sheets.update_apollo_request_id(row_number, request_id)
                print(f"  Row {row_number}: {name} → {request_id}")
                triggered += 1
            else:
                print(f"  Row {row_number}: {name} - No requestId in response")
                failed += 1

        except Exception as e:
            print(f"  Row {row_number}: {name} - Error: {e}")
            failed += 1

    # Summary
    print(f"\n[SignalHire Trigger] Complete:")
    print(f"  Triggered: {triggered}")
    print(f"  Failed: {failed}")
    print(f"  Callbacks will arrive at: {callback_url}")


if __name__ == "__main__":
    main()
