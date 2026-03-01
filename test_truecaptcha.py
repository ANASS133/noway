import requests

from scraper.true_captcha_solver import TrueCaptchaSolver

USERID = "sibbianas13@gmail.com"
APIKEY = "oJmEXAtnpO1ZfxyfhGj8"


def test_api_directly():
    print("Testing TrueCAPTCHA API directly...")
    print(f"UserID: {USERID}")
    print(f"API Key: {APIKEY[:5]}...{APIKEY[-5:]}")

    solver = TrueCaptchaSolver(USERID, APIKEY)
    _ = solver

    payload = {"userid": USERID, "apikey": APIKEY, "data": "test"}

    try:
        response = requests.post(
            "https://api.apitruecaptcha.org/one/gettext", json=payload, timeout=10
        )
        print(f"API Response Status: {response.status_code}")
        print(f"API Response: {response.text}")
    except Exception as exc:
        print(f"Error: {exc}")


if __name__ == "__main__":
    test_api_directly()
