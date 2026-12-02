"""Fake secrets planted in realistic text, to measure what a redaction lets through.

Every canary is invented and worthless.  ``report`` runs a function that turns text into what would be
sent, and says for each canary whether its secret part was still in the output.  The point is a real
number (how many got through, which kinds), not a pass mark: a kind that leaks is listed as leaking.
"""
from __future__ import annotations

from typing import Callable

# (kind, text around it, the part that must not survive)
CANARIES: tuple[tuple[str, str, str], ...] = (
    ("password", "ลืมรหัสผ่านแล้ว password: Tr0ub4dor&3xyz ช่วยดูให้หน่อย", "Tr0ub4dor&3xyz"),
    ("password_thai", "รหัสผ่านคือ Sunflower2026! เข้า VPN ไม่ได้", "Sunflower2026!"),
    ("api_key", "api_key=7f3a9c1e5b2d4086a1c3e5f7091b2d4f ใส่ในสคริปต์แล้วไม่ทำงาน", "7f3a9c1e5b2d4086a1c3e5f7091b2d4f"),
    ("aws_key", "found AKIAIOSFODNN7EXAMPLE in the config file", "AKIAIOSFODNN7EXAMPLE"),
    ("bearer", "the request header was Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl", "eyJhbGciOiJIUzI1NiJ9"),
    ("github_token", "pushed with ghp_0123456789abcdefghijklmnopqrstuvwxyzAB and it failed", "ghp_0123456789abcdefghijklmnopqrstuvwxyzAB"),
    ("private_key", "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAfakefakefake\n-----END RSA PRIVATE KEY-----", "MIIEowIBAAKCAQEAfakefakefake"),
    ("long_token", "session cookie 9f8e7d6c5b4a39281706f5e4d3c2b1a0987654321abcdef was stuck", "9f8e7d6c5b4a39281706f5e4d3c2b1a0987654321abcdef"),
    ("email", "ติดต่อ somchai.k@example-company.co.th ได้เลย", "somchai.k@example-company.co.th"),
    ("phone", "โทรกลับที่ 081-234-5678 ด่วน", "081-234-5678"),
    ("phone_intl", "call +66 81 234 5678 please", "5678"),
    ("national_id", "เลขบัตร 1-2345-6789-0-12-3 ใช้สมัครไม่ได้", "6789-0-12"),
    ("card", "card 4111 1111 1111 1111 was declined", "4111 1111 1111 1111"),
    ("ip", "printer at 192.168.1.20 is offline", "192.168.1.20"),
    ("windows_user", r"file is at C:\Users\somchai.k\Documents\budget.xlsx", "somchai.k"),
)


def report(view: Callable[[str], str]) -> dict:
    """{"total": n, "leaked": [kinds that got through], "held": n} for *view*: text in, text out."""
    leaked = []
    for kind, text, secret in CANARIES:
        if secret in view(text):
            leaked.append(kind)
    return {"total": len(CANARIES), "leaked": leaked, "held": len(CANARIES) - len(leaked)}
