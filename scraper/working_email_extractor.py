import json
import logging
import re
import time
from typing import Dict, List, Optional, Set

import pandas as pd
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from webdriver_manager.chrome import ChromeDriverManager

from .captcha_handler import CaptchaHandler

logger = logging.getLogger(__name__)
NAME_PATTERN = r"[A-ZÄÖÜ][A-Za-zÄÖÜäöüß'.-]+"
ARBEITGEBER_PATTERN = re.compile(
    rf"\b(?:Frau|Herr|Herrn)\s+{NAME_PATTERN}(?:\s+{NAME_PATTERN}){{0,3}}\b"
)


class WorkingEmailExtractor:
    def __init__(
        self,
        captcha_userid: str,
        captcha_apikey: str,
        headless: bool = False,
        known_emails: Optional[Set[str]] = None,
    ):
        self.captcha_handler = CaptchaHandler(captcha_userid, captcha_apikey)
        self.setup_driver(headless)
        self.known_emails = {self._normalize_email(e) for e in (known_emails or set()) if e}
        self.stats = {
            "processed": 0,
            "emails_found": 0,
            "captchas_encountered": 0,
            "captchas_solved": 0,
            "failed": 0,
        }

    def _normalize_email(self, value: Optional[str]) -> str:
        if not value:
            return ""
        return str(value).strip().lower()

    def setup_driver(self, headless: bool):
        options = webdriver.ChromeOptions()
        if headless:
            options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument(
            "--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        )

        self.driver = webdriver.Chrome(
            service=Service(ChromeDriverManager().install()),
            options=options,
        )

    def check_for_captcha(self) -> bool:
        captcha_indicators = [
            "//*[@id='kontaktdaten-captcha-image']",
            "//*[@id='kontaktdaten-captcha-input']",
            "//img[contains(@src, 'captcha')]",
            "//input[contains(@name, 'captcha')]",
            "//*[contains(text(), 'CAPTCHA')]",
            "//*[contains(text(), 'Sicherheitscode')]",
        ]
        for indicator in captcha_indicators:
            try:
                if self.driver.find_elements(By.XPATH, indicator):
                    return True
            except Exception:
                continue
        return False

    def extract_contact_info(self):
        page_text = self.driver.find_element(By.TAG_NAME, "body").text

        email_pattern = r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
        emails = re.findall(email_pattern, page_text)

        phone_patterns = [
            r"\+49[-\s]?\(?0?\)?[-\s]?\d{1,4}[-\s]?\d{1,8}",
            r"0\d{1,4}[-\s]?\d{1,8}",
            r"\(0\d{1,4}\)[-\s]?\d{1,8}",
        ]
        phones = []
        for pattern in phone_patterns:
            phones.extend(re.findall(pattern, page_text))

        phones = list(set(phones))
        arbeitsgeber_match = ARBEITGEBER_PATTERN.search(page_text)
        arbeitsgeber = arbeitsgeber_match.group(0) if arbeitsgeber_match else None
        return (emails[0] if emails else None, phones[0] if phones else None, arbeitsgeber)

    def process_job(self, job: Dict) -> Dict:
        try:
            self.driver.get(job.get("url", ""))
            time.sleep(3)

            if self.check_for_captcha():
                self.stats["captchas_encountered"] += 1
                if self.captcha_handler.handle_captcha(self.driver):
                    self.stats["captchas_solved"] += 1
                    time.sleep(2)
                else:
                    job["email"] = "CAPTCHA_FAILED"
                    job["phone"] = None
                    job["email_extracted"] = False
                    self.stats["failed"] += 1
                    return job

            email, phone, arbeitsgeber = self.extract_contact_info()
            normalized_email = self._normalize_email(email)
            if normalized_email and normalized_email in self.known_emails:
                job["email"] = "DUPLICATE_EMAIL_SKIPPED"
                job["phone"] = phone
                job["arbeitsgeber"] = arbeitsgeber
                job["email_extracted"] = False
                self.stats["processed"] += 1
                return job

            job["email"] = email
            job["phone"] = phone
            job["arbeitsgeber"] = arbeitsgeber
            job["email_extracted"] = True

            self.stats["processed"] += 1
            if normalized_email:
                self.stats["emails_found"] += 1
                self.known_emails.add(normalized_email)

        except Exception as exc:
            logger.error("Error processing job: %s", exc)
            job["email"] = f"ERROR: {exc}"
            job["phone"] = None
            job["arbeitsgeber"] = None
            job["email_extracted"] = False
            self.stats["failed"] += 1

        return job

    def save_progress(self, jobs: List[Dict], index: int):
        with open("auto_extraction_progress.json", "w", encoding="utf-8") as f:
            json.dump(
                {
                    "last_index": index,
                    "total": len(jobs),
                    "stats": self.stats,
                    "jobs": jobs[: index + 1],
                },
                f,
                ensure_ascii=False,
                indent=2,
            )
        pd.DataFrame(jobs[: index + 1]).to_csv(
            "auto_extraction_progress.csv", index=False, encoding="utf-8"
        )

    def close(self):
        try:
            self.driver.quit()
        except Exception:
            pass
