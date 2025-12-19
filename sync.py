#!/usr/bin/env python3
"""
Sync contacts from Apollo to Google Sheets and trigger SignalHire enrichment.

v4 - Immediate Merge Architecture:
1. Reads last sync timestamp from Config tab
2. Fetches NEW contacts from Apollo (since last sync)
3. Writes to Apollo tab (raw Apollo data)
4. Triggers SignalHire → gets requestId → updates Apollo tab
5. Updates last sync timestamp in Config tab
6. EXITS IMMEDIATELY (callbacks handle merge automatically)

The callback_server.py handles:
- Writing to SignalHire tab (safety)
- Immediate merge → Enriched tab
- Cleanup of raw tabs

Usage:
    python sync.py              # Run full sync pipeline
    python sync.py --dry-run    # Preview without making changes
    python sync.py --reset      # Reset timestamp to fetch all contacts

The callback_server.py must be running to receive SignalHire callbacks.
"""
import os
import sys
import argparse
import requests
from datetime import datetime
from dotenv import load_dotenv

from clients.apollo import ApolloClient
from clients.signalhire import SignalHireClient
from clients.sheets import SheetsClient

load_dotenv()


def get_current_timestamp() -> str:
    """Get current timestamp in Apollo format (YYYYMMDDHHMMSS)."""
    return datetime.now().strftime("%Y%m%d%H%M%S")


def main():
    parser = argparse.ArgumentParser(
        description="Sync Apollo contacts with SignalHire enrichment (v4 - Immediate Merge)"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview what would be synced without making changes"
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Reset the sync timestamp to fetch all contacts"
    )
    args = parser.parse_args()

    # Load configuration
    apollo_api_key = os.getenv("APOLLO_API_KEY")
    signalhire_api_key = os.getenv("SIGNALHIRE_API_KEY")
    callback_url = os.getenv("CALLBACK_URL")
    sheet_id = os.getenv("GOOGLE_SHEET_ID")

    # Validate configuration
    if not apollo_api_key:
        print("Error: APOLLO_API_KEY not set in .env")
        sys.exit(1)

    if not signalhire_api_key:
        print("Error: SIGNALHIRE_API_KEY not set in .env")
        sys.exit(1)

    if not callback_url:
        print("Error: CALLBACK_URL not set in .env")
        print("Make sure ngrok is running and callback_server.py is started")
        sys.exit(1)

    if not sheet_id:
        print("Error: GOOGLE_SHEET_ID not set in .env")
        sys.exit(1)

    # Derive callback server URL from callback URL
    callback_base_url = callback_url.rsplit("/callback", 1)[0]

    # Check callback server health
    try:
        health_resp = requests.get(f"{callback_base_url}/health", timeout=5)
        if health_resp.status_code != 200:
            print(f"Error: Callback server not healthy: {health_resp.status_code}")
            sys.exit(1)
        print(f"Callback server: {callback_base_url} (healthy)")
    except requests.RequestException as e:
        print(f"Error: Cannot reach callback server at {callback_base_url}")
        print(f"Make sure callback_server.py is running and ngrok is configured")
        print(f"Details: {e}")
        sys.exit(1)

    # Initialize clients
    apollo = ApolloClient(apollo_api_key)
    signalhire = SignalHireClient(signalhire_api_key)

    # Always initialize sheets to read timestamp (even for dry-run)
    sheets = SheetsClient(
        credentials_file="credentials.json",
        sheet_id=sheet_id
    )
    print(f"Google Sheets: {sheet_id}")
    print(f"  Tabs: Apollo | SignalHire | Enriched | Config")

    # Handle reset flag
    if args.reset:
        if not args.dry_run:
            sheets.set_last_sync_timestamp("")
        print("Reset: Timestamp cleared - will fetch all contacts")

    # Read last sync timestamp from Config tab
    since = sheets.get_last_sync_timestamp()
    if since:
        print(f"Last sync timestamp: {since}")
    else:
        print("No previous sync timestamp - will fetch all contacts")

    # Record current timestamp before fetching
    current_timestamp = get_current_timestamp()

    # Fetch contacts from Apollo
    print("\n" + "=" * 60)
    print("PHASE 1: FETCH FROM APOLLO")
    print("=" * 60)

    try:
        contacts = apollo.get_all_contacts_since(since)
        print(f"Found {len(contacts)} NEW contact(s)")
    except Exception as e:
        print(f"Error fetching from Apollo: {e}")
        sys.exit(1)

    if not contacts:
        print("No contacts to process")
        return

    # Check SignalHire credits
    try:
        credits = signalhire.get_credits()
        print(f"SignalHire credits available: {credits}")
        if credits < len(contacts):
            print(f"Warning: Only {credits} credits for {len(contacts)} contacts")
            response = input("Continue? (y/n): ")
            if response.lower() != 'y':
                print("Aborted")
                return
    except Exception as e:
        print(f"Warning: Could not check SignalHire credits: {e}")

    # Phase 2: Write to Apollo tab (batch) and trigger SignalHire
    print("\n" + "=" * 60)
    print("PHASE 2: BATCH WRITE TO APOLLO TAB & TRIGGER SIGNALHIRE")
    print("=" * 60)

    if args.dry_run:
        for i, contact in enumerate(contacts, 1):
            name = contact.get("name", "Unknown")
            print(f"[{i}/{len(contacts)}] {name} [DRY RUN]")
        print(f"\n[DRY RUN] Would batch write {len(contacts)} contacts")
        print(f"[DRY RUN] Would trigger {len(contacts)} SignalHire requests")
        print(f"\n[DRY RUN] Would update timestamp to: {current_timestamp}")
        print(f"[DRY RUN] Callbacks will be handled by callback_server.py")
        return

    # Step 1: Batch write ALL contacts to Apollo tab (single API call!)
    print(f"\nBatch writing {len(contacts)} contacts to Apollo tab...")
    try:
        row_numbers = sheets.write_apollo_batch(contacts)
        print(f"Written {len(row_numbers)} contacts (rows {row_numbers[0]}-{row_numbers[-1]})")
    except Exception as e:
        print(f"Error batch writing to Apollo tab: {e}")
        return

    # Step 2: Trigger SignalHire for each contact (collect requestIds)
    print(f"\nTriggering SignalHire enrichment...")
    request_id_updates = []  # (row_number, request_id) pairs for batch update
    request_ids = []

    for i, (contact, row_number) in enumerate(zip(contacts, row_numbers), 1):
        name = contact.get("name", "Unknown")
        email = contact.get("email", "")
        linkedin_url = contact.get("linkedin_url", "")
        organization = contact.get("organization") or {}
        company = organization.get("name", "") if isinstance(organization, dict) else ""

        search_item = linkedin_url if linkedin_url else email

        if not search_item:
            print(f"[{i}/{len(contacts)}] {name} - No LinkedIn/email, skipping")
            continue

        try:
            result = signalhire.search([search_item], callback_url)
            request_id = result.get("requestId")
            print(f"[{i}/{len(contacts)}] {name} @ {company} → requestId: {request_id}")

            request_id_updates.append((row_number, request_id))
            request_ids.append(request_id)

        except Exception as e:
            print(f"[{i}/{len(contacts)}] {name} - Error: {e}")

    # Step 3: Batch update ALL requestIds (single API call!)
    if request_id_updates:
        print(f"\nBatch updating {len(request_id_updates)} requestIds...")
        try:
            sheets.update_apollo_request_ids_batch(request_id_updates)
            print(f"Updated {len(request_id_updates)} requestIds")
        except Exception as e:
            print(f"Error batch updating requestIds: {e}")

    # Phase 3: Update timestamp in Config tab
    print("\n" + "=" * 60)
    print("PHASE 3: UPDATE TIMESTAMP")
    print("=" * 60)
    try:
        sheets.set_last_sync_timestamp(current_timestamp)
        print(f"Updated last_sync_timestamp to: {current_timestamp}")
    except Exception as e:
        print(f"Error updating timestamp: {e}")

    # Summary
    print("\n" + "=" * 60)
    print("SYNC COMPLETE (v4 - Immediate Merge)")
    print("=" * 60)
    print(f"Contacts processed: {len(contacts)}")
    print(f"SignalHire requests: {len(request_ids)}")
    print()
    print("Callbacks will be handled automatically by callback_server.py:")
    print("  → Write to SignalHire tab (safety)")
    print("  → Immediate merge to Enriched tab")
    print("  → Delete from raw tabs")
    print()
    print("Check the 'Enriched' tab in Google Sheets for results")


if __name__ == "__main__":
    main()
