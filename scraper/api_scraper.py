import logging
import random
import time
from typing import Dict, List

import requests

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class ArbeitsagenturAPIScraper:
    def __init__(self):
        self.base_url = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs"
        self.session = requests.Session()
        self.setup_headers()

    def setup_headers(self):
        """Setup headers to mimic a browser"""
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "de,en-US;q=0.9,en;q=0.8",
            "Referer": "https://www.arbeitsagentur.de/jobsuche",
            "Origin": "https://www.arbeitsagentur.de",
            "Connection": "keep-alive",
            "X-API-Key": "jobboerse-jobsuche",
        })

    def search_jobs(
        self, keyword: str, location: str = "", page: int = 1, size: int = 25
    ) -> Dict:
        """
        Search jobs using the API.

        Args:
            keyword: Job title or keyword (e.g., "fachinformatiker ausbildung")
            location: City or location (optional)
            page: Page number (starts at 1)
            size: Results per page (max 25)
        """
        params = {
            "angebotsart": 4,
            "was": keyword.strip(),
            "page": max(page, 1),
            "size": min(max(size, 1), 25),
            "pav": "false",
            "facetten": "false",
        }
        if location.strip():
            params["wo"] = location.strip()

        logger.info("Fetching %s with params=%s", self.base_url, params)

        try:
            time.sleep(random.uniform(0.5, 1.5))
            response = self.session.get(self.base_url, params=params, timeout=30)
            response.raise_for_status()
            return response.json()
        except requests.exceptions.RequestException as e:
            logger.error("API request failed: %s", e)
            return {}

    def parse_jobs(self, api_response: Dict) -> List[Dict]:
        """Parse the API response and extract job information"""
        jobs: List[Dict] = []

        if not api_response or "ergebnisliste" not in api_response:
            logger.warning("No jobs found in API response")
            return jobs

        for item in api_response["ergebnisliste"]:
            try:
                location = "N/A"
                if "stellenlokationen" in item and item["stellenlokationen"]:
                    adresse = item["stellenlokationen"][0].get("adresse", {})
                    ort = adresse.get("ort", "")
                    plz = adresse.get("plz", "")
                    if ort and plz:
                        location = f"{plz} {ort}"
                    elif ort:
                        location = ort

                salary = "N/A"
                if "ausbildungsverguetungJahr1" in item:
                    salary = f"Year 1: {item.get('ausbildungsverguetungJahr1', 'N/A')} EUR"

                job = {
                    "title": item.get("stellenangebotsTitel", "N/A"),
                    "company": item.get("firma", "N/A"),
                    "location": location,
                    "city": item.get("stellenlokationen", [{}])[0]
                    .get("adresse", {})
                    .get("ort", "N/A"),
                    "plz": item.get("stellenlokationen", [{}])[0]
                    .get("adresse", {})
                    .get("plz", "N/A"),
                    "job_type": "Vollzeit"
                    if item.get("arbeitszeitVollzeit", False)
                    else "Teilzeit",
                    "reference": item.get("referenznummer", "N/A"),
                    "hauptberuf": item.get("hauptberuf", "N/A"),
                    "published_date": item.get("veroeffentlichungszeitraum", {}).get(
                        "von", "N/A"
                    ),
                    "start_date": item.get("eintrittszeitraum", {}).get("von", "N/A"),
                    "salary": salary,
                    "url": f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{item.get('refnr', item.get('referenznummer', ''))}",
                    "scraped_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                }

                jobs.append(job)

            except Exception as e:
                logger.error("Error parsing job: %s", e)
                continue

        logger.info("Parsed %s jobs", len(jobs))
        return jobs

    def scrape_multiple_pages(
        self, keyword: str, location: str = "", max_pages: int = 5
    ) -> List[Dict]:
        """Scrape a fixed number of pages of job listings"""
        all_jobs: List[Dict] = []

        for page in range(1, max_pages + 1):
            logger.info("Fetching page %s/%s", page, max_pages)

            response = self.search_jobs(keyword, location, page=page)
            jobs = self.parse_jobs(response)

            if not jobs:
                logger.info("No more jobs on page %s", page)
                break

            all_jobs.extend(jobs)
            time.sleep(random.uniform(1, 2))

        return all_jobs

    def scrape_all_jobs(self, keyword: str, location: str = "", size: int = 25) -> List[Dict]:
        """Scrape all available pages for a query."""
        all_jobs: List[Dict] = []
        seen_refs = set()
        page = 1
        total_expected = None

        while True:
            response = self.search_jobs(keyword, location, page=page, size=size)
            if not response:
                break

            if total_expected is None:
                total_expected = response.get("maxErgebnisse")
                logger.info("Total expected results: %s", total_expected)

            jobs = self.parse_jobs(response)
            if not jobs:
                break

            for job in jobs:
                ref = job.get("reference")
                if ref and ref in seen_refs:
                    continue
                if ref:
                    seen_refs.add(ref)
                all_jobs.append(job)

            logger.info("Collected %s jobs so far", len(all_jobs))

            if total_expected and len(all_jobs) >= int(total_expected):
                break

            page += 1
            time.sleep(random.uniform(0.5, 1.5))

        return all_jobs

    def search_by_criteria(
        self,
        keyword: str,
        location: str = "",
        berufsfeld: str = "",
        arbeitszeit: str = "",
    ) -> List[Dict]:
        """
        Advanced search with more criteria.
        """
        return self.scrape_all_jobs(keyword, location)
