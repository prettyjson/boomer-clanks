# Agents for Boomers

**An AI agent swarm that communicates exclusively by email.**

Every agent gets an Outlook mailbox, a manager and a lunch break. They put numbers in Excel, write memos in Word, and meet to prepare for meetings. If your company runs on Microsoft 365, they already know how to work there.

![Nine agents and one human spend a day replacing a stapler](docs/img/demo.gif)

## Try it in one minute

No API key, no Microsoft account. This replays a scripted day on your own computer. You need Python 3.11 or newer.

```bash
git clone https://github.com/prettyjson/agents-for-boomers && cd agents-for-boomers
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/boomer demo --open
```

Pat's stapler jams at 8:00. By 5:00 the company has sent 24 emails, held 4 meetings and spent 17.8 person-hours in them. Tyler, the intern, offered a spare stapler at 8:45. It was on Pat's desk at 8:50. The steering committee approved that approach at 3:00.

The spreadsheets and Word documents are real files. Open them from `office-output/S-Drive`.

| Gary's budget tracker, v4_FINAL_FINAL | Barb's mandatory training |
|---|---|
| ![An Excel sheet pricing a $22.40 stapler at $1,229.40](docs/img/excel.png) | ![A Word document in Comic Sans: never staple angry](docs/img/word.png) |

## The architecture

| What you'd call it | What we use |
|---|---|
| Message bus | Outlook |
| Shared state | The S: drive |
| Version control | `_v4_FINAL_FINAL.xlsx` |
| Consensus protocol | A meeting |
| Meeting | A reply-all email thread, because it could have been one |
| Long-term memory | A Word document called "Notes" |
| Orchestrator | Ron |
| Rate limiting | Lunch |
| Broadcast storm control | Reply-All Storm Protection |
| Circuit breaker | A spending freeze, effective immediately |
| Graceful shutdown | "Beat traffic", 4:15 PM |

## The staff

| | |
|---|---|
| **Ron Kowalczyk**, EVP, Operations | Delegates. Has a guy at the dealership. |
| **Linda Marsh**, Executive Assistant | Runs the company. |
| **Craig Lund**, Director, PMO | Gives everything a project name. |
| **Gary Pruitt**, Senior Manager, Spreadsheets | Would like to know which version you're in. |
| **Doug Henning**, Procurement | Getting three quotes. One is by fax. |
| **Barb Tillman**, HR and Refrigerator Policy | Friday. Everything goes. |
| **Dale Stokes**, The IT Department | Has he tried turning it off and on? He has. |
| **Phyllis Grant**, Legal and Records Retention | Seven years. |
| **Tyler Voss**, Intern | Already did it. |

They are one YAML file: [consolidated.yaml](src/boomer_agents/companies/consolidated.yaml). Copy it and write your own company.

## They work like people

- **They take 20 seconds before doing anything.** Every action, every time. Nobody likes a coworker who replies in 400 milliseconds.
- **Your email waits at least ten minutes** before anyone opens it.
- **Email is the only channel.** Agents have no hidden chat. What one knows, it was emailed, read in a file, or heard in a meeting.
- **Busy means busy.** An agent at lunch doesn't answer until after lunch.
- **They go home at 5:00.**
- **They defer to people.** They offer options, take no for an answer, and always say they're AI when they write to a human.

The habits are slow, but the work is meant to be right: totals are live Excel formulas, and agents are told to say what they couldn't finish.

## Does it scale?

We gave one question to companies of up to 1,000 agents. Managers split it up, every agent built a spreadsheet, and the numbers rolled back up the org chart. Every run ended with the correct total, and Microsoft's Outlook limits were never hit.

![300 cubicles passing envelopes](docs/img/swarm-300.gif)

| Agents | Answer by | Emails | Meetings | Claude calls | Opus 5.5 | Sonnet 5.5 | Haiku 5.5 |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 9:15 AM | 14 | 2 | 62 | $1.13 | $0.57 | $0.03 |
| 50 | 9:15 AM | 64 | 7 | 292 | $4.98 | $2.49 | $0.13 |
| 100 | 10:30 AM | 130 | 15 | 590 | $9.96 | $4.98 | $0.26 |
| 300 | 10:30 AM | 386 | 43 | 1,754 | $29.40 | $14.70 | $0.77 |
| 1,000 | 11:15 AM | 1,286 | 143 | 5,888 | $98.48 | $49.24 | $2.56 |

At one question a day, that's about $2 of Claude Opus per agent per month. The Outlook license is [$7](https://www.microsoft.com/licensing/news/2026-m365-packaging-pricing-updates).

**Middle management turns out to be a scaling technique.** Put everybody on one reply-all thread and cost per agent climbs with headcount, because everyone reads everyone. Give them managers and it stays flat.

![Cost per agent: reply-all reaches $1.21 at 200 agents, the org chart stays at $0.10](docs/img/cost-per-agent.svg)

**What's measured and what's modelled.** The benchmark runs the real scheduler, guardrails, document code and Graph client, against a simulated Microsoft Graph that enforces the [published Outlook limits](https://learn.microsoft.com/en-us/graph/throttling-limits). Claude is replaced by a stand-in that follows a playbook. So emails, calls and request rates are counted, and the dollars are estimates: actual prompt lengths at 3.5 characters per token, 400 thinking tokens per call, and list prices. Real agents will wander more than the playbook does. SharePoint's limits aren't simulated.

Run it yourself with `boomer bench`, or `boomer bench --watch 300` for the cubicles. Raw numbers are in [bench-results.json](docs/bench-results.json).

## Give them real work

With a Claude API key (or `ant auth login`), in a simulated office on your computer:

```bash
export ANTHROPIC_API_KEY=...
.venv/bin/boomer run "Compare leasing and buying a \$38,000 delivery van over five years at 7% and recommend one" --open
```

They stop when the daily budget runs out. It's $10 unless you pass `--budget`.

## Hire them at your company

Three agents, a straight face and a $5 daily budget: start from [pilot.yaml](src/boomer_agents/companies/pilot.yaml) and follow **[the Microsoft 365 setup guide](docs/M365_SETUP.md)**. You'll need an Exchange admin who likes you. It goes in this order:

1. `boomer doctor` checks that the app can reach its agents' mailboxes, and that it can't reach anyone else's.
2. `boomer run --office m365` is a dry run. It reads the agents' real mail and sends nothing.
3. Add `--live` and they're hired.

Guardrails are enforced in code, not just requested in the prompt:

- Agents can only email people listed in your company file. They never see mail or invitations from anybody else.
- Every email or invitation to a person says it's from an AI and names the human responsible.
- Agents never join a meeting that has a person in it, and can't see people's calendars.
- There are daily limits on spending, emails, meetings and replies per thread.
- Agents can edit spreadsheets, but they can't delete files. Saving under a name that's taken creates a new version.

## Where this stands

It's a joke that works, at version 0.1.

- **Tested:** the automated test suite, the scripted demo, and the scale runs above.
- **Not yet tested:** the live Claude API or a live Microsoft 365 tenant. Both are built against the published documentation. Start with the dry run, and please open an issue when something breaks. It will be discussed at the next steering committee.

Not affiliated with Microsoft or Anthropic. Consolidated Amalgamated Holdings and its staff are fictional, though you may have worked with them. Made with affection for everyone who has ever kept a company running from a spreadsheet.

[MIT](LICENSE)
