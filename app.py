import logging
import threading
import time
import json
import smtplib
import re
from pathlib import Path
from typing import Dict, Iterable, List, Set, Tuple
from concurrent.futures import ThreadPoolExecutor, as_completed
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email import encoders

import pandas as pd
from dotenv import load_dotenv
from flask import Flask, jsonify, redirect, render_template, request, send_file, session, url_for

from scraper.email_extractor import EmailExtractor
from scraper.enhanced_api_scraper import EnhancedJobScraper
from scraper.working_email_extractor import WorkingEmailExtractor

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

load_dotenv()

app = Flask(__name__)
app.secret_key = "your-secret-key-here"

# Your CAPTCHA credentials - hardcoded for now
CAPTCHA_USERID = "sibbianas13@gmail.com"
CAPTCHA_APIKEY = "oJmEXAtnpO1ZfxyfhGj8"

status_lock = threading.Lock()
search_cache = {
    "jobs": [],
    "keyword": "",
    "location": "",
}

extraction_status = {
    "is_running": False,
    "stop_requested": False,
    "paused": False,
    "continue_requested": False,
    "current_index": 0,
    "total_jobs": 0,
    "captcha_needed": False,
    "captcha_solved": False,
    "jobs": [],
    "last_error": "",
}

auto_extraction_status = {
    "is_running": False,
    "stop_requested": False,
    "paused": False,
    "continue_requested": False,
    "current_index": 0,
    "total_jobs": 0,
    "emails_found": 0,
    "captchas_solved": 0,
    "failed": 0,
    "jobs": [],
    "last_error": "",
}

DEFAULT_MAX_JOBS = 8000
SEARCH_CACHE_FILE = Path("search_cache.json")
PLACEHOLDER_PATTERN = re.compile(r"{{\s*([^{}]+?)\s*}}")
NAME_PATTERN = r"[A-ZÄÖÜ][A-Za-zÄÖÜäöüß'.-]+"
ARBEITGEBER_PATTERN = re.compile(
    rf"\b(?:Frau|Herr|Herrn)\s+{NAME_PATTERN}(?:\s+{NAME_PATTERN}){{0,3}}\b"
)


def _normalize_email(value) -> str:
    if not value:
        return ""
    return str(value).strip().lower()


def _extract_valid_emails_from_records(records: Iterable[Dict]) -> Set[str]:
    emails: Set[str] = set()
    for job in records:
        email = _normalize_email(job.get("email"))
        if email and "@" in email and not email.startswith("error:") and email != "captcha_failed":
            emails.add(email)
    return emails


def _is_valid_email(value) -> bool:
    email = _normalize_email(value)
    return bool(email and "@" in email and not email.startswith("error:") and email != "captcha_failed")


def _extract_arbeitsgeber_from_text(value: str) -> str:
    if not value:
        return ""
    match = ARBEITGEBER_PATTERN.search(value)
    return match.group(0) if match else ""


def _prepare_download_jobs(jobs: Iterable[Dict]) -> List[Dict]:
    filtered: List[Dict] = []
    seen_emails: Set[str] = set()

    for job in jobs:
        raw_email = (job or {}).get("email")
        normalized_email = _normalize_email(raw_email)
        if not _is_valid_email(normalized_email):
            continue
        if normalized_email in seen_emails:
            continue
        seen_emails.add(normalized_email)

        row = dict(job or {})
        row["email"] = normalized_email

        arbeitsgeber = str(row.get("arbeitsgeber") or "").strip()
        if not arbeitsgeber:
            arbeitsgeber = _extract_arbeitsgeber_from_text(str(row.get("company") or ""))
        row["arbeitsgeber"] = arbeitsgeber
        filtered.append(row)

    return filtered


def _load_previously_collected_emails() -> Set[str]:
    known: Set[str] = set()
    candidates = [
        Path("extraction_results.csv"),
        Path("auto_extraction_results.csv"),
        Path("auto_extraction_progress.csv"),
    ]
    for file_path in candidates:
        if not file_path.exists():
            continue
        try:
            df = pd.read_csv(file_path)
            if "email" in df.columns:
                for value in df["email"].dropna().tolist():
                    email = _normalize_email(value)
                    if (
                        email
                        and "@" in email
                        and not email.startswith("error:")
                        and email != "captcha_failed"
                    ):
                        known.add(email)
        except Exception as exc:
            logger.warning("Could not load previous emails from %s: %s", file_path, exc)
    return known


def _save_search_cache_to_disk(jobs: Iterable[Dict], keyword: str, location: str) -> None:
    payload = {
        "keyword": keyword,
        "location": location,
        "jobs": list(jobs),
    }
    try:
        with SEARCH_CACHE_FILE.open("w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
    except Exception as exc:
        logger.warning("Could not persist search cache: %s", exc)


def _load_search_cache_from_disk() -> Dict:
    if not SEARCH_CACHE_FILE.exists():
        return {"jobs": [], "keyword": "", "location": ""}
    try:
        with SEARCH_CACHE_FILE.open("r", encoding="utf-8") as f:
            payload = json.load(f)
        jobs = payload.get("jobs", [])
        return {
            "jobs": jobs if isinstance(jobs, list) else [],
            "keyword": str(payload.get("keyword", "")),
            "location": str(payload.get("location", "")),
        }
    except Exception as exc:
        logger.warning("Could not read persisted search cache: %s", exc)
        return {"jobs": [], "keyword": "", "location": ""}


def _get_jobs_for_extraction() -> list:
    jobs = search_cache.get("jobs", [])
    if jobs:
        return jobs

    persisted = _load_search_cache_from_disk()
    jobs = persisted.get("jobs", [])
    if jobs:
        search_cache["jobs"] = jobs
        search_cache["keyword"] = persisted.get("keyword", "")
        search_cache["location"] = persisted.get("location", "")
    return jobs


def _create_email_message(
    sender_email: str,
    recipient_email: str,
    subject: str,
    body: str,
    attachment_path: str = "",
):
    message = MIMEMultipart()
    message["From"] = sender_email
    message["To"] = recipient_email
    message["Subject"] = subject
    message.attach(MIMEText(body, "plain", "utf-8"))

    if attachment_path:
        file_path = Path(attachment_path)
        if file_path.is_file():
            with file_path.open("rb") as attachment:
                part = MIMEBase("application", "octet-stream")
                part.set_payload(attachment.read())
            encoders.encode_base64(part)
            part.add_header(
                "Content-Disposition",
                f'attachment; filename="{file_path.name}"',
            )
            message.attach(part)
    return message


def _send_single_email(
    smtp_server: str,
    smtp_port: int,
    sender_email: str,
    sender_password: str,
    recipient: str,
    subject: str,
    body: str,
    attachment_path: str = "",
) -> Tuple[bool, str]:
    try:
        message = _create_email_message(
            sender_email=sender_email,
            recipient_email=recipient,
            subject=subject,
            body=body,
            attachment_path=attachment_path,
        )
        with smtplib.SMTP(smtp_server, smtp_port, timeout=30) as server:
            server.starttls()
            server.login(sender_email, sender_password)
            server.send_message(message)
        return True, ""
    except Exception as exc:
        return False, str(exc)


def _parse_recipient_lines(text: str) -> List[str]:
    if not text:
        return []
    candidates: List[str] = []
    for line in text.replace(",", "\n").splitlines():
        email = line.strip().lower()
        if email:
            candidates.append(email)
    deduped: List[str] = []
    seen = set()
    for email in candidates:
        if email in seen:
            continue
        seen.add(email)
        if "@" in email and "." in email.split("@")[-1]:
            deduped.append(email)
    return deduped


def _send_bulk_email_jobs(
    smtp_server: str,
    smtp_port: int,
    sender_email: str,
    sender_password: str,
    jobs: List[Dict],
    attachment_path: str = "",
    max_workers: int = 3,
    submit_delay_sec: float = 0.0,
) -> Dict:
    total = len(jobs)
    details = []
    sent = 0
    failed = 0

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_recipient = {}
        for job in jobs:
            recipient = job.get("recipient", "")
            subject = job.get("subject", "")
            body = job.get("body", "")
            future = executor.submit(
                _send_single_email,
                smtp_server,
                smtp_port,
                sender_email,
                sender_password,
                recipient,
                subject,
                body,
                attachment_path,
            )
            future_to_recipient[future] = recipient
            if submit_delay_sec > 0:
                time.sleep(submit_delay_sec)

        for future in as_completed(future_to_recipient):
            recipient = future_to_recipient[future]
            ok, error = future.result()
            details.append({"recipient": recipient, "ok": ok, "error": error})
            if ok:
                sent += 1
            else:
                failed += 1

    return {"total": total, "sent": sent, "failed": failed, "details": details}


def _render_template_with_context(template_text: str, context: Dict) -> str:
    if not template_text:
        return ""

    context_map = {str(k).strip().lower(): str(v) for k, v in context.items() if v is not None}

    def _replace(match):
        key = match.group(1).strip().lower()
        return context_map.get(key, "")

    return PLACEHOLDER_PATTERN.sub(_replace, template_text)


def _load_recipients_from_spreadsheet(file_storage) -> Tuple[List[Dict], List[str]]:
    filename = (file_storage.filename or "").strip()
    suffix = Path(filename).suffix.lower()
    if suffix == ".csv":
        df = pd.read_csv(file_storage)
    elif suffix in {".xlsx", ".xls"}:
        df = pd.read_excel(file_storage)
    else:
        raise ValueError("Unsupported file type. Use .csv, .xlsx, or .xls")

    if df.empty:
        return [], []

    original_columns = [str(c) for c in df.columns]
    col_lookup = {str(c).strip().lower(): str(c) for c in df.columns}
    email_candidates = ["email", "emails", "e-mail", "mail", "recipient", "to"]
    email_col = ""
    for candidate in email_candidates:
        if candidate in col_lookup:
            email_col = col_lookup[candidate]
            break

    if not email_col:
        raise ValueError(
            f"No email column found. Expected one of: {', '.join(email_candidates)}"
        )

    rows: List[Dict] = []
    seen = set()
    for _, row in df.iterrows():
        email_value = _normalize_email(row.get(email_col))
        if not email_value or "@" not in email_value:
            continue
        if email_value in seen:
            continue
        seen.add(email_value)

        context: Dict[str, str] = {}
        for col in df.columns:
            value = row.get(col)
            if pd.isna(value):
                continue
            context[str(col).strip()] = str(value).strip()
        context["email"] = email_value
        rows.append({"recipient": email_value, "context": context})

    return rows, original_columns


def _set_status(**kwargs):
    with status_lock:
        extraction_status.update(kwargs)


def _set_auto_status(**kwargs):
    with status_lock:
        auto_extraction_status.update(kwargs)


def _wait_for_continue_manual(error_message: str) -> bool:
    _set_status(paused=True, continue_requested=False, last_error=error_message)
    while True:
        time.sleep(1)
        with status_lock:
            if extraction_status["stop_requested"] or not extraction_status["is_running"]:
                extraction_status["paused"] = False
                return False
            if extraction_status["continue_requested"]:
                extraction_status["paused"] = False
                extraction_status["continue_requested"] = False
                extraction_status["last_error"] = ""
                return True


def _wait_for_continue_auto(error_message: str) -> bool:
    _set_auto_status(paused=True, continue_requested=False, last_error=error_message)
    while True:
        time.sleep(1)
        with status_lock:
            if auto_extraction_status["stop_requested"] or not auto_extraction_status["is_running"]:
                auto_extraction_status["paused"] = False
                return False
            if auto_extraction_status["continue_requested"]:
                auto_extraction_status["paused"] = False
                auto_extraction_status["continue_requested"] = False
                auto_extraction_status["last_error"] = ""
                return True


def run_email_extraction():
    extractor = None
    try:
        with status_lock:
            jobs = extraction_status["jobs"]
        seen_emails = _load_previously_collected_emails() | _extract_valid_emails_from_records(jobs)
        extractor = EmailExtractor(headless=False)

        for i in range(len(jobs)):
            with status_lock:
                if not extraction_status["is_running"] or extraction_status["stop_requested"]:
                    break

            with status_lock:
                extraction_status["current_index"] = i

            job = jobs[i]
            job_url = job.get("url")
            if not job_url:
                job["email_extracted"] = False
                job["email"] = "ERROR: Missing URL"
                continue

            try:
                extractor.driver.get(job_url)
                time.sleep(1.5)

                if extractor.check_for_captcha():
                    extractor.save_captcha_snapshot("static")
                    _set_status(captcha_needed=True, captcha_solved=False)

                    while True:
                        time.sleep(1)
                        with status_lock:
                            solved = extraction_status["captcha_solved"]
                            running = extraction_status["is_running"]
                            stop_requested = extraction_status["stop_requested"]
                        if not running:
                            return
                        if stop_requested:
                            return
                        if solved:
                            _set_status(captcha_needed=False)
                            break

                email, phone, arbeitsgeber = extractor.extract_contact_info()
                normalized_email = _normalize_email(email)
                if normalized_email and normalized_email in seen_emails:
                    job["email"] = "DUPLICATE_EMAIL_SKIPPED"
                    job["phone"] = phone
                    job["arbeitsgeber"] = arbeitsgeber
                    job["email_extracted"] = False
                    continue

                job["email"] = email
                job["phone"] = phone
                job["arbeitsgeber"] = arbeitsgeber
                job["email_extracted"] = True
                if normalized_email:
                    seen_emails.add(normalized_email)

                if i % 10 == 0:
                    extractor.save_progress(jobs, i)

            except Exception as exc:
                job["email"] = f"ERROR: {exc}"
                job["arbeitsgeber"] = None
                job["email_extracted"] = False
                logger.error("Error processing job %s: %s", job.get("reference"), exc)
                if not _wait_for_continue_manual(str(exc)):
                    break

            time.sleep(0.8)

        if jobs:
            extractor.save_progress(jobs, len(jobs) - 1)

        with status_lock:
            stop_requested = extraction_status["stop_requested"]
            current_index = extraction_status["current_index"]
        _set_status(
            is_running=False,
            current_index=current_index if stop_requested else len(jobs),
            captcha_needed=False,
            paused=False,
            continue_requested=False,
        )

    except Exception as exc:
        logger.error("Extraction error: %s", exc)
        _set_status(is_running=False, last_error=str(exc), captcha_needed=False)
    finally:
        if extractor:
            extractor.close()


def run_auto_extraction():
    extractor = None
    try:
        with status_lock:
            jobs = auto_extraction_status["jobs"]
            start_index = auto_extraction_status["current_index"]

        existing_emails = _load_previously_collected_emails() | _extract_valid_emails_from_records(
            jobs[:start_index]
        )
        extractor = WorkingEmailExtractor(
            captcha_userid=CAPTCHA_USERID,
            captcha_apikey=CAPTCHA_APIKEY,
            headless=False,
            known_emails=existing_emails,
        )

        for i in range(start_index, len(jobs)):
            with status_lock:
                if not auto_extraction_status["is_running"] or auto_extraction_status["stop_requested"]:
                    break

            with status_lock:
                auto_extraction_status["current_index"] = i

            failed_before = extractor.stats["failed"]
            jobs[i] = extractor.process_job(jobs[i])
            failed_after = extractor.stats["failed"]

            _set_auto_status(
                emails_found=extractor.stats["emails_found"],
                captchas_solved=extractor.stats["captchas_solved"],
                failed=extractor.stats["failed"],
            )

            if failed_after > failed_before:
                error_message = str(jobs[i].get("email") or "Job failed")
                if not _wait_for_continue_auto(error_message):
                    break

            if (i + 1) % 10 == 0:
                extractor.save_progress(jobs, i)
            time.sleep(1)

        if jobs:
            extractor.save_progress(jobs, len(jobs) - 1)

        with status_lock:
            stop_requested = auto_extraction_status["stop_requested"]
            current_index = auto_extraction_status["current_index"]
        _set_auto_status(
            is_running=False,
            current_index=current_index if stop_requested else len(jobs),
            paused=False,
            continue_requested=False,
        )

    except Exception as exc:
        logger.error("Auto extraction error: %s", exc)
        _set_auto_status(is_running=False, last_error=str(exc))
    finally:
        if extractor:
            extractor.close()


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/create-anschreibens")
def create_anschreibens():
    return render_template("create_anschreibens.html")


@app.route("/send-emails", methods=["GET", "POST"])
def send_emails():
    form_data = {
        "smtp_server": "smtp.gmail.com",
        "smtp_port": "587",
        "sender_email": "",
        "subject": "",
        "body": "",
        "recipients_text": "",
        "recipient_source": "manual",
        "max_workers": "1",
        "submit_delay_sec": "10",
        "attachment_path": "",
        "daily_limit": "100",
    }
    result = None
    page_error = ""
    page_warning = ""
    detected_columns: List[str] = []

    if request.method == "POST":
        form_data["smtp_server"] = request.form.get("smtp_server", "").strip()
        form_data["smtp_port"] = request.form.get("smtp_port", "587").strip()
        form_data["sender_email"] = request.form.get("sender_email", "").strip()
        sender_password = request.form.get("sender_password", "").strip()
        form_data["subject"] = request.form.get("subject", "").strip()
        form_data["body"] = request.form.get("body", "").strip()
        form_data["recipients_text"] = request.form.get("recipients_text", "")
        form_data["recipient_source"] = request.form.get("recipient_source", "manual").strip()
        form_data["max_workers"] = request.form.get("max_workers", "1").strip()
        form_data["submit_delay_sec"] = request.form.get("submit_delay_sec", "10").strip()
        form_data["attachment_path"] = request.form.get("attachment_path", "").strip()
        form_data["daily_limit"] = request.form.get("daily_limit", "100").strip()

        jobs: List[Dict] = []
        recipients = _parse_recipient_lines(form_data["recipients_text"])
        if form_data["recipient_source"] == "collected":
            recipients = sorted(_load_previously_collected_emails())
        elif form_data["recipient_source"] == "excel":
            spreadsheet_file = request.files.get("recipients_file")
            if not spreadsheet_file or not (spreadsheet_file.filename or "").strip():
                page_error = "Please upload a CSV/XLSX file when recipient source is Spreadsheet."
            else:
                try:
                    entries, detected_columns = _load_recipients_from_spreadsheet(spreadsheet_file)
                    for entry in entries:
                        jobs.append(
                            {
                                "recipient": entry["recipient"],
                                "subject": _render_template_with_context(
                                    form_data["subject"], entry["context"]
                                ),
                                "body": _render_template_with_context(
                                    form_data["body"], entry["context"]
                                ),
                            }
                        )
                except Exception as exc:
                    page_error = f"Failed to parse spreadsheet: {exc}"

        if not jobs and recipients:
            for recipient in recipients:
                jobs.append(
                    {
                        "recipient": recipient,
                        "subject": form_data["subject"],
                        "body": form_data["body"],
                    }
                )

        try:
            smtp_port = int(form_data["smtp_port"])
            max_workers = max(1, min(10, int(form_data["max_workers"])))
            submit_delay_sec = max(0.0, float(form_data["submit_delay_sec"]))
            daily_limit = max(1, int(form_data["daily_limit"]))
        except ValueError:
            smtp_port = 587
            max_workers = 1
            submit_delay_sec = 10.0
            daily_limit = 100
            page_error = "Invalid numeric settings. Using safe defaults."

        smtp_server_lower = form_data["smtp_server"].strip().lower()
        is_gmail = "gmail" in smtp_server_lower
        if is_gmail:
            adjusted = []
            if max_workers > 2:
                max_workers = 2
                adjusted.append("Parallel Workers capped to 2 for Gmail safety.")
            if submit_delay_sec < 5:
                submit_delay_sec = 5
                adjusted.append("Delay raised to 5s minimum for Gmail safety.")
            if daily_limit > 500:
                daily_limit = 500
                adjusted.append("Daily limit capped to 500 for Gmail.")
            if adjusted:
                page_warning = " ".join(adjusted)
            form_data["max_workers"] = str(max_workers)
            form_data["submit_delay_sec"] = str(int(submit_delay_sec) if submit_delay_sec.is_integer() else submit_delay_sec)
            form_data["daily_limit"] = str(daily_limit)

        if jobs and daily_limit < len(jobs):
            jobs = jobs[:daily_limit]
            limit_msg = f"Sending limited to first {daily_limit} recipients."
            page_warning = f"{page_warning} {limit_msg}".strip()

        if not form_data["smtp_server"] or not form_data["sender_email"] or not sender_password:
            page_error = "SMTP server, sender email, and app password are required."
        elif not form_data["subject"] or not form_data["body"]:
            page_error = "Subject and email body are required."
        elif not jobs:
            page_error = "No valid recipients found."
        elif form_data["attachment_path"] and not Path(form_data["attachment_path"]).is_file():
            page_error = "Attachment file path does not exist."
        else:
            result = _send_bulk_email_jobs(
                smtp_server=form_data["smtp_server"],
                smtp_port=smtp_port,
                sender_email=form_data["sender_email"],
                sender_password=sender_password,
                jobs=jobs,
                attachment_path=form_data["attachment_path"],
                max_workers=max_workers,
                submit_delay_sec=submit_delay_sec,
            )

    return render_template(
        "send_emails.html",
        form_data=form_data,
        result=result,
        page_error=page_error,
        page_warning=page_warning,
        detected_columns=detected_columns,
    )


@app.route("/search", methods=["POST"])
def search():
    keyword = request.form.get("keyword", "").strip()
    location = request.form.get("location", "").strip()

    try:
        scraper = EnhancedJobScraper()
        jobs = scraper.fetch_all_jobs(keyword, location, max_jobs=DEFAULT_MAX_JOBS)

        search_cache["jobs"] = jobs
        search_cache["keyword"] = keyword
        search_cache["location"] = location
        _save_search_cache_to_disk(jobs, keyword, location)
        session["last_search_meta"] = {
            "keyword": keyword,
            "location": location,
            "total": len(jobs),
        }

        return render_template(
            "results.html",
            jobs=jobs,
            keyword=keyword,
            location=location,
            total=len(jobs),
        )
    except Exception as exc:
        return render_template("error.html", error=str(exc))


@app.route("/api/search")
def api_search():
    keyword = request.args.get("keyword", "").strip()
    location = request.args.get("location", "").strip()
    max_jobs = int(request.args.get("max_jobs", DEFAULT_MAX_JOBS))

    scraper = EnhancedJobScraper()
    jobs = scraper.fetch_all_jobs(keyword, location, max_jobs=max_jobs)

    search_cache["jobs"] = jobs
    search_cache["keyword"] = keyword
    search_cache["location"] = location
    _save_search_cache_to_disk(jobs, keyword, location)

    return jsonify({"status": "success", "total": len(jobs), "jobs": jobs})


@app.route("/extract_emails", methods=["POST"])
def start_email_extraction():
    with status_lock:
        if extraction_status["is_running"]:
            return redirect(url_for("extraction_progress"))

    jobs = _get_jobs_for_extraction()
    if not jobs:
        return jsonify({"error": "No jobs to process. Run a search first."}), 400

    _set_status(
        is_running=True,
        stop_requested=False,
        paused=False,
        continue_requested=False,
        current_index=0,
        total_jobs=len(jobs),
        captcha_needed=False,
        captcha_solved=False,
        jobs=jobs,
        last_error="",
    )

    thread = threading.Thread(target=run_email_extraction, daemon=True)
    thread.start()

    return redirect(url_for("extraction_progress"))


@app.route("/auto_extract_emails", methods=["POST"])
def start_auto_extraction():
    with status_lock:
        if auto_extraction_status["is_running"]:
            return redirect(url_for("auto_extraction_progress"))

    jobs = _get_jobs_for_extraction()
    if not jobs:
        return jsonify({"error": "No jobs to process. Run a search first."}), 400

    _set_auto_status(
        is_running=True,
        stop_requested=False,
        paused=False,
        continue_requested=False,
        current_index=0,
        total_jobs=len(jobs),
        emails_found=0,
        captchas_solved=0,
        failed=0,
        jobs=[dict(job) for job in jobs],
        last_error="",
    )

    thread = threading.Thread(target=run_auto_extraction, daemon=True)
    thread.start()

    return redirect(url_for("auto_extraction_progress"))


@app.route("/extraction_progress")
def extraction_progress():
    with status_lock:
        status_snapshot = dict(extraction_status)
    return render_template("extraction_progress.html", status=status_snapshot)


@app.route("/auto_extraction_progress")
def auto_extraction_progress():
    with status_lock:
        status_snapshot = dict(auto_extraction_status)
    return render_template("auto_extraction_progress.html", status=status_snapshot)


@app.route("/api/extraction_status")
def api_extraction_status():
    with status_lock:
        total = extraction_status["total_jobs"]
        current = extraction_status["current_index"]
        payload = {
            "is_running": extraction_status["is_running"],
            "stop_requested": extraction_status["stop_requested"],
            "paused": extraction_status["paused"],
            "current_index": current,
            "total_jobs": total,
            "captcha_needed": extraction_status["captcha_needed"],
            "last_error": extraction_status["last_error"],
            "percentage": (current / total * 100) if total else 0,
        }
    return jsonify(payload)


@app.route("/api/auto_extraction_status")
def api_auto_extraction_status():
    with status_lock:
        total = auto_extraction_status["total_jobs"]
        current = auto_extraction_status["current_index"]
        payload = {
            "is_running": auto_extraction_status["is_running"],
            "stop_requested": auto_extraction_status["stop_requested"],
            "paused": auto_extraction_status["paused"],
            "current_index": current,
            "total_jobs": total,
            "emails_found": auto_extraction_status["emails_found"],
            "captchas_solved": auto_extraction_status["captchas_solved"],
            "failed": auto_extraction_status["failed"],
            "last_error": auto_extraction_status["last_error"],
            "percentage": (current / total * 100) if total else 0,
        }
    return jsonify(payload)


@app.route("/captcha_solve")
def captcha_solve():
    return render_template("captcha_solve.html")


@app.route("/api/captcha_solved", methods=["POST"])
def captcha_solved():
    _set_status(captcha_needed=False, captcha_solved=True)
    return jsonify({"status": "success"})


@app.route("/api/stop_extraction", methods=["POST"])
def stop_extraction():
    with status_lock:
        if not extraction_status["jobs"]:
            return jsonify({"status": "error", "message": "No extraction in progress."}), 400
    _set_status(
        is_running=False,
        stop_requested=True,
        captcha_needed=False,
        paused=False,
        continue_requested=False,
    )
    return jsonify({"status": "success", "message": "Extraction stop requested."})


@app.route("/api/stop_auto_extraction", methods=["POST"])
def stop_auto_extraction():
    with status_lock:
        if not auto_extraction_status["jobs"]:
            return jsonify({"status": "error", "message": "No auto extraction in progress."}), 400
    _set_auto_status(is_running=False, stop_requested=True, paused=False, continue_requested=False)
    return jsonify({"status": "success", "message": "Auto extraction stop requested."})


@app.route("/api/continue_extraction", methods=["POST"])
def continue_extraction():
    with status_lock:
        if not extraction_status["paused"]:
            return jsonify({"status": "error", "message": "Extraction is not paused."}), 400
    _set_status(is_running=True, continue_requested=True, paused=False)
    return jsonify({"status": "success", "message": "Continue requested."})


@app.route("/api/continue_auto_extraction", methods=["POST"])
def continue_auto_extraction():
    with status_lock:
        if not auto_extraction_status["paused"]:
            return jsonify({"status": "error", "message": "Auto extraction is not paused."}), 400
    _set_auto_status(is_running=True, continue_requested=True, paused=False)
    return jsonify({"status": "success", "message": "Continue requested."})


@app.route("/download_results")
def download_results():
    with status_lock:
        jobs = list(extraction_status.get("jobs", []))

    if not jobs:
        return jsonify({"error": "No extracted results available."}), 400

    jobs = _prepare_download_jobs(jobs)
    if not jobs:
        return jsonify({"error": "No jobs with valid email available for download."}), 400

    temp_file = Path("extraction_results.csv")
    pd.DataFrame(jobs).to_csv(temp_file, index=False, encoding="utf-8")

    return send_file(temp_file, as_attachment=True, download_name="jobs_with_emails.csv")


@app.route("/download_auto_results")
def download_auto_results():
    with status_lock:
        jobs = list(auto_extraction_status.get("jobs", []))

    if not jobs:
        return jsonify({"error": "No auto extraction results available."}), 400

    jobs = _prepare_download_jobs(jobs)
    if not jobs:
        return jsonify({"error": "No jobs with valid email available for download."}), 400

    temp_file = Path("auto_extraction_results.csv")
    pd.DataFrame(jobs).to_csv(temp_file, index=False, encoding="utf-8")

    return send_file(
        temp_file, as_attachment=True, download_name="jobs_with_emails_auto.csv"
    )


@app.route("/job/<path:refnr>")
def job_detail(refnr):
    return f"Job details for reference: {refnr}"


if __name__ == "__main__":
    app.run(debug=True)
