#!/usr/bin/env python3
"""
Enrich a contact using SignalHire API.

Usage: python enrich.py <linkedin_url_or_email>

Example:
    python enrich.py "https://www.linkedin.com/in/johndoe"
    python enrich.py "john@example.com"
"""
import os
import sys
from dotenv import load_dotenv
from clients.signalhire import SignalHireClient

load_dotenv()


def main():
    if len(sys.argv) < 2:
        print("Usage: python enrich.py <linkedin_url_or_email>")
        print()
        print("Examples:")
        print('  python enrich.py "https://www.linkedin.com/in/johndoe"')
        print('  python enrich.py "john@example.com"')
        sys.exit(1)

    item = sys.argv[1]

    # Get configuration from environment
    api_key = os.getenv("SIGNALHIRE_API_KEY")
    callback_url = os.getenv("CALLBACK_URL")

    if not api_key:
        print("Error: SIGNALHIRE_API_KEY not set in .env")
        sys.exit(1)

    if not callback_url:
        print("Error: CALLBACK_URL not set in .env")
        print("Make sure ngrok is running and you've set the callback URL")
        sys.exit(1)

    # Initialize client
    client = SignalHireClient(api_key)

    # Check credits first
    try:
        credits = client.get_credits()
        print(f"Available credits: {credits}")
    except Exception as e:
        print(f"Error checking credits: {e}")
        sys.exit(1)

    if credits < 1:
        print("Error: No credits remaining")
        sys.exit(1)

    # Send enrichment request
    print(f"\nSending enrichment request...")
    print(f"  Item: {item}")
    print(f"  Callback URL: {callback_url}")

    try:
        result = client.search([item], callback_url)
        request_id = result.get("requestId")
        print(f"\nRequest sent successfully!")
        print(f"  Request ID: {request_id}")
        print()
        print("Waiting for callback... (check callback_server.py output)")
        print("Results will be written to Google Sheet when received.")
    except Exception as e:
        print(f"Error sending request: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
