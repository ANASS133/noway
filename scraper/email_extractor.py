import json
import logging
import re
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.service import Service
from webdriver_manager.chrome import ChromeDriverManager

logger = logging.getLogger(__name__)


NAME_PATTERN = r"[A-ZÄÖÜ][A-Za-zÄÖÜäöüß'.-]+"
ARBEITGEBER_PATTERN = re.compile(
    rf"\b(?:Frau|Herr|Herrn)\s+{NAME_PATTERN}(?:\s+{NAME_PATTERN}){{0,3}}\b"
)


class EmailExtractor:
    """Visit job detail pages and extract contact info with manual CAPTCHA pause."""

    def __init__(self, headless: bool = False):
        self.setup_driver(headless)
        self.captcha_solved = False

    def setup_driver(self, headless: bool):
        options = webdriver.ChromeOptions()
        if headless:
            options.add_argument("--headless")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)

        self.driver = webdriver.Chrome(
            service=Service(ChromeDriverManager().install()),
            options=options,
        )

    def check_for_captcha(self) -> bool:
        captcha_indicators = [
            "//iframe[contains(@src, 'recaptcha')]",
            "//div[contains(@class, 'g-recaptcha')]",
            "//*[contains(text(), 'CAPTCHA')]",
            "//*[contains(text(), 'Sicherheitsabfrage')]",
            "//img[contains(@src, 'captcha')]",
        ]

        for indicator in captcha_indicators:
            try:
                if self.driver.find_elements(By.XPATH, indicator):
                    return True
            except Exception:
                continue

        return False

    def save_captcha_snapshot(self, static_dir: str = "static") -> str:
        Path(static_dir).mkdir(parents=True, exist_ok=True)
        image_path = Path(static_dir) / "captcha_latest.png"
        self.driver.save_screenshot(str(image_path))
        return str(image_path)

    def extract_contact_info(self) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        page_text = self.driver.find_element(By.TAG_NAME, "body").text

        email_pattern = r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
        emails = re.findall(email_pattern, page_text)

        phone_patterns = [
            r"\+49[-\s]?\(?0?\)?[-\s]?\d{1,4}[-\s]?\d{1,10}",
            r"0\d{1,4}[-\s]?\d{1,10}",
            r"\(0\d{1,4}\)[-\s]?\d{1,10}",
        ]

        phones: List[str] = []
        for pattern in phone_patterns:
            phones.extend(re.findall(pattern, page_text))

        arbeitsgeber_match = ARBEITGEBER_PATTERN.search(page_text)
        arbeitsgeber = arbeitsgeber_match.group(0) if arbeitsgeber_match else None

        return (
            emails[0] if emails else None,
            phones[0] if phones else None,
            arbeitsgeber,
        )

    def save_progress(self, jobs: List[Dict], index: int, base_name: str = "extraction_progress"):
        payload = {
            "last_index": index,
            "total": len(jobs),
            "jobs": jobs,
        }
        with open(f"{base_name}.json", "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

        pd.DataFrame(jobs).to_csv(f"{base_name}.csv", index=False, encoding="utf-8")

    def close(self):
        try:
            self.driver.quit()
        except Exception:
            pass
