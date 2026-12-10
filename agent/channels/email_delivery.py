"""Email dispatch adapter using SMTP / Gmail."""

import os
import smtplib
from email.mime.text import MIMEText


def send_email_po(recipient_email: str, subject: str, body: str) -> bool:
    """Send an email; return False when SMTP delivery cannot be confirmed."""
    smtp_host = os.getenv("SMTP_HOST")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER")
    smtp_pass = os.getenv("SMTP_PASSWORD")

    if not smtp_host or not smtp_user or not smtp_pass:
        print("   [Email] SMTP credentials incomplete; message was not sent.")
        return False

    message = MIMEText(body, "plain", "utf-8")
    message["Subject"] = subject
    message["From"] = smtp_user
    message["To"] = recipient_email

    try:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            refused = server.sendmail(smtp_user, [recipient_email], message.as_string())
        return not refused
    except (OSError, smtplib.SMTPException) as exc:
        print(f"Error sending email: {exc}")
        return False
