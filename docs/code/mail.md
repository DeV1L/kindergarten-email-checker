# mail.py

Source: [src/kindergarten_email_checker/mail.py](../../src/kindergarten_email_checker/mail.py)

## Purpose

`mail.py` is the IMAP access to the dedicated mailbox. It connects, fetches the unseen emails, moves emails between labels and logs out. It uses the library `imap-tools`. The module holds no state. The mailbox is the state:

- unseen email with the inbox label is the queue;
- a move to `Processed`, `Ignored` or `Failed` is the commit;
- the fetch does not set the Seen flag.

The module never downloads a video attachment. It reads the structure of each email first and skips the video parts.

## Who runs it

| Caller | Functions |
|--------|-----------|
| `main.check_services()` | `connect()`, `close()`, once at start |
| `main.poll()` | `connect()`, `fetch_unseen()`, `close()`, once in each poll |
| `main.process()` | `move()`, once for each email |

Each poll opens a new connection and closes it at the end. The app does not keep a connection open between polls and does not use IMAP IDLE. [ARCHITECTURE.md](../ARCHITECTURE.md#runtime-loop) explains why.

## Layout

| Item | Kind |
|------|------|
| Module docstring | The state model in short |
| `connect()` | Function |
| `refresh_capabilities()` | Function |
| `ensure_labels()` | Function |
| `close()` | Function |
| `fetch_unseen()` | Function |
| `fetch_structure()` | Function |
| `parse()` | Function |
| `leaf_parts()` | Function |
| `file_name()` | Function |
| `fetch_without_video()` | Function |
| `move()` | Function |

The module has no class. `imap_tools.MailBox` is the connection object. Each function takes it as the first argument.

### `connect(settings) -> MailBox`

1. Opens an SSL connection to `IMAP_HOST`, port 993, with the socket timeout `IMAP_TIMEOUT_SECONDS`.
2. Logs in with `IMAP_USER` and `IMAP_PASSWORD` and selects the inbox label (`IMAP_FOLDER_INBOX`).
3. Calls `refresh_capabilities()`.
4. Calls `ensure_labels()` for `Processed`, `Ignored` and `Failed`.
5. Returns the `MailBox`.

### `refresh_capabilities(mailbox)`

Sends the IMAP command `CAPABILITY` again after login and stores the answer in `mailbox.client.capabilities`. Gmail lists the `MOVE` capability only after login. `imap-tools` keeps the list from before login. Without the new list, `imap-tools` moves an email by copy and delete. With some Gmail settings, the delete sends the email to Trash.

### `ensure_labels(mailbox, labels)`

Creates each label that does not exist. In Gmail, an IMAP folder is a label. The function runs in each poll, so a label that the owner deletes comes back.

### `close(mailbox)`

Logs out. It ignores every error, because after a dropped connection the logout fails too. `main.poll()` calls it in `finally`.

### `fetch_unseen(mailbox) -> Iterator[MailMessage]`

Fetches every email without the Seen flag in the selected label.

1. Gets the UIDs of the unseen emails with one `SEARCH` command.
2. For each UID, calls `fetch_structure()` and `leaf_parts()`.
3. When no part is a video, fetches the full email with `BODY.PEEK[]`. `mark_seen=False` keeps the Seen flag unchanged.
4. When a part is a video, writes one log line with the video file names. Then it calls `fetch_without_video()`.

The function is a generator. It fetches one email when `main.poll()` asks for the next one. So one email, with its attachments, is in memory at a time. The previous email is freed when `process()` returns.

The app does not download a video, because the memory cost is too high. To parse an email of 17 MB, `imap-tools` and the Python `email` package need about 140 MB. The Kubernetes memory limit is 128 MiB.

### `fetch_structure(mailbox, uid) -> list`

Sends `UID FETCH <uid> (BODYSTRUCTURE)`. The answer is the MIME (Multipurpose Internet Mail Extensions) tree of the email without the content: a few hundred bytes. Gmail can send a long string, for example a file name, as an IMAP literal. The function turns each literal into a quoted string. Then it calls `parse()` and returns the list after the word `BODYSTRUCTURE`.

### `parse(raw) -> list`

Turns an IMAP answer into nested Python lists. A parenthesis opens or closes a list. A quoted string becomes a `str`. `NIL` becomes `None`. Other atoms, for example numbers, stay as `str`.

### `leaf_parts(structure, section="") -> list[tuple[str, str, str]]`

Returns one tuple for each single part of the email, in order: section number, content type and file name. The section number is the IMAP part number, for example `1.1` or `2`. A multipart list starts with its child lists. The function goes into each child. An email without parts has one part, section `1`.

### `file_name(node) -> str | None`

Finds the `NAME` or `FILENAME` parameter in the lists of one part. `NAME` is in the content type parameters, `FILENAME` is in the content disposition.

### `fetch_without_video(mailbox, uid, parts) -> MailMessage`

Fetches the header and every part that is not a video, in one `FETCH` command:

| Item | Content |
|------|---------|
| `BODY.PEEK[HEADER]` | The header of the email |
| `BODY.PEEK[<section>.MIME]` | The header of one part |
| `BODY.PEEK[<section>]` | The content of one part |

Then it joins the pieces into one email. All parts go flat under the top-level boundary from the header. A video becomes an empty part with the content type and the file name. `content.extract()` handles that part as a file that it does not send to the model. So the post names the video. The function returns a `MailMessage` with the UID, as `imap-tools` does.

Moving the current email during the loop is safe, because the fetch uses the UIDs from the search, not sequence numbers.

CAUTION: when the owner opens an email of the inbox label in the Gmail web interface, Gmail sets the Seen flag. The app then skips this email, and it stays in the inbox label. To process it again, mark it as unread in Gmail.

### `move(mailbox, uids, folder)`

Moves the emails with these UIDs to the label `folder`. With the `MOVE` capability, this is one IMAP `MOVE` command: Gmail removes the inbox label and adds the new label. This is the commit step for every outcome.

## Constants, limits and flags

| Name | Source | Meaning |
|------|--------|---------|
| `IMAP_HOST` | Setting | IMAP server, port 993 with SSL |
| `IMAP_USER`, `IMAP_PASSWORD` | Settings | Login of the dedicated mailbox |
| `IMAP_FOLDER_INBOX` | Setting | The label that `connect()` selects |
| `IMAP_FOLDER_PROCESSED`, `IMAP_FOLDER_IGNORED`, `IMAP_FOLDER_FAILED` | Settings | The labels that `ensure_labels()` creates |
| `IMAP_TIMEOUT_SECONDS` | Setting | Socket timeout. A stalled connection cannot block the loop |

## Errors and exit codes

The module catches errors only in `close()`. Every other IMAP error goes to the caller:

| Caller | Result of an IMAP error |
|--------|-------------------------|
| `main.check_services()` | Exit code 1 |
| `main.poll()` | The poll ends. The next poll tries again |

A wrong app password raises `imap_tools.errors.MailboxLoginError`.

## Tests

`tests/test_mail.py` uses a fake `MailBox`. It covers three cases:

- `refresh_capabilities()` picks up `MOVE` from the answer after login.
- `leaf_parts()` finds the text part, the HTML part and the video part of a real `BODYSTRUCTURE`.
- `fetch_unseen()` does not fetch the video part. The returned email has the text and an empty video attachment with the file name.
