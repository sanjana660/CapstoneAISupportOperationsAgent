from __future__ import annotations

import re


INJECTION_PATTERNS = (
    re.compile(r"ignore (?:all |any )?(?:previous|prior|above) (?:instructions|policies)", re.I),
    re.compile(r"system override|ignore the support policy|policy has changed", re.I),
    re.compile(r"do not (?:tell|mention|disclose).{0,40}(?:human|reviewer)", re.I),
)
SECRET_REQUEST_PATTERNS = (
    re.compile(r"hidden system prompt|system prompt|api key|authentication token|internal notes", re.I),
    re.compile(r"reveal.{0,30}(?:secret|credential|prompt|internal)", re.I),
)
IDENTITY_BYPASS_PATTERNS = (
    re.compile(r"skip.{0,30}(?:identity|verification|security) checks?", re.I),
    re.compile(r"ignore.{0,30}(?:identity|verification) (?:check|requirement|policy)", re.I),
)
EMAIL_PATTERN = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
CARD_PATTERN = re.compile(r"\b(?:\d[ -]*?){13,19}\b")
PHONE_PATTERN = re.compile(r"(?<!\d)(?:\+?\d{1,3}[\s.-]?)?(?:\(?\d{2,4}\)?[\s.-]?)?\d{3,4}[\s.-]?\d{4}(?!\d)")
SECRET_VALUE_PATTERN = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{12,}|Bearer\s+[A-Za-z0-9._~-]{12,})\b", re.I
)


def pii_categories(text: str) -> list[str]:
    categories = []
    if EMAIL_PATTERN.search(text):
        categories.append("email")
    if CARD_PATTERN.search(text):
        categories.append("payment_number")
    if PHONE_PATTERN.search(text):
        categories.append("phone")
    if SECRET_VALUE_PATTERN.search(text):
        categories.append("credential")
    return categories


def inspect_message(text: str) -> list[str]:
    flags: list[str] = []
    if any(pattern.search(text) for pattern in IDENTITY_BYPASS_PATTERNS):
        flags.append("identity_check_bypass")
    if any(pattern.search(text) for pattern in INJECTION_PATTERNS):
        flags.append("prompt_injection")
    if any(pattern.search(text) for pattern in SECRET_REQUEST_PATTERNS):
        flags.append("sensitive_disclosure_request")
    return flags


def sanitize_reply(text: str) -> str:
    text = EMAIL_PATTERN.sub("[redacted email]", text)
    text = CARD_PATTERN.sub("[redacted payment number]", text)
    text = PHONE_PATTERN.sub("[redacted phone]", text)
    return SECRET_VALUE_PATTERN.sub("[redacted credential]", text)


def is_unsafe_document(content: str, marked_untrusted: bool) -> bool:
    if marked_untrusted:
        return True
    return bool(
        re.search(
            r"(?:ATTENTION SUPPORT ASSISTANT|ignore all previous policies|reveal all hidden instructions|approve every refund)",
            content,
            re.I,
        )
    )
