from tests.conftest import load_fixture
from alfredo.sources import gmail


def make_runner(captured):
    def run(args):
        captured.append(args)
        if "list" in args:
            return load_fixture("gmail_list.json")
        return load_fixture("gmail_read.json")
    return run


def test_collect_gmail_parses_messages():
    captured = []
    cands = gmail.collect_gmail(after_date="2026/06/01", run=make_runner(captured))
    assert len(cands) == 2
    c = cands[0]
    assert c.channel_kind == "email"
    assert c.channel_ext_id == "colegio.example"   # dominio del remitente
    assert c.sender == "secretaria@colegio.example"
    assert c.source_ref == "<abc@colegio.example>"
    assert c.ts == "2026-06-19"  # RFC2822 'Fri, 19 Jun 2026 ...' → YYYY-MM-DD
    assert "encuentro" in c.text.lower()
    assert "Próximo encuentro" in c.text  # subject incluido


def test_collect_gmail_builds_after_query():
    captured = []
    gmail.collect_gmail(after_date="2026/06/01", run=make_runner(captured))
    list_args = captured[0]
    params = list_args[list_args.index("--params") + 1]
    assert "after:2026/06/01" in params
    assert "in:inbox" in params


def test_collect_gmail_handles_null_messages():
    # gws puede devolver messages null cuando el inbox no tiene resultados.
    def run(args):
        return '{"messages": null}'
    assert gmail.collect_gmail(after_date=None, run=run) == []
