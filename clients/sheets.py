import gspread
import time
from google.oauth2.service_account import Credentials
from datetime import datetime
from typing import List, Dict, Tuple
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
from gspread.exceptions import APIError

# Rate limit: 60 requests/min. Use 2 seconds to be safe with concurrent operations
RATE_LIMIT_DELAY = 2.0


def sheets_retry():
    """Retry decorator for Google Sheets API calls."""
    return retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=4, max=60),
        retry=retry_if_exception_type(APIError),
        reraise=True
    )


class SheetsClient:
    """Client for Google Sheets API - Two-tab architecture (v7)"""

    SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

    # Apollo Tab columns (Tab 1)
    APOLLO_COL_REQUEST_ID = 1   # Column A
    APOLLO_COL_TIMESTAMP = 2    # Column B
    APOLLO_COL_NAME = 3         # Column C
    APOLLO_COL_EMAIL = 4        # Column D
    APOLLO_COL_LINKEDIN = 5     # Column E
    APOLLO_COL_COMPANY = 6      # Column F
    APOLLO_COL_TITLE = 7        # Column G

    # Enriched Tab columns (Tab 2)
    ENRICHED_COL_TIMESTAMP = 1      # Column A
    ENRICHED_COL_NAME = 2           # Column B
    ENRICHED_COL_APOLLO_EMAIL = 3   # Column C
    ENRICHED_COL_LINKEDIN = 4       # Column D
    ENRICHED_COL_COMPANY = 5        # Column E
    ENRICHED_COL_TITLE = 6          # Column F
    ENRICHED_COL_WORK_EMAIL = 7     # Column G
    ENRICHED_COL_PERSONAL_EMAIL = 8 # Column H
    ENRICHED_COL_PHONE = 9          # Column I
    ENRICHED_COL_STATUS = 10        # Column J

    def __init__(self, credentials_file: str, sheet_id: str):
        """
        Initialize the Sheets client with two tabs.

        Args:
            credentials_file: Path to Google service account JSON file
            sheet_id: The ID of the Google Sheet (from the URL)
        """
        creds = Credentials.from_service_account_file(
            credentials_file, scopes=self.SCOPES
        )
        self.client = gspread.authorize(creds)
        self.spreadsheet = self.client.open_by_key(sheet_id)

        # Access tabs by name (create if not exist)
        self.apollo_tab = self._get_or_create_tab("Apollo")
        self.enriched_tab = self._get_or_create_tab("Enriched")

    def _get_or_create_tab(self, tab_name: str):
        """Get a tab by name, create if it doesn't exist."""
        try:
            return self.spreadsheet.worksheet(tab_name)
        except gspread.exceptions.WorksheetNotFound:
            return self.spreadsheet.add_worksheet(title=tab_name, rows=1000, cols=20)

    # ==================== Apollo Tab Methods ====================

    @sheets_retry()
    def write_apollo_batch(self, contacts: list) -> list:
        """
        Batch write multiple Apollo contacts at once (reduces API calls).

        Args:
            contacts: List of contact dicts from Apollo API

        Returns:
            List of row numbers where data was written
        """
        rows = []
        for contact in contacts:
            organization = contact.get("organization") or {}
            company = organization.get("name", "") if isinstance(organization, dict) else ""
            row = [
                "",                                     # A: RequestId (empty, updated later)
                datetime.now().isoformat(),             # B: Timestamp
                contact.get("name", ""),                # C: Name
                contact.get("email", ""),               # D: Email
                contact.get("linkedin_url", ""),        # E: LinkedIn URL
                company,                                # F: Company
                contact.get("title", ""),               # G: Title
            ]
            rows.append(row)

        # Get current row count before batch write
        current_rows = len(self.apollo_tab.get_all_values())

        # Batch append all rows at once (single API call!)
        self.apollo_tab.append_rows(rows)
        time.sleep(RATE_LIMIT_DELAY)

        # Return row numbers (1-indexed)
        return list(range(current_rows + 1, current_rows + len(rows) + 1))

    @sheets_retry()
    def update_apollo_request_ids_batch(self, updates: list):
        """
        Batch update requestIds for multiple rows (single API call).

        Args:
            updates: List of tuples (row_number, request_id)
        """
        if not updates:
            return

        # Build batch update data for worksheet.batch_update
        batch_data = []
        for row, request_id in updates:
            batch_data.append({
                'range': f'A{row}',
                'values': [[request_id]]
            })

        # Use worksheet's batch_update method (simpler API)
        self.apollo_tab.batch_update(batch_data, value_input_option='RAW')
        time.sleep(RATE_LIMIT_DELAY)

    def get_all_apollo_rows_as_dict(self) -> Dict[str, Dict]:
        """
        Load all Apollo rows into dict keyed by requestId. 1 API call.
        Used for fast in-memory lookup during merge.

        Returns:
            Dict mapping requestId -> row data
        """
        all_rows = self.apollo_tab.get_all_values()
        result = {}

        for i, row in enumerate(all_rows):
            # Skip header row
            if i == 0:
                continue
            if len(row) < 1:
                continue

            request_id = row[0] if len(row) > 0 else ""
            if request_id:  # Only include rows with requestId
                result[request_id] = {
                    "row_number": i + 1,
                    "request_id": request_id,
                    "timestamp": row[1] if len(row) > 1 else "",
                    "name": row[2] if len(row) > 2 else "",
                    "email": row[3] if len(row) > 3 else "",
                    "linkedin_url": row[4] if len(row) > 4 else "",
                    "company": row[5] if len(row) > 5 else "",
                    "title": row[6] if len(row) > 6 else "",
                }

        return result

    def get_apollo_linkedin_urls(self) -> set:
        """
        Get set of all LinkedIn URLs from Apollo tab (contacts in pipeline).
        Used to prevent re-triggering contacts that are already being processed.

        Returns:
            Set of lowercase LinkedIn URLs (for O(1) lookup)
        """
        all_rows = self.apollo_tab.get_all_values()
        urls = set()

        for i, row in enumerate(all_rows):
            # Skip header row
            if i == 0:
                continue
            # LinkedIn URL is in column E (index 4)
            if len(row) > 4 and row[4]:
                urls.add(row[4].lower().strip())

        return urls

    # ==================== Enriched Tab Methods ====================

    @sheets_retry()
    def write_enriched_batch(self, records: List[Tuple[Dict, Dict]]):
        """
        Batch write multiple records to Enriched tab. 1 API call.

        Args:
            records: List of (apollo_data, signalhire_data) tuples
        """
        if not records:
            return

        rows = []
        for apollo_data, sh_data in records:
            rows.append([
                apollo_data.get("timestamp", ""),            # A: Timestamp
                apollo_data.get("name", ""),                 # B: Name
                apollo_data.get("email", ""),                # C: Apollo Email
                apollo_data.get("linkedin_url", ""),         # D: LinkedIn URL
                apollo_data.get("company", ""),              # E: Company
                apollo_data.get("title", ""),                # F: Title
                sh_data.get("work_email_1", ""),             # G: Work Email 1
                sh_data.get("work_email_2", ""),             # H: Work Email 2
                sh_data.get("personal_email_1", ""),         # I: Personal Email 1
                sh_data.get("personal_email_2", ""),         # J: Personal Email 2
                sh_data.get("phone_1", ""),                  # K: Phone 1
                sh_data.get("phone_2", ""),                  # L: Phone 2
                sh_data.get("status", ""),                   # M: Status
            ])

        self.enriched_tab.append_rows(rows)
        time.sleep(RATE_LIMIT_DELAY)

    def get_enriched_linkedin_urls(self) -> set:
        """
        Get set of all LinkedIn URLs from Enriched tab for deduplication.

        Returns:
            Set of lowercase LinkedIn URLs (for O(1) lookup)
        """
        all_rows = self.enriched_tab.get_all_values()
        urls = set()

        for i, row in enumerate(all_rows):
            # Skip header row
            if i == 0:
                continue
            # LinkedIn URL is in column D (index 3)
            if len(row) > 3 and row[3]:
                urls.add(row[3].lower().strip())

        return urls

    # ==================== Batch Clear Method ====================

    @sheets_retry()
    def clear_rows_batch(self, tab_name: str, row_numbers: List[int]):
        """
        Clear contents of multiple rows without deleting. 1 API call.
        Faster than delete_rows which requires 1 call per row.

        Args:
            tab_name: "apollo"
            row_numbers: List of row numbers to clear
        """
        if not row_numbers:
            return

        tab = self.apollo_tab
        ranges_to_clear = [f"A{row}:Z{row}" for row in row_numbers]
        tab.batch_clear(ranges_to_clear)
        time.sleep(RATE_LIMIT_DELAY)
