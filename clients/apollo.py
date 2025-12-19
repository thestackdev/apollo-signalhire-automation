import requests
from typing import List, Optional
from datetime import datetime
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
from requests.exceptions import RequestException, Timeout, ConnectionError


class ApolloClient:
    """Client for Apollo.io API"""

    BASE_URL = "https://api.apollo.io/api/v1"

    def __init__(self, api_key: str):
        """
        Initialize the Apollo client.

        Args:
            api_key: Apollo API key
        """
        self.api_key = api_key

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=30),
        retry=retry_if_exception_type((RequestException, Timeout, ConnectionError)),
        reraise=True
    )
    def search_contacts(
        self,
        since: Optional[str] = None,
        per_page: int = 100,
        page: int = 1
    ) -> dict:
        """
        Search for contacts, optionally filtered by timestamp.

        Args:
            since: Timestamp in YYYYMMDDHHMMSS format (optional)
            per_page: Number of results per page (max 100)
            page: Page number for pagination

        Returns:
            dict with 'contacts' list and pagination info
        """
        headers = {
            "Content-Type": "application/json",
            "X-Api-Key": self.api_key
        }

        payload = {
            "per_page": per_page,
            "page": page
        }

        # Add timestamp filter if provided (convert to ISO format for Apollo API)
        if since:
            # Convert YYYYMMDDHHMMSS to ISO 8601 format
            try:
                dt = datetime.strptime(since, "%Y%m%d%H%M%S")
                iso_timestamp = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                payload["contact_created_at_gte"] = iso_timestamp
            except ValueError:
                # If already ISO format or invalid, pass as-is
                payload["contact_created_at_gte"] = since

        response = requests.post(
            f"{self.BASE_URL}/contacts/search",
            headers=headers,
            json=payload,
            timeout=30
        )
        response.raise_for_status()
        return response.json()

    def get_all_contacts_since(
        self,
        since: Optional[str] = None,
        start_page: int = 1,
        max_pages: Optional[int] = None
    ) -> tuple:
        """
        Fetch contacts with pagination control.

        Args:
            since: Timestamp in YYYYMMDDHHMMSS format (optional, not used - Apollo API ignores it)
            start_page: Page to start from (for resuming)
            max_pages: Max pages to fetch (for batching, e.g., 2 pages = 200 contacts)

        Returns:
            tuple: (contacts_list, next_page or None if done)
        """
        all_contacts = []
        page = start_page
        pages_fetched = 0

        while True:
            result = self.search_contacts(since=since, page=page)
            contacts = result.get("contacts", [])

            if not contacts:
                # No more contacts, we're done
                return (all_contacts, None)

            all_contacts.extend(contacts)
            pages_fetched += 1

            # Check if there are more pages
            pagination = result.get("pagination", {})
            total_pages = pagination.get("total_pages", 1)

            if page >= total_pages:
                # Reached end of all contacts
                return (all_contacts, None)

            # Check if we've fetched enough pages for this batch
            if max_pages and pages_fetched >= max_pages:
                # More pages exist, return next page for resuming
                return (all_contacts, page + 1)

            page += 1

        return (all_contacts, None)

    @staticmethod
    def format_timestamp(dt: datetime) -> str:
        """
        Format a datetime object to Apollo's expected format.

        Args:
            dt: datetime object

        Returns:
            String in YYYYMMDDHHMMSS format
        """
        return dt.strftime("%Y%m%d%H%M%S")

    @staticmethod
    def parse_timestamp(timestamp_str: str) -> datetime:
        """
        Parse Apollo timestamp format to datetime.

        Args:
            timestamp_str: String in YYYYMMDDHHMMSS format

        Returns:
            datetime object
        """
        return datetime.strptime(timestamp_str, "%Y%m%d%H%M%S")
