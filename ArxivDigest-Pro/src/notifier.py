"""Multi-channel notification dispatcher: SMTP (with PDF attachments), SendGrid, Feishu, DingTalk, WeCom, Telegram.

Environment variable names are accepted in both the "settings UI" spelling and the
legacy ".env.template" spelling, because the dashboard writes SMTP_USER / SMTP_PASS /
EMAIL_TO while the original template documented SMTP_USERNAME / SMTP_PASSWORD / TO_EMAIL.
"""
import base64
import datetime
import html as _html
import json
import logging
import os
import secrets
import smtplib
import tempfile
import uuid
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid, parseaddr
from typing import Any, Dict, List, Optional, Tuple

import requests

from llm_client import is_placeholder_value

logger = logging.getLogger(__name__)

# Ports that speak implicit TLS from the first byte.
SSL_PORTS = {465, 994, 8465}

# Known-good (port, mode) pairs per provider, tried after the port the user configured.
SMTP_TRANSPORT_HINTS: Dict[str, List[Tuple[int, str]]] = {
    "smtp.gmail.com": [(465, "ssl"), (587, "starttls")],
    "smtp.qq.com": [(465, "ssl"), (587, "starttls")],
    "smtp.163.com": [(465, "ssl"), (994, "ssl"), (25, "starttls")],
    "smtp.126.com": [(465, "ssl")],
    "smtp.foxmail.com": [(465, "ssl")],
    "smtp.sina.com": [(465, "ssl")],
    "smtp.sohu.com": [(465, "ssl")],
    "smtp.aliyun.com": [(465, "ssl")],
    "smtp.ym.163.com": [(465, "ssl")],
    "smtp.office365.com": [(587, "starttls")],
    "smtp-mail.outlook.com": [(587, "starttls")],
    "smtp.live.com": [(587, "starttls")],
    "smtp.163.com.cn": [(465, "ssl")],
}

AUTH_HINT = (
    "QQ / 163 / 126 / Gmail 等邮箱必须使用「邮箱授权码」或「应用专用密码」，"
    "不能直接填登录密码。"
)


def _env(*names: str) -> str:
    """Return the first non-empty, non-placeholder environment variable among ``names``."""
    for name in names:
        value = os.getenv(name)
        if value and value.strip() and not is_placeholder_value(value):
            return value.strip()
    return ""


def resolve_smtp_config() -> Tuple[Dict[str, str], List[str]]:
    """Return (config, missing_keys) so the UI can explain why no mail was sent."""
    cfg = {
        "host": _env("SMTP_HOST"),
        "port": _env("SMTP_PORT") or "465",
        "username": _env("SMTP_USER", "SMTP_USERNAME"),
        "password": _env("SMTP_PASS", "SMTP_PASSWORD"),
        "from_email": _env("FROM_EMAIL", "SMTP_USER", "SMTP_USERNAME"),
        "to_email": _env("EMAIL_TO", "TO_EMAIL"),
    }
    missing = [
        key
        for key in ("host", "username", "password", "to_email")
        if not cfg.get(key)
    ]
    return cfg, missing


def smtp_status() -> Dict[str, Any]:
    """Human readable SMTP readiness report for the dashboard."""
    cfg, missing = resolve_smtp_config()
    return {
        "ready": not missing,
        "missing": missing,
        "host": cfg["host"],
        "port": cfg["port"],
        "username": cfg["username"],
        "to_email": cfg["to_email"],
        "has_password": bool(cfg["password"]),
    }


def _shrink_pdf_for_email(src: str, dest: str, max_edge: int = 1400, quality: int = 70) -> bool:
    """Re-encode a PDF's embedded images so a huge paper still fits Gmail's 25 MB limit.

    arXiv PDFs are frequently 20 MB+ of uncompressed figures. Base64 inflates them by a third,
    which pushes the message past most providers' ceiling, and the mail is then silently
    dropped - the user sees "sent" but nothing ever arrives.
    """
    try:
        from PIL import Image
        from pypdf import PdfReader, PdfWriter
    except ImportError as err:
        logger.debug("PDF shrink unavailable: %s", err)
        return False

    try:
        reader = PdfReader(src)
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        for page in writer.pages:
            for image_file in list(page.images):
                try:
                    img = image_file.image
                    if img is None:
                        continue
                    if max(img.size) > max_edge:
                        ratio = max_edge / max(img.size)
                        img = img.resize(
                            (max(1, int(img.width * ratio)), max(1, int(img.height * ratio))),
                            Image.LANCZOS,
                        )
                    if img.mode not in ("RGB", "L"):
                        img = img.convert("RGB")
                    image_file.replace(img, quality=quality)
                except Exception as err:  # noqa: BLE001 - one bad image must not kill the PDF
                    logger.debug("image shrink skipped: %s", err)
        with open(dest, "wb") as f:
            writer.write(f)
        return os.path.getsize(dest) > 1024
    except Exception as err:  # noqa: BLE001
        logger.warning("PDF shrink failed for %s: %s", src, err)
        if os.path.exists(dest):
            try:
                os.remove(dest)
            except OSError:
                pass
        return False


def _select_attachments_within_budget(
    pdf_paths: Optional[List[str]], max_total_mb: float = 100.0
) -> List[str]:
    """Select existing PDF files whose cumulative size stays under max_total_mb."""
    if not pdf_paths or max_total_mb <= 0:
        return []
    budget_bytes = int(max_total_mb * 1024 * 1024)
    selected: List[str] = []
    used = 0
    for path in pdf_paths:
        if not path or not os.path.isfile(path):
            continue
        size = os.path.getsize(path)
        if size <= 0:
            continue
        if used + size <= budget_bytes:
            selected.append(path)
            used += size
        else:
            logger.info(
                "Skipping email attachment %s (%.1f MB) to stay within %.1f MB limit.",
                os.path.basename(path),
                size / (1024 * 1024),
                max_total_mb,
            )
    return selected


def _prepare_attachments(
    pdf_paths: Optional[List[str]], max_total_mb: float, safe_mb: float = 18.0
) -> Tuple[List[str], List[str]]:
    """Return (files to attach, human-readable notes about anything resized or skipped).

    Enforces a cumulative email budget (min(max_total_mb, safe_mb) for network mail, accounting
    for ~1.34x Base64 inflation so messages stay under Gmail/QQ/163 ~25 MB ceilings).
    Oversized PDFs are compressed into isolated per-call temp files; if still above the
    remaining budget after compression, they are skipped (kept as body links) rather than
    causing silent provider rejection.
    """
    notes: List[str] = []
    prepared: List[str] = []
    if not pdf_paths or max_total_mb <= 0:
        return prepared, notes

    effective_total_mb = min(float(max_total_mb), float(safe_mb)) if safe_mb > 0 else float(max_total_mb)
    total_budget_bytes = int(effective_total_mb * 1024 * 1024)
    used_bytes = 0
    mail_dir = os.path.join(tempfile.gettempdir(), f"arxivdigest_mail_{uuid.uuid4().hex[:8]}")

    for path in pdf_paths:
        if not path or not os.path.isfile(path):
            continue
        size = os.path.getsize(path)
        if size <= 0:
            continue
        fname = os.path.basename(path)
        if used_bytes + size <= total_budget_bytes:
            prepared.append(path)
            used_bytes += size
            continue

        # Attempt compression into isolated scratch directory
        os.makedirs(mail_dir, exist_ok=True)
        shrunk = os.path.join(mail_dir, fname)
        if _shrink_pdf_for_email(path, shrunk):
            new_size = os.path.getsize(shrunk)
            if new_size < size and used_bytes + new_size <= total_budget_bytes:
                notes.append(
                    f"{fname} 原始 {size / 1048576:.1f} MB，已压缩为 {new_size / 1048576:.1f} MB 以保证送达"
                )
                prepared.append(shrunk)
                used_bytes += new_size
                continue

        notes.append(
            f"{fname} 体积 {size / 1048576:.1f} MB 超出单封邮件安全总上限（{effective_total_mb:.1f} MB），"
            "已跳过附件以防邮箱拒收（正文仍保留 PDF 直链）"
        )
    return prepared, notes


def _transport_candidates(host: str, port: str) -> List[Tuple[int, str]]:
    """Ordered (port, mode) pairs to try: the configured one first, then known-good ones."""
    try:
        configured = int(str(port or "").strip() or 465)
    except ValueError:
        configured = 465
    out: List[Tuple[int, str]] = [(configured, "ssl" if configured in SSL_PORTS else "starttls")]
    for cand in SMTP_TRANSPORT_HINTS.get(str(host or "").strip().lower(), [(465, "ssl"), (587, "starttls")]):
        if cand not in out:
            out.append(cand)
    return out


def _open_smtp(host: str, port: int, mode: str, timeout: int = 60) -> smtplib.SMTP:
    if mode == "ssl":
        return smtplib.SMTP_SSL(host, port, timeout=timeout)
    server = smtplib.SMTP(host, port, timeout=timeout)
    server.ehlo()
    if server.has_extn("starttls"):
        server.starttls()
        server.ehlo()
    elif host in ("localhost", "127.0.0.1") or port == 25:
        # Local relay / port 25 hop: no TLS available, but refusing would make it unusable.
        logger.warning("SMTP %s:%s does not advertise STARTTLS; continuing unencrypted.", host, port)
    else:
        server.close()
        raise RuntimeError("服务器不支持 STARTTLS，已拒绝明文发送账号密码")
    return server


def _recipient_list(to_email: str) -> List[str]:
    """Accept `a@b.com`, `a@b.com, c@d.com` and `Name <a@b.com>` forms."""
    out: List[str] = []
    for chunk in str(to_email or "").replace(";", ",").split(","):
        addr = parseaddr(chunk.strip())[1]
        if addr and "@" in addr:
            out.append(addr)
    return out


def diagnose_smtp(timeout: int = 20) -> Dict[str, Any]:
    """Connect + log in without sending, so the UI can explain exactly what is broken."""
    cfg, missing = resolve_smtp_config()
    result: Dict[str, Any] = {
        "ok": False,
        "missing": missing,
        "host": cfg["host"],
        "port": cfg["port"],
        "username": cfg["username"],
        "to_email": cfg["to_email"],
        "steps": [],
        "hint": AUTH_HINT,
    }
    if missing:
        return result

    for port, mode in _transport_candidates(cfg["host"], cfg["port"]):
        step: Dict[str, Any] = {"port": port, "mode": mode}
        try:
            server = _open_smtp(cfg["host"], port, mode, timeout)
        except Exception as err:  # noqa: BLE001 - the reason is the whole point of this call
            step["ok"] = False
            step["error"] = f"连接失败：{err}"
            result["steps"].append(step)
            continue
        try:
            with server:
                try:
                    server.login(cfg["username"], cfg["password"])
                    step["ok"] = True
                    step["detail"] = "连接、加密、登录全部正常"
                except smtplib.SMTPAuthenticationError as err:
                    step["ok"] = False
                    step["error"] = f"登录被拒绝：{err}"
                except Exception as err:  # noqa: BLE001
                    step["ok"] = False
                    step["error"] = f"登录失败：{err}"
        except Exception as err:  # noqa: BLE001
            step["ok"] = False
            step["error"] = f"会话异常：{err}"
        result["steps"].append(step)
        if step.get("ok"):
            result["ok"] = True
            break
    return result


def send_via_smtp(
    subject: str,
    html_body: str,
    pdf_attachments: Optional[List[str]] = None,
    max_attachment_mb: float = 100.0,
    notes_out: Optional[List[str]] = None,
) -> bool:
    cfg, missing = resolve_smtp_config()
    if missing:
        logger.warning("SMTP not configured, missing: %s", ", ".join(missing))
        return False

    host, port = cfg["host"], cfg["port"]
    username, password = cfg["username"], cfg["password"]
    from_email = cfg["from_email"] or username
    recipients = _recipient_list(cfg["to_email"])
    if not recipients:
        raise RuntimeError(f"收件邮箱格式无法解析：{cfg['to_email']!r}")

    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"] = from_email
    msg["To"] = ", ".join(recipients)
    msg["Reply-To"] = from_email
    # Date / Message-ID are required by most spam filters; without them Gmail silently
    # drops the message even though the SMTP server accepted it.
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=host)
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    attached, notes = _prepare_attachments(pdf_attachments, max_attachment_mb)
    if notes_out is not None:
        notes_out.extend(notes)
    for pdf_path in attached:
        with open(pdf_path, "rb") as f:
            part = MIMEApplication(f.read(), _subtype="pdf")
        # Keep the original file name even when the payload came from a shrunken copy.
        fname = os.path.basename(pdf_path)
        part.add_header("Content-Disposition", "attachment", filename=fname)
        msg.attach(part)

    # Some providers (163 / QQ) reject a From address that differs from the login account.
    from_candidates = [from_email] + ([username] if username and username != from_email else [])

    attempts: List[str] = []
    for cand_port, mode in _transport_candidates(host, port):
        try:
            server = _open_smtp(host, cand_port, mode, 60)
        except Exception as err:  # noqa: BLE001
            attempts.append(f"{host}:{cand_port} ({mode}) 连接失败：{err}")
            continue

        try:
            with server:
                try:
                    server.login(username, password)
                except smtplib.SMTPAuthenticationError as err:
                    # Wrong credentials - retrying another port cannot help.
                    raise RuntimeError(f"SMTP 登录被拒绝（账号或授权码错误）。{AUTH_HINT} 原始错误：{err}") from err
                except Exception as err:  # noqa: BLE001
                    attempts.append(f"{host}:{cand_port} ({mode}) 登录失败：{err}")
                    continue

                for sender in from_candidates:
                    msg.replace_header("From", sender)
                    msg.replace_header("Reply-To", sender)
                    try:
                        server.sendmail(sender, recipients, msg.as_string())
                    except (smtplib.SMTPSenderRefused, smtplib.SMTPRecipientsRefused) as err:
                        attempts.append(f"{host}:{cand_port} 发件人 {sender} 被拒绝：{err}")
                        continue
                    except Exception as err:  # noqa: BLE001
                        attempts.append(f"{host}:{cand_port} ({mode}) 发送失败：{err}")
                        break
                    logger.info(
                        "Sent email via SMTP %s:%s (%s) to %s (%d PDF attachments)",
                        host, cand_port, mode, cfg["to_email"], len(attached),
                    )
                    return True
        except RuntimeError:
            raise
        except Exception as err:  # noqa: BLE001
            attempts.append(f"{host}:{cand_port} ({mode}) 会话异常：{err}")

    if not attempts:
        raise RuntimeError("邮件发送失败：没有可用的 SMTP 通道")
    raise RuntimeError("邮件发送失败，已尝试：" + "；".join(attempts))


def send_via_sendgrid(
    subject: str,
    html_body: str,
    pdf_attachments: Optional[List[str]] = None,
    max_attachment_mb: float = 100.0,
    notes_out: Optional[List[str]] = None,
) -> bool:
    api_key = _env("SENDGRID_API_KEY")
    from_email = _env("FROM_EMAIL", "SMTP_USER", "SMTP_USERNAME")
    to_email = _env("EMAIL_TO", "TO_EMAIL")
    if not (api_key and from_email and to_email):
        return False

    from sendgrid import SendGridAPIClient
    from sendgrid.helpers.mail import (
        Attachment,
        Content,
        Disposition,
        Email,
        FileContent,
        FileName,
        FileType,
        Mail,
        To,
    )

    sg = SendGridAPIClient(api_key=api_key)
    mail = Mail(Email(from_email), To(to_email), subject, Content("text/html", html_body))

    attached, notes = _prepare_attachments(pdf_attachments, max_attachment_mb)
    if notes_out is not None:
        notes_out.extend(notes)
    for pdf_path in attached:
        with open(pdf_path, "rb") as f:
            encoded = base64.b64encode(f.read()).decode("ascii")
        mail.add_attachment(
            Attachment(
                FileContent(encoded),
                FileName(os.path.basename(pdf_path)),
                FileType("application/pdf"),
                Disposition("attachment"),
            )
        )

    resp = sg.client.mail.send.post(request_body=mail.get())
    if 200 <= resp.status_code < 300:
        logger.info("Sent email via SendGrid to %s (%d PDF attachments)", to_email, len(attached))
        return True
    raise RuntimeError(f"SendGrid returned {resp.status_code}: {resp.body}")


def send_via_feishu(subject: str, markdown_body: str) -> bool:
    webhook = _env("FEISHU_WEBHOOK_URL")
    if not webhook:
        return False
    payload = {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": subject},
                "template": "blue",
            },
            "elements": [{"tag": "markdown", "content": markdown_body[:28000]}],
        },
    }
    resp = requests.post(webhook, json=payload, timeout=20)
    resp.raise_for_status()
    logger.info("Sent digest to Feishu webhook.")
    return True


def send_via_dingtalk(subject: str, markdown_body: str) -> bool:
    webhook = _env("DINGTALK_WEBHOOK_URL")
    if not webhook:
        return False
    payload = {
        "msgtype": "markdown",
        "markdown": {"title": subject, "text": markdown_body[:18000]},
    }
    resp = requests.post(webhook, json=payload, timeout=20)
    resp.raise_for_status()
    logger.info("Sent digest to DingTalk webhook.")
    return True


def send_via_wecom(markdown_body: str) -> bool:
    webhook = _env("WECOM_WEBHOOK_URL")
    if not webhook:
        return False
    chunks = [markdown_body[i : i + 1200] for i in range(0, len(markdown_body), 1200)]
    for chunk in chunks[:6]:
        payload = {"msgtype": "markdown", "markdown": {"content": chunk}}
        resp = requests.post(webhook, json=payload, timeout=20)
        resp.raise_for_status()
    logger.info("Sent digest to WeCom webhook.")
    return True


def send_via_telegram(markdown_body: str) -> bool:
    token = _env("TELEGRAM_BOT_TOKEN")
    chat_id = _env("TELEGRAM_CHAT_ID")
    if not (token and chat_id):
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks = [markdown_body[i : i + 3800] for i in range(0, len(markdown_body), 3800)]
    for chunk in chunks[:6]:
        resp = requests.post(
            url,
            json={"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True},
            timeout=20,
        )
        resp.raise_for_status()
    logger.info("Sent digest to Telegram chat %s.", chat_id)
    return True


def send_via_local(
    subject: str,
    html_body: str,
    pdf_attachments: Optional[List[str]] = None,
    max_attachment_mb: float = 100.0,
    outbox_dir: str = "./outputs/outbox",
) -> bool:
    """Deliver into an on-disk outbox instead of over the network.

    This is the "no SMTP" mode: it needs no account, no authorisation code and no server,
    so a push can never silently fail. The mail is stored as a real .eml (with attachments)
    plus a ready-to-open .html, and the dashboard lists both so they can be opened directly.
    """
    os.makedirs(outbox_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    mail_id = f"{stamp}-{secrets.token_hex(3)}"

    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"] = "ArxivDigest-Pro <local@localhost>"
    msg["To"] = "本机收件箱"
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    attached, _notes = _prepare_attachments(pdf_attachments, max_attachment_mb)
    files: List[Dict[str, Any]] = []
    for pdf_path in attached:
        with open(pdf_path, "rb") as f:
            part = MIMEApplication(f.read(), _subtype="pdf")
        fname = os.path.basename(pdf_path)
        part.add_header("Content-Disposition", "attachment", filename=fname)
        msg.attach(part)
        files.append({"name": fname, "size": os.path.getsize(pdf_path)})

    eml_path = os.path.join(outbox_dir, f"{mail_id}.eml")
    with open(eml_path, "w", encoding="utf-8") as f:
        f.write(msg.as_string())

    safe_subject = _html.escape(str(subject or ""))
    html_path = os.path.join(outbox_dir, f"{mail_id}.html")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(
            "<!doctype html><meta charset='utf-8'>"
            "<body style='margin:0;background:#0b1220;color:#e5e7eb;font-family:system-ui'>"
            f"<div style='padding:14px 22px;background:#111a2e;border-bottom:1px solid #1f2a44'>"
            f"<b>{safe_subject}</b><div style='opacity:.7;font-size:12px;margin-top:4px'>"
            f"{stamp} · 本机收件箱（免 SMTP）</div></div>"
            f"<div style='padding:22px'>{html_body}</div></body>"
        )

    index_path = os.path.join(outbox_dir, "index.json")
    entries: List[Dict[str, Any]] = []
    if os.path.isfile(index_path):
        try:
            with open(index_path, "r", encoding="utf-8") as f:
                entries = json.load(f) or []
        except Exception:  # noqa: BLE001 - a corrupt index must not block delivery
            entries = []
    entries.insert(
        0,
        {
            "id": mail_id,
            "subject": subject,
            "created_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "eml": os.path.basename(eml_path),
            "html": os.path.basename(html_path),
            "attachments": files,
        },
    )
    tmp_idx = f"{index_path}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    with open(tmp_idx, "w", encoding="utf-8") as f:
        json.dump(entries[:200], f, ensure_ascii=False, indent=1)
    os.replace(tmp_idx, index_path)

    logger.info("Delivered mail %s to local outbox (%d attachments)", mail_id, len(files))
    return True


def dispatch_notifications(
    subject: str,
    html_body: str,
    markdown_body: str,
    pdf_attachments: Optional[List[str]] = None,
    max_attachment_mb: float = 100.0,
    only: Optional[List[str]] = None,
    local_outbox_dir: str = "./outputs/outbox",
) -> Dict[str, Any]:
    """Send the digest to all configured channels.

    Returns ``{"sent": [...], "failed": [{"channel","error"}], "skipped": [...]}`` so the
    dashboard can show *why* an email did not arrive instead of silently swallowing it.
    ``only`` restricts delivery to the named channels (case-insensitive).
    """
    sent: List[str] = []
    failed: List[Dict[str, str]] = []
    skipped: List[str] = []
    notes: List[str] = []

    channels = [
        (
            "SMTP",
            lambda: send_via_smtp(
                subject,
                html_body,
                pdf_attachments=pdf_attachments,
                max_attachment_mb=max_attachment_mb,
                notes_out=notes,
            ),
        ),
        (
            "SendGrid",
            lambda: send_via_sendgrid(
                subject,
                html_body,
                pdf_attachments=pdf_attachments,
                max_attachment_mb=max_attachment_mb,
                notes_out=notes,
            ),
        ),
        ("Feishu", lambda: send_via_feishu(subject, markdown_body)),
        ("DingTalk", lambda: send_via_dingtalk(subject, markdown_body)),
        ("WeCom", lambda: send_via_wecom(markdown_body)),
        ("Telegram", lambda: send_via_telegram(markdown_body)),
        (
            "Local",
            lambda: send_via_local(
                subject,
                html_body,
                pdf_attachments=pdf_attachments,
                max_attachment_mb=max_attachment_mb,
                outbox_dir=local_outbox_dir,
            ),
        ),
    ]

    wanted = {c.lower() for c in only} if only else None
    for name, fn in channels:
        if wanted is not None and name.lower() not in wanted:
            continue
        try:
            if fn():
                sent.append(name)
            else:
                skipped.append(name)
        except Exception as err:  # noqa: BLE001 - surface the reason to the UI
            logger.error("Notification via %s failed: %s", name, err)
            failed.append({"channel": name, "error": str(err)})

    return {"sent": sent, "failed": failed, "skipped": skipped, "notes": notes}
