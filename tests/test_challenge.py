"""Packing an entry for the challenge, and not believing everything that comes back."""

import io
import json
import shutil
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from boomer_clanks import challenge, documents
from boomer_clanks.building import Building
from boomer_clanks.cli import main
from boomer_clanks.config import load_company
from boomer_clanks.worklog import digest
from test_inbox import CSV, Duo

SOL = "So11111111111111111111111111111111111111112"
HOUSE = Path(__file__).parent.parent / "challenge/entries/prettyjson"


class PaidDuo(Duo):
    """The same two, with an AI model to thank for it."""

    def __init__(self, company, meter):
        self.meter = meter

    def work(self, desk, unread, reminders, today):
        super().work(desk, unread, reminders, today)
        usage = NS(input_tokens=1000, output_tokens=50, cache_read_input_tokens=200, cache_creation_input_tokens=None)
        self.meter.punch(desk.agent.id, "Ollama", NS(model="qwen3.5", id="msg_1", usage=usage), 2.04, 0.0)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / "challenge/entries").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def do_a_job(brain=PaidDuo, about="Supplies"):
    building = Building(load_company("consolidated"), Path("my-office"), brain)
    building.send(f"Add this up, please. It's at {Path.home()}/*secret*.", about, [CSV])
    building.work()


@pytest.fixture
def entry(repo):
    do_a_job()
    return challenge.enter(load_company("consolidated"), Path("my-office"), "Octo-Cat", SOL)


def rewrite(entry, change):
    record = json.loads((entry / "entry.json").read_text())
    change(record)
    (entry / "entry.json").write_text(json.dumps(record))


def test_a_finished_job_makes_an_entry(entry):
    assert entry.name == "octo-cat" and {p.name for p in entry.iterdir()} == {"entry.json", "README.md", "Supplies.xlsx"}
    problems, record = challenge.check(entry)
    assert problems == []
    card = record["timecards"][0]
    assert (card["model"], card["input"], card["output"], card["seconds"]) == ("qwen3.5", 1200, 50, 2.0)
    page = (entry / "README.md").read_text()
    assert "[Supplies.xlsx](Supplies.xlsx)" in page and "qwen3.5 (Ollama)" in page
    assert "Gary Pruitt approves WR-001: Added it up again" in page and r"\*secret\*" in page
    assert record["sol"] == SOL and f"| SOL address | `{SOL}` |" in page
    assert str(Path.home()) not in page + (entry / "entry.json").read_text()
    assert "consolidated.example" not in json.dumps(record["office"])
    assert "Supplies.xlsx" in challenge.replay(record, {"Supplies.xlsx": (entry / "Supplies.xlsx").read_bytes()})


def test_the_commands(entry, capsys, monkeypatch):
    summary = Path("summary.md")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    main(["challenge", "enter", "wr-001", "--github", "octo-cat", "--sol", SOL])
    out = capsys.readouterr().out
    assert "including all" in out and f"Your SOL address: {SOL}" in out
    with pytest.raises(SystemExit) as done:
        main(["challenge", "check", str(entry)])
    assert done.value.code == 0 and "## They answered" in summary.read_text()
    assert Path("office-output/challenge-octo-cat.html").exists()
    (entry / "notes.txt").write_text("hello")
    with pytest.raises(SystemExit) as done:
        main(["challenge", "check", str(entry)])
    assert done.value.code == 1 and "notes.txt does not belong" in capsys.readouterr().out


def test_work_without_an_ai_does_not_count(repo):
    do_a_job(Duo)
    problems, _ = challenge.check(challenge.enter(load_company("consolidated"), Path("my-office"), "octocat", "none"))
    assert len(problems) == 1 and "no timecards" in problems[0]


def test_other_jobs_are_not_published_by_accident(repo):
    company = load_company("consolidated")
    with pytest.raises(ValueError, match="nobody has worked"):
        challenge.enter(company, Path("my-office"), "octocat", "none")
    do_a_job()
    do_a_job(about="Layoffs")
    with pytest.raises(ValueError, match="also worked on WR-001"):
        challenge.enter(company, Path("my-office"), "octocat", "none")
    assert not list(Path("challenge/entries").iterdir())
    assert challenge.check(challenge.enter(company, Path("my-office"), "octocat", "none", everything=True))[0] == []
    with pytest.raises(ValueError, match="not a GitHub username"):
        challenge.enter(company, Path("my-office"), "../../docs", "none", everything=True)


@pytest.mark.parametrize("change,problem", [
    (lambda r: r.update(github="somebody-else"), "from somebody-else"),
    (lambda r: r.update(timecards=[c for c in r["timecards"] if c["agent"] != "gary"]), "gary worked on Supplies.xlsx without a timecard"),
    (lambda r: next(iter(r["papers"].values())).update(signed_by=["linda"]), "no second agent approved"),
    (lambda r: next(iter(r["papers"].values())).update(signed_by=["steve"]), "steve worked on Supplies.xlsx, but does not work here"),
    (lambda r: r.update(sol="send-it-to-me"), "not a Solana address"),
    (lambda r: r.pop("sol"), "damaged"),
    (lambda r: r.update(papers={}), "nobody in the office wrote"),
    (lambda r: r["items"][0].update(status="open"), "never delivered"),
    (lambda r: r.update(events=[e for e in r["events"] if e["kind"] != "deliver"]), "never delivered"),
    (lambda r: r.update(items=[]), "damaged"),
    (lambda r: r.update(events="lots"), "damaged"),
    (lambda r: r["office"].update(agents=[{}]), "damaged"),
    (lambda r: r["timecards"][0].update(cost="free"), "damaged"),
    (lambda r: r["events"][0].pop("at"), "damaged"),
])
def test_a_record_that_does_not_add_up_is_caught(entry, change, problem):
    rewrite(entry, change)
    problems, _ = challenge.check(entry)
    assert problem in " ".join(problems)


def test_files_have_to_be_the_ones_they_made(entry):
    book = entry / "Supplies.xlsx"
    book.write_bytes(documents.build_workbook([("Total", [["TOTAL"], [84.5]])]))
    assert "nobody in the office wrote this version" in " ".join(challenge.check(entry)[0])
    book.unlink()
    assert "not the ones that were delivered" in " ".join(challenge.check(entry)[0])
    (entry / "entry.json").write_text("{")
    assert "damaged" in " ".join(challenge.check(entry)[0])
    (entry / "entry.json").unlink()
    assert "there is no entry.json" in " ".join(challenge.check(entry)[0])


def test_somebody_elses_entry_is_still_theirs(entry):
    copy = entry.parent / "copycat"
    shutil.copytree(entry, copy)
    rewrite(copy, lambda r: r.update(github="copycat", sol=None))
    assert challenge.check(copy)[0] == ["this is the same work as octo-cat's entry"]
    rewrite(copy, lambda r: r.update(sol=SOL))
    assert "same SOL address as octo-cat's entry" in challenge.check(copy)[0][1]


def test_only_a_solana_address_will_do(repo):
    key, secret = int.from_bytes(bytes(range(1, 65))), ""
    while key:
        key, digit = divmod(key, 58)
        secret = challenge.BASE58[digit] + secret
    assert challenge.wallet(f" {SOL} ") == SOL and challenge.wallet("None") is None
    with pytest.raises(ValueError, match="PRIVATE KEY") as error:
        challenge.wallet(secret)
    assert secret not in str(error.value)
    for wrong in ("0x52908400098527886E0F7030069857D2E4169EE7", SOL[:-3], "apple banana cherry", ""):
        with pytest.raises(ValueError, match="not a (whole )?Solana address"):
            challenge.wallet(wrong)


def add_part(content, name, data):
    buffer = io.BytesIO(content)
    with zipfile.ZipFile(buffer, "a") as package:
        package.writestr(name, data)
    return buffer.getvalue()


@pytest.mark.parametrize("name,part,data,problem", [
    ("a.xlsx", "xl/vbaProject.bin", b"", "hidden"),
    ("a.xlsx", "xl/externalLinks/externalLink1.xml", b"", "hidden"),
    ("a.docx", "word/_rels/settings.xml.rels", b'<Relationship TargetMode="External" Target="http://x.example/t.dotm"/>', "outside"),
    ("a.docx", "word/header9.xml", b"<w:instrText>DDEAUTO cmd</w:instrText>", "field code"),
    ("a.xlsx", "xl/padding.xml", b"0" * (challenge.MAX_UNPACKED + 1), "bigger than it looks"),
])
def test_booby_traps_are_not_opened(name, part, data, problem):
    plain = documents.build_workbook([("S", [["a"]])]) if name.endswith("xlsx") else documents.build_document("T", "Hi", "Gary", "Acme")
    assert challenge.unsafe(name, plain) is None
    assert problem in challenge.unsafe(name, add_part(plain, part, data))


def test_a_formula_the_office_would_refuse_is_refused_here(entry):
    from openpyxl import load_workbook
    book = load_workbook(entry / "Supplies.xlsx")
    book["Total"]["A9"] = '=HYPERLINK("http://x.example","Claim your prize")'
    book.save(entry / "Supplies.xlsx")
    rewrite(entry, lambda r: r["papers"].update({digest((entry / "Supplies.xlsx").read_bytes()): next(iter(r["papers"].values()))}))
    problems, _ = challenge.check(entry)
    assert len(problems) == 1 and "HYPERLINK" in problems[0]
    assert "open properly" in challenge.unsafe("a.xlsx", b"not a workbook")


def test_our_own_entry_still_passes():
    assert challenge.check(HOUSE)[0] == []
