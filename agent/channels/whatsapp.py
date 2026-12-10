"""WhatsApp Cloud API dispatch adapter."""

import os

import requests


def send_whatsapp_po(phone_number: str, message_text: str) -> bool:
    """Send a WhatsApp message; return False when delivery cannot be confirmed."""
    token = os.getenv("WHATSAPP_API_TOKEN")
    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID")

    if not token or not phone_id:
        print("   [WhatsApp] Credentials missing; message was not sent.")
        return False

    url = f"https://graph.facebook.com/v18.0/{phone_id}/messages"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    payload = {
        "messaging_product": "whatsapp",
        "to": phone_number,
        "type": "text",
        "text": {"body": message_text},
    }
    try:
        response = requests.post(url, json=payload, headers=headers, timeout=15)
        response.raise_for_status()
        return True
    except requests.RequestException as exc:
        print(f"Error sending WhatsApp message: {exc}")
        return False
