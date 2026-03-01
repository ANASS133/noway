import json
import base64
import logging
import re
import time
from typing import Dict, List, Optional

import pandas as pd
import requests
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.service import Service
from webdriver_manager.chrome import ChromeDriverManager

from .captcha_solver import TrueCaptchaSolver

logger = logging.getLogger(__name__)


class AutoEmailExtractor:
    def __init__(self, captcha_userid: str, captcha_apikey: str, headless: bool = True):
        self.setup_driver(headless)
        self.captcha_solver = TrueCaptchaSolver(captcha_userid, captcha_apikey)
        self.stats = {
            "processed": 0,
            "emails_found": 0,
            "captchas_solved": 0,
            "failed": 0,
        }

    def setup_driver(self, headless: bool):
        options = webdriver.ChromeOptions()
        if headless:
            options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)
        options.add_argument(
            "--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        )

        self.driver = webdriver.Chrome(
            service=Service(ChromeDriverManager().install()),
            options=options,
        )
        self.driver.execute_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )

    def find_image_captcha_element(self):
        captcha_selectors = [
            "//img[contains(translate(@src,'CAPTCHA','captcha'), 'captcha')]",
            "//img[contains(translate(@alt,'CAPTCHA','captcha'), 'captcha')]",
            "//div[contains(translate(@class,'CAPTCHA','captcha'), 'captcha')]//img",
        ]
        for selector in captcha_selectors:
            try:
                elements = self.driver.find_elements(By.XPATH, selector)
                if elements:
                    return elements[0]
            except Exception:
                continue
        return None

    def has_recaptcha_marker(self) -> bool:
        selectors = [
            "//iframe[contains(@src, 'recaptcha')]",
            "//div[contains(@class, 'g-recaptcha')]",
            "//iframe[contains(@src, 'hcaptcha')]",
        ]
        for selector in selectors:
            try:
                if self.driver.find_elements(By.XPATH, selector):
                    return True
            except Exception:
                continue
        return False

    def is_blocked_page(self) -> bool:
        try:
            text = self.driver.find_element(By.TAG_NAME, "body").text.lower()
        except Exception:
            return False
        indicators = [
            "sicherheitsabfrage",
            "security check",
            "kein roboter",
            "captcha",
            "unusual traffic",
            "ungewöhnlicher verkehr",
        ]
        return any(ind in text for ind in indicators)

    def handle_captcha(self) -> bool:
        captcha_element = self.find_image_captcha_element()
        has_recaptcha = self.has_recaptcha_marker()
        blocked = self.is_blocked_page()

        # If page is not blocked, continue even if recaptcha badges/iframes exist.
        if not blocked:
            return True

        # TrueCAPTCHA OCR endpoint cannot solve interactive reCAPTCHA/hCaptcha challenges.
        if has_recaptcha and not captcha_element:
            logger.warning("Blocked by reCAPTCHA/hCaptcha challenge, unsupported by OCR flow")
            return False

        try:
            captcha_text: Optional[str] = None
            img_src = captcha_element.get_attribute("src") if captcha_element else None

            if img_src and img_src.startswith("data:image"):
                image_bytes = base64.b64decode(img_src.split(",", 1)[1])
                captcha_text = self.captcha_solver.solve_captcha(image_bytes)
            elif img_src and img_src.startswith("http"):
                img_response = requests.get(img_src, timeout=20)
                if img_response.status_code == 200:
                    captcha_text = self.captcha_solver.solve_captcha(img_response.content)
            else:
                captcha_text = self.captcha_solver.solve_from_screenshot(
                    self.driver, captcha_element
                )

            if not captcha_text:
                return False

            input_fields = self.driver.find_elements(
                By.XPATH, "//input[contains(@name, 'captcha') or contains(@id, 'captcha')]"
            )
            if not input_fields:
                return False

            input_fields[0].clear()
            input_fields[0].send_keys(captcha_text)

            submit_btns = self.driver.find_elements(
                By.XPATH, "//button[@type='submit'] | //input[@type='submit']"
            )
            if submit_btns:
                submit_btns[0].click()
                time.sleep(2)

            if not self.is_blocked_page():
                self.stats["captchas_solved"] += 1
                return True
            return False
        except Exception as exc:
            logger.error("Error handling CAPTCHA: %s", exc)
            return False

    def extract_contact_info(self) -> tuple:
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

        return (emails[0] if emails else None, phones[0] if phones else None)

    def process_job(self, job: Dict) -> Dict:
        try:
            self.driver.get(job.get("url", ""))
            time.sleep(2)

            if self.is_blocked_page():
                for attempt in range(3):
                    if self.handle_captcha():
                        break
                    if attempt == 2:
                        job["email"] = "CAPTCHA_FAILED"
                        job["phone"] = None
                        job["email_extracted"] = False
                        self.stats["failed"] += 1
                        return job
                    time.sleep(2)

            email, phone = self.extract_contact_info()
            job["email"] = email
            job["phone"] = phone
            job["email_extracted"] = True

            self.stats["processed"] += 1
            if email:
                self.stats["emails_found"] += 1
        except Exception as exc:
            job["email"] = f"ERROR: {exc}"
            job["phone"] = None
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
