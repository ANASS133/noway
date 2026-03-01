from scraper.true_captcha_solver import TrueCaptchaSolver
import os

USERID = "sibbianas13@gmail.com"
APIKEY = "oJmEXAtnpO1ZfxyfhGj8"


def test_with_file(image_path: str):
    print(f"Testing CAPTCHA solver with: {image_path}")
    solver = TrueCaptchaSolver(USERID, APIKEY)

    if not os.path.exists(image_path):
        print(f"File not found: {image_path}")
        return

    result = solver.solve_from_file(image_path)
    if result:
        print(f"SUCCESS: '{result}'")
    else:
        print("FAILED to solve CAPTCHA")


if __name__ == "__main__":
    test_with_file("test_captcha.png")
