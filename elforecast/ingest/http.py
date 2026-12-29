"""One small GET helper with retries, for sources that answer in JSON."""

from __future__ import annotations

import time

import httpx

USER_AGENT = "elforecast/0.1"


def get_json(url: str, params: dict | None = None, timeout: float = 120, tries: int = 4):
    """GET a JSON document. Returns None on 404, raises after the last failed try."""
    last: Exception | None = None
    for attempt in range(tries):
        try:
            response = httpx.get(
                url, params=params, timeout=timeout, headers={"User-Agent": USER_AGENT}
            )
            if response.status_code == 404:
                return None
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as error:
            last = error
            time.sleep(2**attempt)
    raise RuntimeError(f"GET {url} failed after {tries} tries: {last}")
