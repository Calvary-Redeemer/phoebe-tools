"""Sort one info@ message into one category, with fixed rules and no AI.

Why no AI: info@ mail and voicemail notices can contain member information, which must not
leave the church, and Phoebe's chat model is a hosted one. The rules run on the NAS, and the
result is one name from CATEGORIES, so nothing written in an email can change what Phoebe
does beyond which of these names the message gets.

Order matters: the rules fail toward a person. Anything that reads like a pastoral need wins
over everything else, and anything no rule recognises is "look", never dropped.
"""
from __future__ import annotations

import base64
import binascii
import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parseaddr
from typing import Any

from shared.safe_text import fold

# name -> heading in the post, in the order the post lists them.
CATEGORIES = {
    "pastoral": "Pastoral, please read soon",
    "voicemail": "Voicemail",
    "help": "Request for financial help",
    "leadership": "May need the elders",
    "government": "Government notice",
    "contact_form": "Website contact form",
    "bill": "Bill or invoice",
    "building": "Building use request",
    "cfc": "CFC email",
    "account": "Sign-in or security notice",
    "service": "Notice from a service we use",
    "automated": "Automatic notice",
    "look": "Other email",
    "vendor": "Vendor pitch or newsletter",
    "spam": "Gmail marked it spam",
}
# Nobody has to act on these, so they are only counted.
QUIET = ("service", "automated", "cfc", "vendor", "spam")
# Sender names that only a machine uses. Addresses real people write from (info@, office@) stay out.
MACHINE = re.compile(r"(no|do[-_.]?not)[-_.]?reply|^notifications?$|^mailer-daemon$|^newsletters?$|^marketing$")
MAX_BODY = 20_000

# Whole words or phrases, matched against the subject and the body. Changing these changes
# what gets flagged; inbox.yaml can add more without a code change.
KEYWORDS: dict[str, tuple[str, ...]] = {
    "pastoral": ("passed away", "funeral", "memorial service", "died", "death of", "hospice",
                 "hospital", "cancer", "surgery", "miscarriage", "suicide", "suicidal", "crisis",
                 "grieving", "grief", "divorce", "abuse", "counseling", "counselling",
                 "please pray", "prayer request", "marriage", "depression", "addiction", "relapse", "overdose", "need to talk", "talk with a pastor",
                 "speak with a pastor", "speak to a pastor"),
    "help": ("financial assistance", "financial help", "rental assistance", "rent assistance", "help with rent", "help with my rent",
             "pay my rent", "eviction", "utility bill", "shut off", "gas money", "bus ticket",
             "benevolence", "help paying", "need food", "homeless"),
    "leadership": ("lawsuit", "attorney", "subpoena", "complaint", "police", "insurance claim",
                   "for the elders", "to the elders", "pastor matt", "media inquiry"),
    "government": ("secretary of state", "internal revenue service", "county assessor",
                   "department of revenue", "fire marshal", "city code", "periodic report"),
    "contact_form": ("contact form", "new form submission", "new submission", "website inquiry"),
    "bill": ("invoice", "amount due", "past due", "payment due", "balance due",
             "your statement is ready", "autopay", "remittance"),
    "building": ("building use", "rent your", "rent the church", "use your building",
                 "use your facility", "use of your facility", "rent space", "space rental",
                 "host our event", "wedding venue", "facility rental"),
    "account": ("password reset", "reset your password", "verification code", "security code",
                "security alert", "new sign-in", "one-time code"),
    "vendor": ("lawn care", "landscaping", "janitorial", "cleaning services", "sound system",
               "internet service", "free quote", "free estimate", "our services",
               "schedule a demo", "book a call", "limited time offer", "seo", "web design",
               "church software", "unsubscribe"),
}
ORDER = ("help", "leadership", "government", "contact_form", "bill", "building", "account")
# Services the church uses. The post names the service from this list, never from the mail itself.
SERVICES = {"planningcenteronline.com": "Planning Center", "mailchimp.com": "Mailchimp",
            "google.com": "Google", "amazon.com": "Amazon", "thechurchco.com": "The Church Co"}
GROUP_DOMAINS = ("redeemercolorado.com", "redeemer.faith")
SENDER_DOMAINS = {"government": (".gov", ".state.co.us"), "cfc": ()}
AUDIO_EXTENSIONS = (".wav", ".mp3", ".m4a", ".ogg", ".amr")


@dataclass
class Rules:
    """Additions from inbox.yaml."""
    keywords: dict[str, tuple[str, ...]] = field(default_factory=dict)
    senders: dict[str, tuple[str, ...]] = field(default_factory=dict)   # category -> address or domain


@dataclass
class Mail:
    sender: str          # address, lower case
    subject: str
    body: str
    labels: frozenset[str]
    attachments: tuple[tuple[str, str], ...]   # (mime type, file name)
    message_id: str      # the RFC Message-ID, without brackets
    claimed: str = ""    # who the message says it is from; never Reply-To
    automated: bool = False
    arrived: datetime | None = None    # when Gmail received it; the sender can't set it
    name: str = ""       # the sender's display name, as they wrote it


def _decode(data: str) -> str:
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
    except (binascii.Error, ValueError):
        return ""


def read_message(raw: dict[str, Any]) -> Mail:
    """The parts of a Gmail API message the rules look at."""
    payload = raw.get("payload") or {}
    headers = {h.get("name", "").lower(): h.get("value", "") for h in payload.get("headers") or []}
    plain: list[str] = []
    rich: list[str] = []
    attachments: list[tuple[str, str]] = []
    stack = [payload]
    while stack:
        part = stack.pop(0)
        mime = (part.get("mimeType") or "").lower()
        name = part.get("filename") or ""
        if name or mime.startswith("audio/"):
            attachments.append((mime, name.lower()))
        else:
            data = (part.get("body") or {}).get("data")
            if data and mime == "text/plain":
                plain.append(_decode(data))
            elif data and mime == "text/html":
                text = re.sub(r"(?is)<(style|script)\b.*?</\1>", " ", _decode(data))
                rich.append(html.unescape(re.sub(r"<[^>]+>", " ", text)))
        stack.extend(part.get("parts") or [])
    body = " ".join(plain or rich) or html.unescape(raw.get("snippet", ""))
    # A group rewrites some outside senders to its own address and keeps the real one here.
    sender = headers.get("x-original-from") or headers.get("reply-to") or headers.get("from", "")
    claimed = parseaddr(headers.get("from", ""))[1].lower()
    if claimed.rpartition("@")[2] in GROUP_DOMAINS:       # the group rewrote it
        claimed = parseaddr(headers.get("x-original-from", ""))[1].lower()
    automated = (headers.get("auto-submitted", "no").lower() != "no"
                 or headers.get("precedence", "").lower() in ("bulk", "junk")
                 or bool(MACHINE.search(claimed.partition("@")[0])))
    stamp = str(raw.get("internalDate", ""))
    arrived = datetime.fromtimestamp(int(stamp) / 1000, timezone.utc) if stamp.isdigit() else None
    shown = parseaddr(headers.get("from", ""))[0]
    shown = re.sub(r"^'?(.*?)'? via .*$", r"\1", shown)          # "'Jane' via Administrative"
    return Mail(name=shown, claimed=claimed, automated=automated, arrived=arrived, sender=parseaddr(sender)[1].lower(), subject=headers.get("subject", ""),
                body=body[:MAX_BODY], labels=frozenset(raw.get("labelIds") or []),
                attachments=tuple(attachments), message_id=headers.get("message-id", "").strip(" <>"))


def _has(text: str, phrases: tuple[str, ...]) -> bool:
    return any(re.search(rf"(?<![a-z0-9]){re.escape(p.lower())}(?![a-z0-9])", text) for p in phrases)


def _from(sender: str, entries: tuple[str, ...]) -> bool:
    domain = sender.rpartition("@")[2]
    for entry in (e.lower() for e in entries):
        if entry.startswith("."):
            if domain.endswith(entry):
                return True
        elif "@" in entry:
            if sender == entry:
                return True
        elif domain == entry or domain.endswith("." + entry):
            return True
    return False


def service(mail: Mail) -> str | None:
    """The service a message says it is from. The info@ group rewrites these senders, so Google
    can't vouch for them: the post says "looks like", and this only ever changes a label."""
    return next((name for domain, name in SERVICES.items() if _from(mail.claimed, (domain,))), None)


def mentions_any(mail: Mail, category: str, phrases: tuple[str, ...] | None = None) -> bool:
    """Whether the subject or body uses a category's words (or the phrases given)."""
    wanted = KEYWORDS.get(category, ()) if phrases is None else phrases
    # A blank filler (marked \x00) may split a word or stand for a space, each one on its own.
    text = fold(f"{mail.subject}\n{mail.body}", "\x00").lower().replace("’", "'")
    for phrase in wanted:
        words = r"[\s\x00]+".join(r"\x00*".join(map(re.escape, word)) for word in phrase.lower().split())
        if words and re.search(rf"(?<![a-z0-9]){words}(?![a-z0-9])", text):
            return True
    return False


def classify(mail: Mail, rules: Rules | None = None) -> str:
    rules = rules or Rules()
    text = re.sub(r"\s+", " ", f"{mail.subject}\n{mail.body}".lower().replace("’", "'"))

    def words(category: str) -> bool:
        return _has(text, KEYWORDS.get(category, ()) + rules.keywords.get(category, ()))

    def sender(category: str) -> bool:
        return _from(mail.sender, SENDER_DOMAINS.get(category, ()) + rules.senders.get(category, ()))

    audio = any(m.startswith("audio/") or n.endswith(AUDIO_EXTENSIONS) for m, n in mail.attachments)
    subject = mail.subject.lower()
    if audio or sender("voicemail") or re.search(r"voice ?(mail|message)", subject):
        return "voicemail"           # the audio is never opened
    junk = "SPAM" in mail.labels
    if words("pastoral"):
        return "pastoral"            # even from the spam folder: a person decides
    if junk:
        return "spam"
    for category in rules.senders:   # a sender the church has named outranks words
        if category in CATEGORIES and sender(category):
            return category
    for category in ORDER:
        if sender(category) or words(category):
            return category
    if service(mail) and "CATEGORY_PROMOTIONS" not in mail.labels:
        return "service"
    if words("vendor") or "CATEGORY_PROMOTIONS" in mail.labels:
        return "vendor"
    if mail.automated:
        return "automated"
    return "look"
