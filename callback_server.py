#!/usr/bin/env python3
"""
Flask server to receive SignalHire callbacks.

v7 - File-based buffer:
- Receives callbacks from SignalHire
- Writes to callbacks.jsonl file (0 API calls)
- Dedup via in-memory set loaded from file on startup
- Merge handled by separate merge.py job

Run this BEFORE running sync jobs.
"""
import os
import json
import fcntl
from datetime import datetime
from pathlib import Path
from flask import Flask, request, jsonify
from dotenv import load_dotenv

# Get project root (where this script lives) for absolute paths
PROJECT_ROOT = Path(__file__).parent.resolve()

# Load .env from project root (not cwd)
load_dotenv(PROJECT_ROOT / ".env")

# Callbacks file (JSONL format - one JSON object per line)
CALLBACKS_FILE = PROJECT_ROOT / "callbacks.jsonl"

# Log file for debugging callbacks (absolute path)
CALLBACK_LOG_FILE = PROJECT_ROOT / "callback_log.json"

# In-memory cache for duplicate detection (loaded from file on startup)
_request_id_cache = set()

app = Flask(__name__)


def load_cache_from_file():
    """Load requestIds from callbacks file on startup."""
    global _request_id_cache
    if CALLBACKS_FILE.exists():
        with open(CALLBACKS_FILE, "r") as f:
            for line in f:
                try:
                    data = json.loads(line.strip())
                    request_id = data.get("request_id", "")
                    if request_id:
                        _request_id_cache.add(request_id)
                except json.JSONDecodeError:
                    pass
    print(f"[Cache] Loaded {len(_request_id_cache)} requestIds from file")


def write_callback_to_file(request_id: str, candidate: dict, status: str):
    """
    Append callback to JSONL file with file locking.
    Thread-safe via fcntl.LOCK_EX.
    """
    record = {
        "request_id": request_id,
        "timestamp": datetime.now().isoformat(),
        "status": status,
        "work_email_1": "",
        "work_email_2": "",
        "personal_email_1": "",
        "personal_email_2": "",
        "phone_1": "",
        "phone_2": "",
    }

    # Extract contact info from candidate (personal contacts only)
    if candidate:
        contacts = candidate.get("contacts", [])
        work_emails = [c["value"] for c in contacts if c.get("type") == "email" and c.get("subType") == "work"]
        personal_emails = [c["value"] for c in contacts if c.get("type") == "email" and c.get("subType") == "personal"]
        # Only personal phones (mobile, home_phone)
        personal_phones = [c["value"] for c in contacts if c.get("type") == "phone" and c.get("subType") in ("mobile", "home_phone", "personal")]

        record["work_email_1"] = work_emails[0] if len(work_emails) > 0 else ""
        record["work_email_2"] = work_emails[1] if len(work_emails) > 1 else ""
        record["personal_email_1"] = personal_emails[0] if len(personal_emails) > 0 else ""
        record["personal_email_2"] = personal_emails[1] if len(personal_emails) > 1 else ""
        record["phone_1"] = personal_phones[0] if len(personal_phones) > 0 else ""
        record["phone_2"] = personal_phones[1] if len(personal_phones) > 1 else ""

    # Append with file locking (thread-safe)
    with open(CALLBACKS_FILE, "a") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        f.write(json.dumps(record) + "\n")
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)

    # Add to cache
    _request_id_cache.add(request_id)


@app.route("/callback", methods=["POST"])
def handle_callback():
    """
    Handle SignalHire callback - v7 File-based.

    Flow:
    1. Write to callbacks.jsonl file (0 API calls)
    2. Return success (merge handled by separate job)
    """
    print("\n" + "=" * 60)
    print("RECEIVED CALLBACK FROM SIGNALHIRE (v7 - File-based)")
    print("=" * 60)

    # Get request ID from headers (SignalHire sends this)
    request_id = request.headers.get("Request-Id", "unknown")
    print(f"Request ID: {request_id}")

    data = request.json
    print(f"\nRaw data:\n{json.dumps(data, indent=2)}")

    # Log to file for debugging
    try:
        log_entry = {
            "timestamp": datetime.now().isoformat(),
            "request_id": request_id,
            "data": data
        }
        logs = []
        if os.path.exists(CALLBACK_LOG_FILE):
            with open(CALLBACK_LOG_FILE, "r") as f:
                try:
                    logs = json.load(f)
                except:
                    logs = []
        logs.append(log_entry)
        with open(CALLBACK_LOG_FILE, "w") as f:
            json.dump(logs, f, indent=2)
    except Exception as e:
        print(f"Error logging callback: {e}")

    # Process each result
    results = []
    if isinstance(data, list):
        for result in data:
            result_info = process_result(result, request_id)
            results.append(result_info)
    else:
        result_info = process_result(data, request_id)
        results.append(result_info)

    processed = sum(1 for r in results if r.get("success") and not r.get("skipped"))
    skipped = sum(1 for r in results if r.get("skipped"))

    print(f"\nWritten to file: {processed}, Skipped (duplicate): {skipped}")
    print("Merge will be handled by merge.py job")
    print("=" * 60)

    return jsonify({
        "status": "ok",
        "written": processed,
        "skipped": skipped,
        "results": results
    }), 200


def process_result(result: dict, request_id: str) -> dict:
    """
    Process a single enrichment result - write to file only (0 API calls).

    Flow:
    1. Check in-memory cache for duplicate (0 API calls)
    2. Write to callbacks.jsonl file (0 API calls)
    3. Add to cache
    4. Return success

    Returns dict with processing result.
    """
    item = result.get("item", "unknown")  # This is the LinkedIn URL or email
    status = result.get("status", "unknown")

    print(f"\n--- Processing Result ---")
    print(f"Item (LinkedIn URL/Email): {item}")
    print(f"Status: {status}")
    print(f"Request ID: {request_id}")

    # Check in-memory cache for duplicate (0 API calls)
    if request_id in _request_id_cache:
        print(f"[Callback] Skipping duplicate for requestId: {request_id}")
        return {"success": True, "skipped": True, "reason": "duplicate", "request_id": request_id}

    # Determine status string
    status_str = "success" if status == "success" else "failure"

    candidate = {}
    if status == "success":
        candidate = result.get("candidate", {})
        print(f"Name: {candidate.get('fullName', 'N/A')}")

        # Log contact info
        contacts = candidate.get("contacts", [])
        if contacts:
            print("Contacts:")
            for contact in contacts:
                print(f"  - {contact.get('value')} ({contact.get('type')}/{contact.get('subType', 'N/A')})")

    # Write to file (0 API calls)
    try:
        write_callback_to_file(request_id, candidate, status_str)
        print(f"Written to callbacks.jsonl")
        return {"success": True, "request_id": request_id}
    except Exception as e:
        print(f"Error writing to file: {e}")
        return {"success": False, "error": str(e)}


@app.route("/health", methods=["GET"])
def health():
    """Health check endpoint"""
    # Check if callbacks file exists and count entries
    callback_count = 0
    if CALLBACKS_FILE.exists():
        with open(CALLBACKS_FILE, "r") as f:
            callback_count = sum(1 for _ in f)

    return jsonify({
        "status": "healthy",
        "version": "v7-file-based",
        "callbacks_pending": callback_count,
        "cache_size": len(_request_id_cache),
    }), 200


@app.route("/", methods=["GET"])
def index():
    """Root endpoint with usage info"""
    return jsonify({
        "service": "SignalHire Callback Server (v7 - File-based)",
        "description": "Writes callbacks to local file. Merge handled separately.",
        "endpoints": {
            "/callback": "POST - Receive SignalHire callbacks → write to callbacks.jsonl",
            "/health": "GET - Health check with pending callback count"
        },
        "architecture": {
            "flow": "Callback → callbacks.jsonl (merge handled by merge.py)",
            "api_calls": 0,
            "file": str(CALLBACKS_FILE)
        }
    }), 200


if __name__ == "__main__":
    print()
    print("=" * 60)
    print("SignalHire Callback Server (v7 - File-based)")
    print("=" * 60)
    print()
    print("Architecture: File-based (0 API calls)")
    print(f"Callbacks file: {CALLBACKS_FILE}")
    print()
    print("Flow:")
    print("  1. Callback received")
    print("  2. Check in-memory cache for duplicates")
    print("  3. Write to callbacks.jsonl")
    print("  4. Return success")
    print()
    print("Merge is handled by separate merge.py job:")
    print("  - Runs every 5 minutes via cron")
    print("  - Reads callbacks.jsonl")
    print("  - Merges with Apollo data")
    print("  - Clears processed entries")
    print()

    # Load cache from file on startup
    load_cache_from_file()

    print("Starting server on http://localhost:5000")
    print()

    app.run(host="0.0.0.0", port=5000, debug=True)
