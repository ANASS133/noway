import logging
from typing import Any, Dict, List, Optional

import requests

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class ArbeitsagenturScraper:
    """Small client for Arbeitsagentur job search endpoints."""

    BASE_URL = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobs"

    def __init__(self, timeout: int = 20):
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Accept": "application/json",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            }
        )

    def search_jobs(
        self,
        keyword: str = "",
        location: str = "",
        page: int = 1,
        page_size: int = 25,
    ) -> List[Dict[str, Any]]:
        """Fetch one result page and normalize jobs to a stable shape."""
        if page < 1:
            page = 1
        if page_size < 1:
            page_size = 25

        params = {
            "was": keyword or "",
            "wo": location or "",
            "page": page - 1,
            "size": page_size,
        }

        try:
            response = self.session.get(
                self.BASE_URL, params=params, timeout=self.timeout
            )
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            logger.warning("Search request failed: %s", exc)
            return []
        except ValueError as exc:
            logger.warning("Invalid JSON response: %s", exc)
            return []

        jobs: List[Dict[str, Any]] = []
        for item in self._extract_items(payload):
            jobs.append(self._normalize_job(item))
        return jobs

    def scrape_multiple_pages(
        self, keyword: str = "", location: str = "", max_pages: int = 3
    ) -> List[Dict[str, Any]]:
        """Fetch multiple pages and return a combined list."""
        if max_pages < 1:
            return []

        all_jobs: List[Dict[str, Any]] = []
        seen_ids = set()

        for page in range(1, max_pages + 1):
            jobs = self.search_jobs(keyword=keyword, location=location, page=page)
            if not jobs:
                break

            before_count = len(all_jobs)
            for job in jobs:
                uid = job.get("id")
                if uid and uid not in seen_ids:
                    seen_ids.add(uid)
                    all_jobs.append(job)
                elif not uid:
                    all_jobs.append(job)

            if len(all_jobs) == before_count:
                break

        return all_jobs

    @staticmethod
    def _extract_items(payload: Any) -> List[Dict[str, Any]]:
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict):
            for key in ("stellenangebote", "jobs", "results", "items", "content"):
                value = payload.get(key)
                if isinstance(value, list):
                    return [item for item in value if isinstance(item, dict)]
        return []

    @staticmethod
    def _normalize_job(item: Dict[str, Any]) -> Dict[str, Any]:
        employer = item.get("arbeitgeber") or {}
        location = item.get("arbeitsort") or {}
        return {
            "id": item.get("refnr")
            or item.get("id")
            or item.get("externeReferenznummer"),
            "title": item.get("titel") or item.get("title") or "N/A",
            "company": employer.get("name")
            if isinstance(employer, dict)
            else item.get("company", "N/A"),
            "location": location.get("ort")
            if isinstance(location, dict)
            else item.get("location", "N/A"),
            "date": item.get("aktuelleVeroeffentlichungsdatum")
            or item.get("date")
            or "",
            "url": item.get("stellenangebotsUrl")
            or item.get("joblink")
            or item.get("url")
            or "",
        }
