import base64
import logging
from typing import Optional

import requests

logger = logging.getLogger(__name__)


class TrueCaptchaSolver:
    def __init__(self, userid: str, apikey: str):
        self.userid = userid
        self.apikey = apikey
        self.api_url = "https://api.apitruecaptcha.org/one/gettext"
        self.timeout = 30

    def solve_captcha(self, image_data: bytes) -> Optional[str]:
        if not self.userid or not self.apikey:
            logger.error("TrueCAPTCHA credentials are missing")
            return None

        try:
            payload = {
                "userid": self.userid,
                "apikey": self.apikey,
                "data": base64.b64encode(image_data).decode("utf-8"),
            }

            response = requests.post(self.api_url, json=payload, timeout=self.timeout)
            response.raise_for_status()
            result = response.json()

            captcha_text = (
                result.get("result")
                or result.get("text")
                or result.get("code")
                or result.get("captcha")
                or result.get("captcha_text")
                or result.get("answer")
            )
            return captcha_text.strip() if captcha_text else None
        except requests.RequestException as exc:
            logger.error("TrueCAPTCHA request failed: %s", exc)
            return None
        except Exception as exc:
            logger.error("Error solving CAPTCHA: %s", exc)
            return None

    def solve_from_screenshot(self, driver, element=None) -> Optional[str]:
        image_data = element.screenshot_as_png if element else driver.get_screenshot_as_png()
        return self.solve_captcha(image_data)
