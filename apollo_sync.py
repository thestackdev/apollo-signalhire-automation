#!/usr/bin/env python3
"""
Apollo Sync Job - Fetches contacts from Apollo, writes to Sheets, triggers SignalHire.

Combined job that:
1. Fetches contacts from Apollo API (with pagination)
2. Deduplicates against already-enriched contacts
3. Writes new contacts to Apollo tab in Google Sheets
4. Triggers SignalHire enrichment for each new contact
5. Updates requestId immediately after each trigger

Features:
- Pagination: Processes BATCH_SIZE_PAGES pages per run to avoid rate limits
- Deduplication: Skips contacts already in Enriched tab (by LinkedIn URL)
- Resumable: Stores page offset in Config tab for next run

Usage:
    python apollo_sync.py              # Run full sync + trigger
    python apollo_sync.py --dry-run    # Preview without making changes
    python apollo_sync.py --reset      # Reset pagination offset to start from page 1

Schedule via cron (every 10 mins):
    */10 * * * * cd /app && python apollo_sync.py >> /var/log/apollo.log 2>&1
"""
import os
import sys
import argparse
from datetime import datetime
from dotenv import load_dotenv

from clients.apollo import ApolloClient
from clients.sheets import SheetsClient
from clients.signalhire import SignalHireClient

load_dotenv()

# Pagination settings
BATCH_SIZE_PAGES = 2  # Process 2 pages (200 contacts max) per cron run
CONTACTS_PER_PAGE = 100  # Apollo API returns 100 contacts per page


def get_current_timestamp() -> str:
    """Get current timestamp in Apollo format (YYYYMMDDHHMMSS)."""
    return datetime.now().strftime("%Y%m%d%H%M%S")


def main():
    parser = argparse.ArgumentParser(
        description="Sync Apollo contacts to Google Sheets and trigger SignalHire enrichment"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview what would be synced without making changes"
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
        sys.exit(1)

    if not sheet_id:
        print("Error: GOOGLE_SHEET_ID not set in .env")
        sys.exit(1)

    # Initialize clients
    apollo = ApolloClient(apollo_api_key)
    signalhire = SignalHireClient(signalhire_api_key)
    sheets = SheetsClient(
        credentials_file="credentials.json",
        sheet_id=sheet_id
    )

    print(f"[Apollo Sync] Started at {datetime.now().isoformat()}")
    print(f"[Apollo Sync] Sheet: {sheet_id}")
    print(f"[Apollo Sync] Callback URL: {callback_url}")

    # Load LinkedIn URLs for deduplication (from both Enriched and Apollo tabs)
    print("[Apollo Sync] Loading contacts for deduplication...")
    try:
        enriched_urls = sheets.get_enriched_linkedin_urls()
        pipeline_urls = sheets.get_apollo_linkedin_urls()
        skip_urls = enriched_urls | pipeline_urls  # Union of both
        print(f"[Apollo Sync] Found {len(enriched_urls)} enriched + {len(pipeline_urls)} in pipeline = {len(skip_urls)} to skip")
    except Exception as e:
        print(f"[Apollo Sync] Warning: Could not load URLs for dedup: {e}")
        enriched_urls = set()
        skip_urls = set()

    # Calculate page offset dynamically from enriched count
    enriched_count = len(enriched_urls)
    page_offset = (enriched_count // CONTACTS_PER_PAGE) + 1
    print(f"[Apollo Sync] Starting from page {page_offset} (based on {enriched_count} enriched contacts)")

    # Fetch contacts from Apollo with pagination
    print("[Apollo Sync] Fetching contacts from Apollo...")
    try:
        contacts, _ = apollo.get_all_contacts_since(
            since=None,  # Apollo API ignores date filtering
            start_page=page_offset,
            max_pages=BATCH_SIZE_PAGES
        )
        print(f"[Apollo Sync] Fetched {len(contacts)} contact(s) from pages {page_offset}-{page_offset + BATCH_SIZE_PAGES - 1}")
    except Exception as e:
        print(f"[Apollo Sync] Error fetching from Apollo: {e}")
        sys.exit(1)

    if not contacts:
        print("[Apollo Sync] No contacts found on this page")
        return

    # Filter out contacts already enriched or in pipeline (deduplication)
    new_contacts = []
    skipped = 0
    for contact in contacts:
        linkedin_url = contact.get("linkedin_url", "")
        if linkedin_url and linkedin_url.lower().strip() in skip_urls:
            skipped += 1
        else:
            new_contacts.append(contact)

    print(f"[Apollo Sync] After dedup: {len(new_contacts)} new, {skipped} skipped")

    if not new_contacts:
        print("[Apollo Sync] All contacts already enriched")
        return

    # Check SignalHire credits
    try:
        credits = signalhire.get_credits()
        print(f"[Apollo Sync] SignalHire credits available: {credits}")
        if credits < len(new_contacts):
            print(f"[Apollo Sync] Warning: Only {credits} credits for {len(new_contacts)} contacts")
    except Exception as e:
        print(f"[Apollo Sync] Warning: Could not check credits: {e}")

    # Dry run mode
    if args.dry_run:
        for i, contact in enumerate(new_contacts, 1):
            name = contact.get("name", "Unknown")
            email = contact.get("email", "")
            linkedin = contact.get("linkedin_url", "")
            search_item = linkedin or email or "[none]"
            print(f"  [{i}/{len(new_contacts)}] {name} → {search_item} [DRY RUN]")
        print(f"\n[Apollo Sync] [DRY RUN] Would process {len(new_contacts)} contacts")
        return

    # Process contacts using batch operations to minimize API calls
    print(f"[Apollo Sync] Processing {len(new_contacts)} contacts (batch mode)...")

    # Step 1: Batch write all contacts to Apollo tab (1 API call)
    try:
        row_numbers = sheets.write_apollo_batch(new_contacts)
        print(f"[Apollo Sync] Batch wrote {len(row_numbers)} contacts to Apollo tab")
    except Exception as e:
        print(f"[Apollo Sync] Error batch writing to sheet: {e}")
        return

    # Step 2: Trigger SignalHire for each contact and collect requestIds
    triggered = 0
    failed = 0
    updates = []  # Collect (row_num, request_id) tuples for batch update

    for i, contact in enumerate(new_contacts):
        name = contact.get("name", "Unknown")
        linkedin_url = contact.get("linkedin_url", "")
        email = contact.get("email", "")
        row_num = row_numbers[i]

        # Get search item (prefer LinkedIn, fallback to email)
        search_item = linkedin_url or email
        if not search_item:
            print(f"  [{i+1}/{len(new_contacts)}] {name} → Row {row_num} (no LinkedIn/email, skipping SignalHire)")
            continue

        # Trigger SignalHire
        try:
            result = signalhire.search([search_item], callback_url)
            request_id = result.get("requestId")

            if request_id:
                updates.append((row_num, request_id))
                print(f"  [{i+1}/{len(new_contacts)}] {name} → Row {row_num} → {request_id}")
                triggered += 1
            else:
                print(f"  [{i+1}/{len(new_contacts)}] {name} → Row {row_num} (no requestId in response)")
                failed += 1

        except Exception as e:
            print(f"  [{i+1}/{len(new_contacts)}] {name} → Row {row_num} (SignalHire error: {e})")
            failed += 1

    # Step 3: Batch update all requestIds (1 API call)
    if updates:
        try:
            sheets.update_apollo_request_ids_batch(updates)
            print(f"[Apollo Sync] Batch updated {len(updates)} requestIds")
        except Exception as e:
            print(f"[Apollo Sync] Error batch updating requestIds: {e}")

    # Summary
    print(f"\n[Apollo Sync] Complete:")
    print(f"  Processed: {len(new_contacts)}")
    print(f"  Triggered: {triggered}")
    print(f"  Failed: {failed}")
    print(f"  Skipped (dedup): {skipped}")
    print(f"  Callbacks will arrive at: {callback_url}")


if __name__ == "__main__":
    main()
