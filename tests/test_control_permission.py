from alfredo.control import permission


def test_summarize_write_and_bash():
    assert "config.py" in permission.summarize("Write", {"file_path": "alfredo/config.py"})
    assert "git commit" in permission.summarize("Bash", {"command": "git commit -m x"})


def test_is_yes():
    assert permission.is_yes("sí")
    assert permission.is_yes("  SI ")
    assert permission.is_yes("ok")
    assert not permission.is_yes("no")
    assert not permission.is_yes("dale que no")  # only exact affirmatives


def test_decide_allow_on_yes():
    sent = []
    answers = [None, {"Text": "sí"}]
    res = permission.decide(
        "Write", {"file_path": "x"},
        send=lambda t: (sent.append(t) or "CID"),
        make_poll=lambda after_id: (lambda: answers.pop(0)),
        sleep=lambda s: None, now=lambda: 0.0, timeout=300)
    assert res == {"behavior": "allow", "updatedInput": {"file_path": "x"}}
    assert sent and sent[0].startswith("⚠️")


def test_decide_anchors_poll_on_confirm_msgid():
    seen = {}
    permission.decide(
        "Write", {"file_path": "x"},
        send=lambda t: "CONFIRM_ID",
        make_poll=lambda after_id: (seen.__setitem__("id", after_id),
                                    lambda: {"Text": "sí"})[1],
        sleep=lambda s: None, now=lambda: 0.0, timeout=300)
    assert seen["id"] == "CONFIRM_ID"   # poll was anchored on the confirm's MsgID


def test_decide_deny_on_no():
    res = permission.decide(
        "Bash", {"command": "rm -rf /"},
        send=lambda t: "CID",
        make_poll=lambda after_id: (lambda: {"Text": "no"}),
        sleep=lambda s: None, now=lambda: 0.0, timeout=300)
    assert res["behavior"] == "deny"


def test_decide_deny_on_timeout():
    clock = {"t": 0.0}
    def now():
        clock["t"] += 120.0
        return clock["t"]
    res = permission.decide(
        "Write", {"file_path": "x"},
        send=lambda t: "CID",
        make_poll=lambda after_id: (lambda: None),   # never answers
        sleep=lambda s: None, now=now, timeout=300)
    assert res["behavior"] == "deny"
    assert "timeout" in res["message"].lower() or "no confirm" in res["message"].lower()
