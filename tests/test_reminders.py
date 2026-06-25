import json

from alfredo import reminders


def test_ensure_list_creates_when_missing():
    calls = []
    def run(args):
        calls.append(args)
        if "show-lists" in args:
            return "Groceries\nRecordatorios\n"
        return ""
    reminders.ensure_list(run=run)
    assert any("new-list" in c and "Alfredo" in c for c in calls)


def test_ensure_list_skips_when_present():
    calls = []
    def run(args):
        calls.append(args)
        if "show-lists" in args:
            return "Alfredo\nGroceries\n"
        return ""
    reminders.ensure_list(run=run)
    assert not any("new-list" in c for c in calls)


def test_add_reminder_builds_args_with_due_and_priority():
    captured = []
    def run(args):
        captured.append(args)
        return ""
    reminders.add_reminder(title="Pagar cuota", notes="vía X\n[alfredo:1]",
                           due_date="2026-06-25", due_time="09:00",
                           priority="high", run=run)
    a = captured[0]
    assert a[:3] == [reminders.config.REMINDERS_BIN, "add", "Alfredo"]
    assert "Pagar cuota" in a
    assert "--priority" in a and a[a.index("--priority") + 1] == "high"
    assert "--due-date" in a and a[a.index("--due-date") + 1] == "2026-06-25 09:00"
    assert "--notes" in a and "[alfredo:1]" in a[a.index("--notes") + 1]


def test_add_reminder_omits_due_when_none():
    captured = []
    def run(args):
        captured.append(args)
        return ""
    reminders.add_reminder(title="T", notes="n", due_date=None, due_time=None,
                           priority="none", run=run)
    assert "--due-date" not in captured[0]


def test_list_reminders_parses_json():
    def run(args):
        return json.dumps([
            {"externalId": "E1", "isCompleted": True, "notes": "x [alfredo:5]", "title": "T1"},
            {"externalId": "E2", "isCompleted": False, "notes": "", "title": "T2"},
        ])
    out = reminders.list_reminders(run=run)
    assert out[0] == {"external_id": "E1", "is_completed": True,
                      "notes": "x [alfredo:5]", "title": "T1"}
    assert out[1]["is_completed"] is False


def test_list_reminders_empty_output():
    assert reminders.list_reminders(run=lambda args: "") == []


def test_complete_and_delete_use_external_id():
    captured = []
    def run(args):
        captured.append(args)
        return ""
    reminders.complete_reminder("E9", run=run)
    reminders.delete_reminder("E9", run=run)
    assert captured[0] == [reminders.config.REMINDERS_BIN, "complete", "Alfredo", "E9"]
    assert captured[1] == [reminders.config.REMINDERS_BIN, "delete", "Alfredo", "E9"]
