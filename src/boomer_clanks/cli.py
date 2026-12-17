"""boomer: punch in, punch out."""

from __future__ import annotations

import argparse
import os
import sys
import threading
import webbrowser
from datetime import datetime, time
from pathlib import Path

from . import DOCS, __version__, providers
from .brains import ClaudeBrain, ScriptedBrain
from .building import Building, weekday
from .casework import new_text
from .config import COMPANIES, Company, load_company
from .costs import Meter
from .ledger import Ledger
from .office.simulated import SimulatedOffice
from .pace import SimulatedClock, WallClock
from .records import FolderShelf, Records
from .workday import State, Workday
from .worklog import WorkLog

OUTPUT = Path("office-output")


def narrator(company: Company):
    names = {p.id: p.name.split()[0] for p in company.everyone}

    def people(ids: list[str]) -> str:
        shown = [names.get(i, i) for i in ids]
        return ", ".join(shown[:3]) + (f" and {len(shown) - 3} more" if len(shown) > 3 else "")

    def say(entry: dict) -> None:
        who = names.get(entry["who"], entry["who"])
        line = {
            "email": lambda: f"✉  {who} → {people(entry['to'] + entry['cc'])}: {entry['subject']}",
            "invite": lambda: f"📅 {who} scheduled \"{entry['subject']}\" ({len(entry['attendees']) + 1} people)",
            "meeting": lambda: f"☕ MEETING: {entry['subject']} ({len(entry['attendees'])} people, {entry['minutes']} min)",
            "file": lambda: f"💾 {who} saved {entry['name']}",
            "edit": lambda: f"💾 {who} edited {entry['name']}",
            "decline": lambda: f"📅 {who} declined a meeting: {entry['reason']}",
            "held": lambda: f"✋ {who}'s mail from outside the directory was held for a person",
            "assign": lambda: f"📋 {who} gave {people([entry['to']])} {entry['item']}: {entry['title']}",
            "submit": lambda: f"📥 {who} sent {entry['item']} to {people([entry['to']])} to check",
            "review": lambda: f"{'✅' if entry['approved'] else '↩ '} {who} {'approved' if entry['approved'] else 'sent back'} "
                              f"{entry['item']}: {entry['notes'].splitlines()[0]}",
            "ask": lambda: f"❓ {who} has a question about {entry['item']}",
            "deliver": lambda: f"📦 {who} DELIVERED {entry['item']} to {people([entry['to']])}: "
                               f"{', '.join(entry['files']) or 'by email'}",
            "stuck": lambda: f"⚠  {entry['item']} has stalled with {who}",
            "problem": lambda: f"⚠  {who}: {entry['error']}",
            "gave_up": lambda: f"⚠  {who} gave up on: {', '.join(entry['subjects'])}",
            "refused": lambda: f"⚠  {who} would rather not",
            "freeze": lambda: f"🧊 SPENDING FREEZE, effective immediately: {entry['reason']}",
        }.get(entry["kind"])
        if line:
            print(f"{datetime.fromisoformat(entry['at']):%H:%M}  {line()}")

    return say


def print_scoreboard(ledger: Ledger, meter: Meter | None = None) -> None:
    s = ledger.scoreboard()
    print(f"""
  END OF DAY REPORT
  Requests delivered ......... {s['delivered']} of {s['requests']}
  Checks by a second agent ... {s['checked']} ({s['sent_back']} sent back)
  Emails sent ................ {s['emails']}
  ...to more than one person . {s['emails_to_multiple_people']}
  Meetings held .............. {s['meetings']}
  Person-hours in meetings ... {s['meeting_hours']}
  Spreadsheets ............... {s['spreadsheets']}
  Word documents ............. {s['word_documents']}
  Files named FINAL .......... {s['files_named_final']}""")
    if meter:
        print(f"  AI calls ................... {meter.calls}\n  Cost ....................... ${meter.spent:.2f}")


def finish(args, company: Company, office: SimulatedOffice, ledger: Ledger, meter: Meter | None,
           note: str) -> None:
    from .viewer import build_viewer

    folder = Path(args.output)
    office.save(folder)
    page = folder / "office.html"
    page.write_text(build_viewer(company, office.files, ledger, meter, note), encoding="utf-8")
    print_scoreboard(ledger, meter)
    print(f"\n  Real files: {folder / 'S-Drive'}\n  Watch it back: {page}")
    if args.open:
        webbrowser.open(page.resolve().as_uri())


def cmd_demo(args) -> None:
    company = load_company("consolidated")
    company.pace.follow_up_minutes = 0  # Scripted agents do not forget.
    brain = ScriptedBrain(COMPANIES / f"{args.story}.script")
    clock = SimulatedClock(weekday(company, brain.date))
    ledger = Ledger(echo=narrator(company))
    office = SimulatedOffice(clock.now)
    cabinet = Records(FolderShelf(company.knowledge))
    day = Workday(company, office, brain, ledger, clock, workers=1, cabinet=cabinet)
    pending = list(brain.mail_from_humans)

    def deliver(_=None) -> None:
        while pending and time.fromisoformat(pending[0]["at"]) <= clock.now().time():
            human_mail(company, office, ledger, clock, **{k: v for k, v in pending.pop(0).items() if k != "at"})

    print(f"{company.name}. \"{company.motto}\"\nScripted demo: no AI is running and nothing leaves this computer.\n")
    deliver()
    day.run_simulated_day(on_tick=deliver)
    finish(args, company, office, ledger, None, "Scripted demo. No AI was running.")


def human_mail(company, office, ledger, clock, *, to: list[str], subject: str, body: str, **sender) -> None:
    person = company.find(sender["from"])
    people = [company.find(name) for name in to]
    if person is None or None in people:
        raise SystemExit(f"nobody called {', '.join(to)} works here")
    office.send(person.email, [p.email for p in people], [], subject, body)
    ledger.record(clock.now(), "email", person.id, to=[p.id for p in people], cc=[], subject=subject,
                  body=body, attachments=[], importance="normal")


def staff(args) -> Company:
    """The company on the command line, with any changes made there."""
    company = load_company(args.company)
    if args.knowledge:
        # The shipped company's story does not apply to somebody else's files.
        company.knowledge, company.about = Path(args.knowledge).expanduser().resolve(), ""
    if args.budget:
        company.limits.daily_budget_usd = args.budget
    brain = providers.choose(company, args.provider, args.model)
    # One computer runs one model at a time, so a queue would only make everyone time out.
    args.workers = args.workers or (1 if brain.local else max(32, len(company.agents) // 4))
    if not brain.is_claude:
        print(f"Asking {brain.name} for {company.model}. " + ("Loading it can take a minute." if brain.local else ""), flush=True)
    return company


def cabinet_report(records: Records) -> str:
    if not records.shelf:
        return "No company files. Point them at a folder with --knowledge."
    skipped = "".join(f"\n  Could not read {name}: {why}" for name, why in sorted(records.unreadable.items()))
    return f"The filing cabinet has {len(records.names())} files in it.{skipped}"


def cmd_ask(args) -> None:
    company = staff(args)
    folder = Path(args.output)
    building = Building(company, folder, echo=narrator(company), workers=args.workers)
    building.day.brain.check_credentials()
    if not args.task and not building.busy:
        raise SystemExit('give them something to do: boomer ask "Compare these three options and recommend one"')
    if args.task:
        files = [(Path(f).name, Path(f).expanduser().read_bytes()) for f in args.attach]
        building.send(args.task, args.subject, files, args.reply, args.to)
    before = {m.id for m in building.office.mail[company.owner.email].values()}
    print(f"{company.name}, simulated office. Budget ${company.limits.daily_budget_usd:.2f}. {cabinet_report(building.cabinet)}\n")
    try:
        building.work(args.days)
    except KeyboardInterrupt:
        print("\nEveryone is going home. Run `boomer ask` again, without a question, to carry on.")
    for email in building.office.mail[company.owner.email].values():
        if email.id not in before:
            print(f"\n{'-' * 72}\nFrom: {building.company.find(email.sender).name}\nSubject: {email.subject}\n\n{new_text(email.body)}")
    print_scoreboard(building.ledger, building.meter)
    print()
    for item in building.log.requests():
        if item.status == "closed" and item.files:
            print(f"  {item.id}: delivered. Files: {building.out_tray(item)}")
        elif item.status in ("waiting", "stuck"):
            why = "they have a question for you" if item.status == "waiting" else "stalled"
            print(f"  {item.id}: {why}. Answer with: boomer ask --reply {item.id} \"...\"")
        elif item.live:
            print(f"  {item.id}: not finished. Run `boomer ask` without a question to carry on.")
    page = folder / "office.html"
    page.write_text(building.replay(), encoding="utf-8")
    print(f"  Watch it back: {page}")
    if args.open:
        webbrowser.open(page.resolve().as_uri())


def cmd_inbox(args) -> None:
    from .inbox import Inbox, serve

    company = staff(args)
    building = Building(company, Path(args.output), workers=args.workers)
    building.day.brain.check_credentials()
    inbox = Inbox(building, args.days)
    server = serve(inbox, args.port)
    address = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"{company.name} is open. {cabinet_report(building.cabinet)}\nYour inbox: {address}\n"
          f"Budget ${company.limits.daily_budget_usd:.2f}. Ctrl-C sends everyone home.")
    inbox.start()
    if not args.no_open:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nSaving. Everyone finishes what they are holding first.")
        inbox.close()


def cmd_run(args) -> None:
    from .office.graph import DryRunOffice, GraphOffice

    company = staff(args)
    clock = WallClock(company.tz)
    folder = Path(".boomer")
    real = office = GraphOffice.from_environment(company.tz, read_only=not args.live)
    if not args.live:
        office = DryRunOffice(real, clock.now, {a.email for a in company.agents})
        print("DRY RUN: reading the real tenant, writing nothing to it. Add --live when you are ready.")
    name = "" if args.live else "dry-run-"
    state, log = State(folder / f"{name}state.json"), WorkLog(folder / f"{name}worklog.json")
    ledger = Ledger(folder / "ledger.jsonl", echo=narrator(company))
    meter = Meter(company)
    cabinet = Records(FolderShelf(company.knowledge) if company.knowledge else real.shelf())
    brain = ClaudeBrain(company, meter)
    brain.check_credentials()
    day = Workday(company, office, brain, ledger, clock, meter, args.workers, state, log=log, cabinet=cabinet)
    print(f"{company.name} is open {company.opens:%H:%M} to {company.closes:%H:%M}. "
          f"Budget ${company.limits.daily_budget_usd:.2f} a day. {cabinet_report(cabinet)}\n"
          f"Send work to {company.intake.name} <{company.intake.email}>. Ctrl-C sends everyone home.")
    leaving = threading.Event()
    try:
        day.run_forever(sleep=leaving.wait)
    except KeyboardInterrupt:
        state.save()
        print_scoreboard(ledger, meter)


def cmd_org(args) -> None:
    company = load_company(args.company)
    print(f"{company.name}\n")

    def show(agent, depth: int) -> None:
        print(f"{'    ' * depth}{agent.name}, {agent.title}  [{agent.model or company.model}, {agent.effort or company.effort}]")
        for report in company.reports(agent):
            show(report, depth + 1)

    for agent in company.agents:
        if not agent.reports_to:
            show(agent, 0)


def cmd_doctor(args) -> None:
    from .doctor import examine

    raise SystemExit(0 if examine(load_company(args.company), args.canary) else 1)


def cmd_enter(args) -> None:
    from . import challenge

    folder = challenge.enter(load_company(args.company), Path(args.office), args.github, args.sol, args.request, args.everything)
    print(f"Packed {folder}:")
    for path in sorted(folder.iterdir()):
        print(f"  {path.name}")
    problems, entry = challenge.check(folder)
    if problems:
        raise SystemExit("\nIt is not ready yet:\n" + "\n".join(f"  - {p}" for p in problems))
    emails = sum(e["kind"] == "email" for e in entry["events"])
    print(f"\nYour SOL address: {entry['sol'] or 'none, so no prize'}\n"
          f"Once you push it, anyone can read it, including all {emails} emails and the names of the files they opened.\n"
          f"Look through {folder / challenge.STORY} and {folder / challenge.RECORD} first. CHALLENGE.md has the next step.")


def cmd_check(args) -> None:
    from . import challenge

    folder = Path(args.entry)
    problems, entry = challenge.check(folder)
    for problem in problems:
        print(f"  ✋ {problem}")
    if entry:
        if not problems:
            print(f"  ✅ {folder.name}'s entry is in order. Whether it's any good is up to a person.")
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a", encoding="utf-8") as file:
                file.write(challenge.story(entry))
        page = OUTPUT / f"challenge-{folder.name}.html"
        page.parent.mkdir(exist_ok=True)
        # A file that would not pass is not opened, not even here.
        finished = {} if problems else {p.name: p.read_bytes() for p in folder.iterdir() if p.suffix in challenge.FINISHED}
        page.write_text(challenge.replay(entry, finished), encoding="utf-8")
        print(f"  Watch it back: {page}")
        if args.open:
            webbrowser.open(page.resolve().as_uri())
    raise SystemExit(1 if problems else 0)


def cmd_bench(args) -> None:
    from . import bench

    if args.watch:
        page = bench.watch(args.watch, Path(args.output))
        print(f"Watch {args.watch} agents: {page}")
    else:
        bench.main([int(n) for n in args.agents.split(",")], Path(args.output))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="boomer", description="An agent swarm that communicates through Outlook.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)

    demo = commands.add_parser("demo", help="watch a scripted day (no API key, no tenant)")
    demo.add_argument("story", nargs="?", choices=["report", "stapler"], default="report",
                      help="a compliance report, or a stapler (default: report)")
    demo.set_defaults(run=cmd_demo)
    inbox = commands.add_parser("inbox", help=f"give them work from a web page on this computer (needs an AI model, see {DOCS}/AI_SETUP.md)")
    inbox.add_argument("--port", type=int, default=8365)
    inbox.add_argument("--no-open", action="store_true", help="do not open a browser")
    inbox.set_defaults(run=cmd_inbox)
    ask = commands.add_parser("ask", help=f"give them work from the command line (needs an AI model, see {DOCS}/AI_SETUP.md)")
    ask.add_argument("task", nargs="?", help="what you would write in the email. Leave it out to carry on with open work")
    ask.add_argument("--subject", default="")
    ask.add_argument("--attach", nargs="+", default=[], metavar="FILE")
    ask.add_argument("--reply", metavar="WR-001", help="answer a question, or follow up on an earlier request")
    ask.add_argument("--to", help="who gets it (default: the front desk)")
    ask.add_argument("--open", action="store_true", help="open the replay in a browser")
    ask.set_defaults(run=cmd_ask)
    run = commands.add_parser("run", help="open the office in Microsoft 365 (a dry run, unless --live)")
    run.add_argument("--live", action="store_true", help="actually send, schedule and save")
    run.set_defaults(run=cmd_run)
    for command in (inbox, ask, run):
        command.add_argument("--knowledge", metavar="FOLDER", help="a folder of company documents they can look things up in")
        command.add_argument("--budget", type=float, help="the most to spend on AI, in USD")
        command.add_argument("--provider", default=os.environ.get("BOOMER_PROVIDER"),
                             help=f"whose AI to use: {', '.join(providers.PROVIDERS)}, or the address of a server (default: claude)")
        command.add_argument("--model", default=os.environ.get("BOOMER_MODEL"),
                             help="the model everyone uses. With Claude, opus, sonnet or haiku will do")
        command.add_argument("--workers", type=int, help="how many agents can be busy at once (default: a quarter, at least 32)")
    for command in (inbox, ask):
        command.add_argument("--days", type=int, default=5, help="office days before they stop (default: 5)")
        command.add_argument("--output", default="my-office", help="where the office is kept between visits (default: my-office/)")
    org = commands.add_parser("org", help="print the org chart")
    org.set_defaults(run=cmd_org)
    doctor = commands.add_parser("doctor", help="check a Microsoft 365 setup before going live")
    doctor.add_argument("--canary", required=True, help="a mailbox the app must NOT be able to open")
    doctor.set_defaults(run=cmd_doctor)
    challenge = commands.add_parser("challenge", help="enter the challenge, or check somebody's entry (see CHALLENGE.md)")
    steps = challenge.add_subparsers(dest="step", required=True)
    enter = steps.add_parser("enter", help="pack up a finished job as a pull request")
    enter.add_argument("request", nargs="?", help="which job, like WR-001 (default: the last one delivered)")
    enter.add_argument("--github", required=True, metavar="NAME", help="your GitHub username")
    enter.add_argument("--sol", required=True, metavar="ADDRESS", help="the Solana address for your prize, or none. It will be public")
    enter.add_argument("--office", default="my-office", help="where they worked (default: my-office/)")
    enter.add_argument("--everything", action="store_true", help="the office did other jobs too, and anyone may read about those")
    enter.set_defaults(run=cmd_enter)
    check = steps.add_parser("check", help="check an entry, and play it back")
    check.add_argument("entry", help="its folder, like challenge/entries/prettyjson")
    check.add_argument("--open", action="store_true", help="open the replay in a browser")
    check.set_defaults(run=cmd_check)
    for command in (inbox, ask, run, org, doctor, enter):
        command.add_argument("--company", default=os.environ.get("BOOMER_COMPANY", "consolidated"),
                             help="a shipped company or a path to your own YAML")
    bench = commands.add_parser("bench", help="scale test with modelled costs (no API key)")
    bench.add_argument("--agents", default="10,50,100,300,1000")
    bench.add_argument("--watch", type=int, metavar="N", help="instead, run N agents once and save the replay")
    bench.add_argument("--output", default="bench-results")
    bench.set_defaults(run=cmd_bench)
    demo.add_argument("--output", default=str(OUTPUT))
    demo.add_argument("--open", action="store_true", help="open the replay in a browser")

    for stream in (sys.stdout, sys.stderr):
        # Windows can't write an emoji to a file or a pipe in its usual encoding.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = parser.parse_args(argv)
    try:
        args.run(args)
    except FileNotFoundError as error:
        sys.exit(f"boomer: {f'there is no file called {error.filename}' if error.filename else error}")
    except (OSError, ValueError) as error:
        sys.exit(f"boomer: {error}")


if __name__ == "__main__":
    main()
