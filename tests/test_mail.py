from kindergarten_email_checker.mail import fetch_unseen, leaf_parts, parse, refresh_capabilities


class FakeClient:
    capabilities = ("IMAP4REV1", "IDLE")

    def capability(self):
        return "OK", [b"IMAP4rev1 IDLE MOVE UIDPLUS"]


class FakeMailbox:
    client = FakeClient()


def test_refresh_capabilities_picks_up_move():
    mailbox = FakeMailbox()
    refresh_capabilities(mailbox)
    assert "MOVE" in mailbox.client.capabilities


# The BODYSTRUCTURE of a real email: text and HTML, then a video.
VIDEO_STRUCTURE = (
    b'1 (UID 48 BODYSTRUCTURE ((("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "7BIT" 5 1 NIL NIL NIL)'
    b'("TEXT" "HTML" ("CHARSET" "UTF-8") NIL NIL "7BIT" 12 1 NIL NIL NIL) "ALTERNATIVE" '
    b'("BOUNDARY" "inner") NIL NIL)("VIDEO" "MP4" ("NAME" "VID-1.mp4") NIL NIL "BASE64" 16742456 '
    b'NIL ("ATTACHMENT" ("FILENAME" "VID-1.mp4")) NIL) "MIXED" ("BOUNDARY" "outer") NIL NIL))'
)
HEADER = (
    b"From: a@example.org\r\nSubject: Video\r\n"
    b'Content-Type: multipart/mixed; boundary="outer"\r\n\r\n'
)


class VideoClient:
    def __init__(self):
        self.commands = []

    def uid(self, command, uid, items):
        self.commands.append(items)
        if items == "(BODYSTRUCTURE)":
            return "OK", [VIDEO_STRUCTURE]
        return "OK", [
            (b"1 (UID 48 BODY[HEADER] {99}", HEADER),
            (b" BODY[1.1.MIME] {44}", b"Content-Type: text/plain; charset=UTF-8\r\n\r\n"),
            (b" BODY[1.1] {5}", b"Hola!"),
            (b" BODY[1.2.MIME] {43}", b"Content-Type: text/html; charset=UTF-8\r\n\r\n"),
            (b" BODY[1.2] {12}", b"<p>Hola!</p>"),
            b")",
        ]


class VideoMailbox:
    def __init__(self):
        self.client = VideoClient()

    def uids(self, criteria):
        return ["48"]


def test_leaf_parts_of_video_email():
    structure = parse(VIDEO_STRUCTURE)[1][3]
    assert leaf_parts(structure) == [
        ("1.1", "text/plain", ""),
        ("1.2", "text/html", ""),
        ("2", "video/mp4", "VID-1.mp4"),
    ]


def test_fetch_unseen_does_not_download_video():
    mailbox = VideoMailbox()
    [message] = list(fetch_unseen(mailbox))
    assert "BODY.PEEK[2]" not in mailbox.client.commands[1]
    assert message.uid == "48"
    assert message.subject == "Video"
    assert message.text == "Hola!"
    assert [(a.filename, a.content_type, a.payload) for a in message.attachments] == [
        ("VID-1.mp4", "video/mp4", b"")
    ]
