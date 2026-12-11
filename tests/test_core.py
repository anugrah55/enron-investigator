"""Unit tests on synthetic, fictional emails (no competition data)."""
from fastapi.testclient import TestClient

from investigator.citations import verify_citations
from investigator.parse import normalize_subject, parse_date, segment_body
from investigator.store import CaseStore, fts_query
from investigator.tools import Toolbox


def raw_email(frm, to, date, subject, body, folder="\\Inbox", origin="Doe-J", xfrom=""):
    return (f"Message-ID: <{abs(hash((frm, date, subject, folder)))}.JavaMail.test@local>\n"
            f"Date: {date}\nFrom: {frm}\nTo: {to}\nSubject: {subject}\n"
            "Mime-Version: 1.0\nContent-Type: text/plain; charset=us-ascii\nContent-Transfer-Encoding: 7bit\n"
            f"X-From: {xfrom or frm}\nX-To: {to}\nX-cc: \nX-bcc: \nX-Folder: {folder}\nX-Origin: {origin}\n"
            "X-FileName: test.pst\n\n" + body)


FORWARD_BODY = """FYI - see below.

---------------------- Forwarded by Pat Lee/HOU/ECT on 01/30/2001 09:15 AM ---------------------------


	"Rivera, Sam" <srivera@example.org>
	01/29/2001 05:02 PM

		 To: Pat Lee/HOU/ECT@ECT
		 cc:
		 Subject: Widget audit

The widget audit report is attached. The board approved the
widget budget on Monday.
"""

OUTLOOK_BODY = """Agreed.

 -----Original Message-----
From: 	Chen, Dana
Sent:	Tuesday, October 23, 2001 5:20 PM
To:	Lee, Pat
Subject:	Re: Plan

We will file the plan next week.
"""


def test_parse_date_keeps_local_clock():
    local, utc = parse_date("Wed, 31 Jan 2001 23:30:00 -0800 (PST)")
    assert local == "Wed 2001-01-31 23:30 PST"
    assert utc == "2001-02-01T07:30:00Z"  # next day in UTC; local stays the 31st


def test_normalize_subject():
    assert normalize_subject("RE: FW: Re: Widget  audit") == "widget audit"


def test_segments_notes_forward():
    segs = segment_body(FORWARD_BODY, "Lee, Pat", "Tue 2001-01-30 09:20 PST", "FW: Widget audit")
    assert [s.kind for s in segs] == ["authored", "forwarded"]
    assert segs[1].author.startswith("Rivera, Sam")
    assert segs[1].forwarded_by == "Pat Lee/HOU/ECT"
    assert segs[1].date == "01/29/2001 05:02 PM"
    assert "board approved" in segs[1].text


def test_segments_outlook_original_message():
    segs = segment_body(OUTLOOK_BODY, "Lee, Pat", "x", "RE: Plan")
    assert [s.kind for s in segs] == ["authored", "original_message"]
    assert segs[1].author == "Chen, Dana"
    assert segs[1].subject == "Re: Plan"


def make_store():
    store = CaseStore()
    items = [
        {"doc_id": "T-1", "raw": raw_email("pat.lee@example.com", "team@example.com",
                                            "Tue, 30 Jan 2001 09:20:00 -0800 (PST)", "FW: Widget audit",
                                            FORWARD_BODY, folder="\\Lee, Pat\\Sent Items", origin="Lee-P")},
        # the same message in a recipient's inbox: must merge with T-1
        {"doc_id": "T-2", "raw": raw_email("pat.lee@example.com", "team@example.com",
                                            "Tue, 30 Jan 2001 09:20:00 -0800 (PST)", "FW: Widget audit",
                                            FORWARD_BODY, folder="\\Kim\\Inbox", origin="Kim-A")},
        {"doc_id": "T-3", "raw": raw_email("dana.chen@example.com", "pat.lee@example.com",
                                            "Wed, 24 Oct 2001 10:00:00 -0700 (PDT)", "RE: Plan", OUTLOOK_BODY)},
        {"doc_id": "T-4", "raw": raw_email("sam.rivera@example.org", "pat.lee@example.com",
                                            "Mon, 29 Jan 2001 17:02:00 -0800 (PST)", "Widget audit",
                                            "The widget audit report is attached.\n")},
    ]
    assert store.ingest(items) == 4
    return store


def test_dedup_and_copies():
    store = make_store()
    b = store.bounds()
    assert b["emails_ingested"] == 4 and b["distinct_messages"] == 3
    mid = store.mid_for("T-2")
    assert mid == store.mid_for("T-1")
    assert {c["doc_id"] for c in store.copies(mid)} == {"T-1", "T-2"}


def test_find_exact_marks_quoted_author_and_spans_line_breaks():
    tools = Toolbox(make_store())
    out = tools.find_exact("approved the widget budget")  # wraps across a line break in the body
    assert "1 distinct messages" in out
    assert "quoted block #1" in out and "Rivera, Sam" in out
    out2 = tools.find_exact("widget audit report is attached")
    assert out2.index("T-4") < out2.index("T-1")  # chronological: the original comes first


def test_count_senders_and_search_and_sql():
    tools = Toolbox(make_store())
    out = tools.count_senders("widget audit report")
    assert "Distinct envelope sender addresses: 2" in out
    assert "T-" in tools.search("widget audit")
    assert "Only SELECT" in tools.sql("DELETE FROM messages")
    assert "SQL error" in tools.sql("SELECT * FROM messages; DROP TABLE messages")
    res = tools.sql("SELECT COUNT(*) AS n FROM messages")
    assert res.splitlines()[1].strip() == "3"


def test_read_email_marks_blocks():
    out = Toolbox(make_store()).read_email("T-2")
    assert "⟦quoted block #1: forwarded; author: Rivera, Sam" in out
    assert "Sent Items" in out  # the copy list shows the sender's own Sent folder


def test_fts_query_sanitises():
    assert fts_query('Bill-7 "fails to pass" O\'Neil*') == '"fails to pass" "Bill" "7" "O" "Neil"*'
    assert fts_query("AND OR") == ""


def test_citations_repaired_or_dropped():
    store = make_store()
    cites, notes = verify_citations(store, [
        {"doc_id": "T-1", "excerpt": "The board approved the widget budget on Monday."},  # wrapped line
        {"doc_id": "T-3", "excerpt": "The widget audit report is attached."},           # wrong doc
        {"doc_id": "T-3", "excerpt": "Something nobody wrote anywhere at all here."},
    ])
    assert cites[0]["doc_id"] == "T-1" and "\n" in cites[0]["excerpt"]  # exact original span
    assert cites[1]["doc_id"] != "T-3"
    assert len(cites) == 2 and any("dropped" in n for n in notes)


def test_http_contract_without_llm(monkeypatch):
    from investigator import server

    class FakeResult:
        answer = {"conclusion": "no", "tempting_evidence": "t", "decisive_rebuttal": "d",
                  "citations": [], "timeline": "", "confidence": 0.7}
        seconds, cost_usd, steps, notes = 0.1, 0.0, 1, []

    class FakeInvestigator:
        def __init__(self, store):
            pass

        def investigate(self, question, history):
            return FakeResult()

    monkeypatch.setattr(server, "Investigator", FakeInvestigator)
    c = TestClient(server.app)
    assert c.get("/health").json() == {"status": "ok"}
    assert c.post("/reset").json() == {"status": "ok"}
    items = [{"doc_id": "T-9", "raw": raw_email("a@example.com", "b@example.com",
                                                  "Mon, 29 Jan 2001 17:02:00 -0800 (PST)", "x", "hello\n")}]
    assert c.post("/ingest", json={"emails": items}).json() == {"status": "ok", "ingested": 1}
    r = c.post("/query", json={"session_id": "s", "turn": 1, "question": "Did it happen?"}).json()
    assert set(r) == {"conclusion", "tempting_evidence", "decisive_rebuttal", "citations", "timeline", "confidence"}


def test_segmenter_fast_on_long_lines_and_wrapped_headers():
    import time
    long_line = ("word " * 1200) + "on 12/12/2000 10:00 AM"
    body = "Hi\n" + long_line + "\n" + OUTLOOK_BODY
    t = time.time()
    segs = segment_body(body * 5, "x", "y", "z")
    assert time.time() - t < 0.5
    assert any(s.kind == "original_message" for s in segs)
    notes = ("Thanks.\n\nTerry Hill\n01/11/2001 11:40 AM\nTo: Ann Lee/ET&S/Enron@ENRON, Bo \n"
             "Wu/ET&S/Enron@ENRON\ncc: Cy Ng/HOU/ECT@ECT \n\nSubject: Re: Storage gas\n\nSee attached.\n")
    segs = segment_body(notes, "x", "y", "z")
    assert segs[1].kind == "notes_reply" and segs[1].author == "Terry Hill"
    assert segs[1].subject == "Re: Storage gas"
