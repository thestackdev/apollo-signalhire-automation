import requests
from typing import List, Optional
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
from requests.exceptions import RequestException, Timeout, ConnectionError


class SignalHireClient:
    """Client for SignalHire API"""

    BASE_URL = "https://www.signalhire.com/api/v1"

    def __init__(self, api_key: str):
        self.api_key = api_key

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=30),
        retry=retry_if_exception_type((RequestException, Timeout, ConnectionError)),
        reraise=True
    )
    def search(self, items: List[str], callback_url: str) -> dict:
        """
        Search for contact info. Results sent to callback_url async.

        Args:
            items: List of LinkedIn URLs, emails, or phone numbers (up to 100)
            callback_url: URL where SignalHire will POST the results

        Returns:
            dict with requestId
        """
        response = requests.post(
            f"{self.BASE_URL}/candidate/search",
            headers={"apikey": self.api_key},
            json={
                "items": items,
                "callbackUrl": callback_url
            },
            timeout=30
        )
        response.raise_for_status()
        result = response.json()

        # Validate response contains requestId
        if "requestId" not in result:
            raise ValueError(f"Invalid SignalHire response: missing requestId. Response: {result}")

        return result

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=30),
        retry=retry_if_exception_type((RequestException, Timeout, ConnectionError)),
        reraise=True
    )
    def get_credits(self) -> int:
        """Check remaining API credits"""
        response = requests.get(
            f"{self.BASE_URL}/credits",
            headers={"apikey": self.api_key},
            timeout=30
        )
        response.raise_for_status()
        return response.json().get("credits", 0)
