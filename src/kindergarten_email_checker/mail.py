"""IMAP access to the dedicated mailbox.

The mailbox is the only state: unseen mail in the inbox label is the queue, and moving a
message to Processed, Ignored or Failed is the commit. Fetching does not set the Seen flag.
"""

from __future__ import annotations

import email
import logging
import re
from collections.abc import Iterable, Iterator
from contextlib import suppress
from email.message import Message
from itertools import takewhile

from imap_tools import AND, MailBox, MailMessage

from kindergarten_email_checker.config import Settings

log = logging.getLogger(__name__)

TOKEN = re.compile(rb'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+')  # IMAP: parenthesis, string, atom


def connect(settings: Settings) -> MailBox:
    """Log in, open the inbox label and create the state labels if missing."""
    mailbox = MailBox(settings.imap_host, timeout=settings.imap_timeout_seconds)
    mailbox.login(
        settings.imap_user, settings.imap_password, initial_folder=settings.imap_folder_inbox
    )
    refresh_capabilities(mailbox)
    ensure_labels(
        mailbox,
        [settings.imap_folder_processed, settings.imap_folder_ignored, settings.imap_folder_failed],
    )
    return mailbox


def refresh_capabilities(mailbox: MailBox) -> None:
    """Read the capability list again after login.

    Gmail lists MOVE only after login. imap-tools keeps the list from before login, so without
    this it moves mail by copy and delete, which can send the email to Trash.
    """
    _, data = mailbox.client.capability()
    mailbox.client.capabilities = tuple(data[-1].decode().upper().split())


def ensure_labels(mailbox: MailBox, labels: list[str]) -> None:
    """Create each label that does not exist yet."""
    for label in labels:
        if not mailbox.folder.exists(label):
            mailbox.folder.create(label)


def close(mailbox: MailBox) -> None:
    """Log out. Errors are ignored: after a dropped connection, the logout fails too."""
    with suppress(Exception):
        mailbox.logout()


def fetch_unseen(mailbox: MailBox) -> Iterator[MailMessage]:
    """Fetch the unseen messages in the current folder without setting the Seen flag.

    One message at a time, so one email with its attachments is in memory at a time.
    Video parts are never downloaded: a video of a few MB takes more than 100 MB to parse.
    """
    for uid in mailbox.uids(AND(seen=False)):
        parts = leaf_parts(fetch_structure(mailbox, uid))
        videos = [name for _, content_type, name in parts if content_type.startswith("video/")]
        if videos:
            log.info("uid=%s: video not downloaded: %s", uid, ", ".join(videos))
            yield fetch_without_video(mailbox, uid, parts)
        else:
            yield from mailbox.fetch(mark_seen=False, uid_list=[uid])


def fetch_structure(mailbox: MailBox, uid: str) -> list:
    """The BODYSTRUCTURE of one message: the MIME tree without the content."""
    _, data = mailbox.client.uid("fetch", uid, "(BODYSTRUCTURE)")
    raw = b""
    for item in data:
        if isinstance(item, tuple):  # a literal, for example a long file name: make it a string
            value = item[1].replace(b"\\", b"\\\\").replace(b'"', b'\\"')
            raw += re.sub(rb"\{\d+\}$", b"", item[0]) + b'"' + value + b'"'
        else:
            raw += item
    fields = parse(raw)[1]  # 1 (UID 48 BODYSTRUCTURE (...))
    return fields[fields.index("BODYSTRUCTURE") + 1]


def parse(raw: bytes) -> list:
    """Parse an IMAP response into nested lists of strings. NIL becomes None."""
    stack: list[list] = [[]]
    for token in TOKEN.findall(raw):
        if token == b"(":
            stack.append([])
        elif token == b")":
            done = stack.pop()
            stack[-1].append(done)
        elif token.startswith(b'"'):
            stack[-1].append(re.sub(rb"\\(.)", rb"\1", token[1:-1]).decode(errors="replace"))
        else:
            stack[-1].append(None if token == b"NIL" else token.decode())
    return stack[0]


def leaf_parts(structure: list, section: str = "") -> list[tuple[str, str, str]]:
    """(section, content type, file name) of each single part, in order."""
    if isinstance(structure[0], list):  # multipart: the child parts come first, then the subtype
        children = takewhile(lambda item: isinstance(item, list), structure)
        return [
            leaf
            for number, child in enumerate(children, 1)
            for leaf in leaf_parts(child, f"{section}.{number}" if section else str(number))
        ]
    content_type = f"{structure[0]}/{structure[1]}".lower()
    return [(section or "1", content_type, file_name(structure) or "")]


def file_name(node: object) -> str | None:
    """The NAME or FILENAME parameter anywhere in a part's parameter lists."""
    if not isinstance(node, list):
        return None
    for key, value in zip(node[::2], node[1::2], strict=False):
        if isinstance(key, str) and key.upper() in ("FILENAME", "NAME") and isinstance(value, str):
            return value
    return next((name for item in node if (name := file_name(item))), None)


def fetch_without_video(
    mailbox: MailBox, uid: str, parts: list[tuple[str, str, str]]
) -> MailMessage:
    """Download the header and every part that is not a video, and join them into one email.

    Each video becomes an empty part with the file name, so the post still names it.
    """
    kept = [section for section, content_type, _ in parts if not content_type.startswith("video/")]
    items = ["BODY.PEEK[HEADER]"] + [f"BODY.PEEK[{s}.MIME] BODY.PEEK[{s}]" for s in kept]
    _, data = mailbox.client.uid("fetch", uid, f"({' '.join(items)})")
    pieces = {
        re.findall(rb"BODY\[([^\]]+)\]", item[0])[-1].decode(): item[1]
        for item in data
        if isinstance(item, tuple)
    }
    raw = pieces["HEADER"]
    boundary = email.message_from_bytes(raw).get_boundary()
    if boundary:  # the parts go flat under the top-level boundary
        for section, content_type, name in parts:
            if content_type.startswith("video/"):
                placeholder = Message()
                placeholder["Content-Type"] = content_type
                placeholder.add_header("Content-Disposition", "attachment", filename=name)
                part = placeholder.as_bytes()
            else:
                part = pieces.get(f"{section}.MIME", b"") + pieces.get(section, b"")
            raw += b"--" + boundary.encode() + b"\r\n" + part + b"\r\n"
        raw += b"--" + boundary.encode() + b"--\r\n"
    return MailMessage([(f"UID {uid}".encode(), raw)])


def move(mailbox: MailBox, uids: Iterable[str], folder: str) -> None:
    """Move messages to a label. This is the commit step for every outcome."""
    mailbox.move(list(uids), folder)
