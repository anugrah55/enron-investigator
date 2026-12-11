"""Turn one raw Enron email into a structured record.

Two jobs matter for this benchmark:
  * dates kept as written (local Pacific time) plus a UTC sort key, so "morning
    notice" and "first email to say X" questions read the clock the sender saw;
  * the body split into segments: the part the envelope sender wrote, then each
    forwarded / "Original Message" / Lotus Notes block with its own author and
    date. Many questions hinge on who actually wrote a passage.
"""
from __future__ import annotations

import email
import email.policy
import email.utils
import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

# --------------------------------------------------------------------------- headers

_X_ADDR = re.compile(r"\s*</?O=[^>]*>", re.I)  # "Geaccone, Tracy </O=ENRON/OU=NA/...>"


def clean_display_name(value: str) -> str:
    """'Geaccone, Tracy </O=ENRON/...>' -> 'Geaccone, Tracy'."""
    value = _X_ADDR.sub("", value or "")
    addr = re.search(r"<([^>@\s]+@[^>\s]+)>", value)
    name = re.sub(r"\s+", " ", re.sub(r"<[^>]*>", "", value)).strip().strip('"').strip()
    return name or (addr.group(1) if addr else "")


def split_addresses(value: str) -> list[str]:
    out = []
    for _, addr in email.utils.getaddresses([value or ""]):
        addr = addr.strip().lower()
        if addr:
            out.append(addr)
    return out


def parse_date(value: str) -> tuple[str, str]:
    """Return (local_text, utc_iso). local_text keeps the sender's clock and zone."""
    if not value:
        return "", ""
    try:
        dt = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return value.strip(), ""
    if dt is None:
        return value.strip(), ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    zone = ""
    m = re.search(r"\(([A-Z]{2,5})\)", value)
    if m:
        zone = m.group(1)
    offset = dt.strftime("%z")
    local = dt.strftime("%a %Y-%m-%d %H:%M") + f" {zone or offset}".rstrip()
    return local, dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_subject(subject: str) -> str:
    s = (subject or "").strip()
    while True:
        new = re.sub(r"^\s*(re|fw|fwd|r|aw)\s*(\[\d+\])?\s*:\s*", "", s, flags=re.I)
        if new == s:
            break
        s = new
    return re.sub(r"\s+", " ", s).strip().lower()


# --------------------------------------------------------------------------- segments

_DATE_US = r"\d{1,2}/\d{1,2}/\d{2,4}\s+\d{1,2}:\d{2}(?::\d{2})?\s*[AP]M"

# A line that starts a new embedded message.
_RE_ORIGINAL = re.compile(r"^\s*-{2,}\s*Original Message\s*-{2,}\s*$", re.I)
_RE_FORWARDED_BY = re.compile(
    r"^\s*-{2,}\s*Forwarded by\s+(?P<who>.+?)\s+on\s+(?P<date>" + _DATE_US + r")\s*-{2,}\s*$", re.I)
_RE_NAME_ON_DATE = re.compile(  # 'From: Jeff Dasovich on 12/11/2000 05:31 PM' / '"Maher, David" <x@y> on ...'
    r"^\s*(?:From:\s*)?(?P<who>(?:\"[^\"]{2,80}\"\s*<[^>]+>)|(?:[^\s:].{1,80}?))\s+on\s+(?P<date>" + _DATE_US + r")\s*$")
_RE_DATE_LINE = re.compile(r"^\s*(?P<date>" + _DATE_US + r")\s*$")
_RE_ONE_LINE_NOTES = re.compile(  # 'Molly Sample 10/23/2001 04:33 PM   To: Jon ...  Subject: ...'
    r"^\s*(?P<who>[^\t\n]{2,60}?)\s+(?P<date>" + _DATE_US + r")\s+To:\s*(?P<to>.*?)\s+cc:.*?Subject:\s*(?P<subject>.*?)\s*$",
    re.I)
MAX_HEADER_LINE = 400
_RE_HEADER_FIELD = re.compile(r"^\s*>?\s*(From|Sent|Date|To|Cc|Subject)\s*:\s*(.*)$", re.I)


@dataclass
class Segment:
    index: int
    kind: str            # "authored" | "original_message" | "forwarded" | "notes_reply"
    author: str          # who wrote this block (as shown in its header)
    date: str            # the block's own date, as written
    subject: str
    forwarded_by: str    # set when a "Forwarded by X on D" line introduced the block
    text: str
    start: int = 0       # character offset of the block in the body
    end: int = 0


def _scan_header(lines: list[str], i: int, limit: int = 30) -> tuple[dict, int]:
    """Read 'From:/Sent:/To:/Cc:/Subject:' style lines starting at i.

    Handles wrapped To/Cc lists (continuation lines with or without indentation)
    and blank lines between header fields, as Lotus Notes exports have them.
    """
    fields: dict[str, str] = {}
    j = i
    last_key = ""
    stop = min(len(lines), i + limit)
    while j < stop:
        line = lines[j]
        if len(line) > MAX_HEADER_LINE:
            break
        m = _RE_HEADER_FIELD.match(line)
        if m:
            key = m.group(1).lower()
            key = "sent" if key == "date" else key
            if key in fields and key != "cc":
                break  # a second header block starts
            fields.setdefault(key, m.group(2).strip())
            last_key = key
            j += 1
            if key == "subject":
                break
            continue
        if not line.strip():
            # skip blank lines only if another header field follows soon
            k = j
            while k < stop and not lines[k].strip():
                k += 1
            if k < stop and _RE_HEADER_FIELD.match(lines[k]) and (fields or k - i <= 3):
                j = k
                continue
            break
        if last_key in ("to", "cc"):  # wrapped address list
            j += 1
            continue
        break
    return fields, j


def segment_body(body: str, envelope_from: str, envelope_date: str, subject: str) -> list[Segment]:
    lines = body.split("\n")
    offsets = []
    pos = 0
    for line in lines:
        offsets.append(pos)
        pos += len(line) + 1

    # Find boundaries: (line_index, kind, author, date, subject, forwarded_by, header_end_line)
    bounds: list[tuple[int, str, str, str, str, str, int]] = []
    i = 0
    pending_forwarder = ""
    while i < len(lines):
        line = lines[i]
        if len(line) > MAX_HEADER_LINE:  # header lines are short; long lines are prose (and slow to regex)
            i += 1
            continue
        m = _RE_FORWARDED_BY.match(line)
        if not m and "forwarded by" in line.lower() and i + 1 < len(lines):
            m = _RE_FORWARDED_BY.match(line.rstrip() + " " + lines[i + 1].strip())  # rule wrapped onto 2 lines
            if m:
                i += 1
        if m:
            # The embedded header normally follows within a few lines.
            who, date = m.group("who").strip(), m.group("date")
            k = i + 1
            while k < len(lines) and not lines[k].strip():
                k += 1
            author, adate, asubj, end = "", "", "", k
            if k < len(lines) and len(lines[k]) <= MAX_HEADER_LINE:
                m1 = _RE_ONE_LINE_NOTES.match(lines[k])
                m2 = _RE_NAME_ON_DATE.match(lines[k])
                if m1:
                    author, adate, asubj, end = m1.group("who"), m1.group("date"), m1.group("subject"), k + 1
                elif m2:
                    author, adate = m2.group("who"), m2.group("date")
                    f, end = _scan_header(lines, k + 1)
                    asubj = f.get("subject", "")
                elif k + 1 < len(lines) and _RE_DATE_LINE.match(lines[k + 1]):
                    author, adate = lines[k].strip(), _RE_DATE_LINE.match(lines[k + 1]).group("date")
                    f, end = _scan_header(lines, k + 2)
                    asubj = f.get("subject", "")
                else:
                    f, end2 = _scan_header(lines, k)
                    if f.get("from"):
                        author, adate, asubj, end = f.get("from", ""), f.get("sent", ""), f.get("subject", ""), end2
            bounds.append((i, "forwarded", clean_display_name(author), adate, asubj, who, max(end, i + 1)))
            i = max(end, i + 1)
            continue
        if _RE_ORIGINAL.match(line):
            f, end = _scan_header(lines, i + 1)
            bounds.append((i, "original_message", clean_display_name(re.sub(r"\[mailto:[^\]]*\]", "", f.get("from", ""))),
                           f.get("sent", ""), f.get("subject", ""), "", max(end, i + 1)))
            i = max(end, i + 1)
            continue
        m1 = _RE_ONE_LINE_NOTES.match(line)
        if m1 and i > 0:
            bounds.append((i, "notes_reply", clean_display_name(m1.group("who")), m1.group("date"),
                           m1.group("subject"), "", i + 1))
            i += 1
            continue
        m2 = _RE_NAME_ON_DATE.match(line)
        if m2 and i > 0:
            f, end = _scan_header(lines, i + 1)
            if f.get("to") or f.get("subject") or f.get("cc"):
                bounds.append((i, "notes_reply", clean_display_name(m2.group("who")), m2.group("date"),
                               f.get("subject", ""), "", end))
                i = end
                continue
        if i > 0 and i + 1 < len(lines) and line.strip() and len(line.strip()) < 70 \
                and len(lines[i + 1]) < 80 and _RE_DATE_LINE.match(lines[i + 1]):
            f, end = _scan_header(lines, i + 2)
            if f.get("to") or f.get("subject"):
                bounds.append((i, "notes_reply", clean_display_name(line.strip()),
                               _RE_DATE_LINE.match(lines[i + 1]).group("date"), f.get("subject", ""), "", end))
                i = end
                continue
        # Outlook-style quoted header without the "Original Message" rule, e.g. 'From: X [mailto:..]'
        if i > 0 and re.match(r"^\s*>?\s*From:\s*\S", line):
            f, end = _scan_header(lines, i)
            if f.get("sent") and (f.get("subject") or f.get("to")):
                bounds.append((i, "original_message",
                               clean_display_name(re.sub(r"\[mailto:[^\]]*\]", "", f.get("from", ""))),
                               f.get("sent", ""), f.get("subject", ""), "", end))
                i = end
                continue
        i += 1

    segments: list[Segment] = []
    first_end = bounds[0][0] if bounds else len(lines)
    segments.append(Segment(0, "authored", envelope_from, envelope_date, subject, "",
                            "\n".join(lines[:first_end]).strip("\n"), 0, offsets[first_end] if first_end < len(lines) else len(body)))
    for n, (li, kind, author, date, subj, fwd_by, hdr_end) in enumerate(bounds):
        next_li = bounds[n + 1][0] if n + 1 < len(bounds) else len(lines)
        start = offsets[li]
        end = offsets[next_li] if next_li < len(lines) else len(body)
        segments.append(Segment(n + 1, kind, author, date.strip(), subj.strip(), fwd_by,
                                "\n".join(lines[li:next_li]).strip("\n"), start, end))
    return segments


# --------------------------------------------------------------------------- record


@dataclass
class EmailRecord:
    doc_id: str
    message_id: str
    from_addr: str
    from_name: str
    to: list[str]
    cc: list[str]
    to_names: str
    date_local: str
    date_utc: str
    subject: str
    body: str
    in_reply_to: str
    folder: str
    origin: str
    raw: str
    dedup_key: str = ""
    extra: dict = field(default_factory=dict)


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


def parse_email(item: dict) -> EmailRecord:
    """Build a record from an /ingest item. Prefers our own parse of `raw`."""
    raw = item.get("raw") or ""
    msg = None
    if raw:
        try:
            msg = email.message_from_string(raw, policy=email.policy.compat32)
        except Exception:  # noqa: BLE001 - malformed input must not break ingest
            msg = None

    def h(name: str, fallback: str = "") -> str:
        if msg is not None and msg.get(name) is not None:
            return str(msg.get(name))
        return fallback

    body = item.get("body") or ""
    if msg is not None and not body:
        payload = msg.get_payload(decode=True)
        if isinstance(payload, bytes):
            body = payload.decode(msg.get_content_charset() or "latin-1", "replace")
        elif isinstance(msg.get_payload(), str):
            body = msg.get_payload()
    body = body.replace("\r\n", "\n")

    from_field = item.get("from") or h("From")
    from_addrs = split_addresses(from_field)
    from_addr = from_addrs[0] if from_addrs else (from_field or "").strip().lower()
    from_name = clean_display_name(h("X-From")) or clean_display_name(from_field)
    to = split_addresses(item.get("to") or h("To"))
    cc = split_addresses(item.get("cc") or h("Cc"))
    date_raw = item.get("date") or h("Date")
    date_local, date_utc = parse_date(date_raw)
    subject = item.get("subject") if item.get("subject") is not None else h("Subject")
    subject = re.sub(r"\s+", " ", subject or "").strip()

    rec = EmailRecord(
        doc_id=item["doc_id"],
        message_id=item.get("message_id") or h("Message-ID"),
        from_addr=from_addr,
        from_name=from_name,
        to=to,
        cc=cc,
        to_names=clean_display_name(h("X-To"))[:300],
        date_local=date_local,
        date_utc=date_utc,
        subject=subject,
        body=body,
        in_reply_to=item.get("in_reply_to") or h("In-Reply-To"),
        folder=h("X-Folder"),
        origin=h("X-Origin"),
        raw=raw,
    )
    digest = hashlib.sha1(_norm_ws(body)[:3000].encode("utf-8", "replace")).hexdigest()[:16]
    rec.dedup_key = "|".join([rec.from_addr, rec.date_utc or date_raw, normalize_subject(subject), digest])
    return rec
