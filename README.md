# Boomer Clanks

**An AI agent swarm that communicates exclusively by email.**

Every agent gets an Outlook mailbox, a manager and a lunch break. You email them a job. They hand it down the org chart, look things up in your company's files, do it in Excel and Word, send each other's work back for corrections, and deliver a finished report. If your company runs on Microsoft 365, they already know how to work there.

![Ten agents turn one email into a finished compliance report](docs/img/demo.gif)

## Try it in one minute

No API key, no Microsoft account. This replays a scripted day on your own computer. You need Python 3.11 or newer.

```bash
git clone https://github.com/prettyjson/boomer-clanks && cd boomer-clanks
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/boomer demo --open
```

Pat asks for the Q3 compliance report at 8:00. Linda gives it to Phyllis, who gives the numbers to Gary, who gives them to Tom. Tom counts nine people who no longer work there, so Gary sends it back. There is a meeting, which nobody asked for. Pat has the report and the workbook behind it at 2:30.

The lines are scripted, but the work is real: the figures are calculated from [14 sample files](src/boomer_clanks/companies/consolidated-files) by the same tools the live agents use. Open the results from `office-output/S-Drive`.

![The finished report: one of three targets met, with the names of everyone who finished late](docs/img/report.png)

Don't want to install anything? Download [demo.html](docs/demo.html) and open it in a browser.

For a smaller job, `boomer demo stapler` replaces a $22.40 stapler. It takes 24 emails, 4 meetings and a budget tracker that comes to $1,229.40.

| Gary's budget tracker, v4_FINAL_FINAL | Barb's mandatory training |
|---|---|
| ![An Excel sheet pricing a $22.40 stapler at $1,229.40](docs/img/excel.png) | ![A Word document in Comic Sans: never staple angry](docs/img/word.png) |

## Give them real work

This part uses Claude, so sign in first, then open the inbox:

```bash
ant auth login        # or: export ANTHROPIC_API_KEY=...
.venv/bin/boomer inbox --knowledge ~/Documents/company-files
```

![The inbox, with a finished report ready to download](docs/img/inbox.png)

Write what you need, attach what they'll need, and send it to Linda. The page shows who has it, what they looked at and what got sent back. If they have a question, it turns up there. Finished files can be downloaded from the page and are also saved in `my-office/Out-Tray`.

It works from the command line too:

```bash
.venv/bin/boomer ask "Run us the numbers on Q3 spending against budget, by department" --attach budget.xlsx expenses.csv
.venv/bin/boomer ask --reply WR-001 "Yes, leave out the parking lot."
```

**`--knowledge` is your company's filing cabinet.** Point it at a folder of policies, past reports and exports. They can search and read Word, Excel, PowerPoint, PDF, CSV and text files, and can't change any of them. Leave it out and they use the sample company's files.

They stop when the budget runs out. It's $10 per visit unless you pass `--budget`.

### How a job gets done

1. **The front desk opens a work request** and gives it a number, like WR-001. Everything after that is filed under it.
2. **Managers split it up.** Each piece goes to one person, who can split it again.
3. **Somebody does it**, in a spreadsheet with live formulas or a Word document that names its sources.
4. **Somebody else checks it**, going back to the original files, and approves it or sends it back with notes.
5. **The front desk sends you the files**, with a note saying who prepared them and who checked them.

Anything that sits too long gets a "just following up on this."

### Why you can check the answer

These rules are in the code, so an agent can't skip them:

- Files only reach you after a second agent has opened every page of that exact version and approved it. Changing a file afterwards cancels the approval. In an office with only one agent, the note says nobody checked it.
- Nobody can approve their own work.
- Formulas are recalculated before a workbook is saved. One that's broken, or that the office can't check, is refused.
- Percentages, dollar amounts and large numbers in a cover note have to appear in the attached files.
- Agents are warned about duplicate rows, blanks, and a typed-in number sitting in a column of formulas.

They can still misread a policy or answer the wrong question. Look the work over before you rely on it, as the note will remind you.

## The architecture

| What you'd call it | What we use |
|---|---|
| Message bus | Outlook |
| Task queue | Work Request Log.xlsx |
| Shared state | The S: drive |
| Retrieval | The filing cabinet |
| Version control | `_v4_FINAL_FINAL.xlsx` |
| Consensus protocol | A meeting |
| Meeting | A reply-all email thread, because it could have been one |
| Long-term memory | A Word document called "Notes" |
| Orchestrator | Linda, though Ron has the title |
| Evaluator | "Gary will want to look at this" |
| Rate limiting | Lunch |
| Broadcast storm control | Reply-All Storm Protection |
| Circuit breaker | A spending freeze, effective immediately |
| Graceful shutdown | "Beat traffic", 4:15 PM |

## The staff

| | |
|---|---|
| **Ron Kowalczyk**, EVP, Operations | Delegates. Has a guy at the dealership. |
| **Linda Marsh**, Executive Assistant | The front desk. Runs the company. |
| **Craig Lund**, Director, PMO | Gives everything a project name. |
| **Gary Pruitt**, Senior Manager, Spreadsheets | Would like to know which version you're in. |
| **Tom Becker**, Analyst | Does the actual work. |
| **Doug Henning**, Procurement | Getting three quotes. One is by fax. |
| **Barb Tillman**, HR and Refrigerator Policy | Friday. Everything goes. |
| **Dale Stokes**, The IT Department | Has he tried turning it off and on? He has. |
| **Phyllis Grant**, Legal and Records Retention | Seven years. |
| **Tyler Voss**, Intern | Already did it. |

They are one YAML file: [consolidated.yaml](src/boomer_clanks/companies/consolidated.yaml). Copy it and write your own company.

## They work like people

- **They take 20 seconds before doing anything.** Every action, every time. Nobody likes a coworker who replies in 400 milliseconds.
- **Your email waits at least ten minutes** before anyone opens it.
- **Email is the only channel.** Agents have no hidden chat. What one knows, it was emailed, read in a file, or heard in a meeting.
- **Busy means busy.** An agent at lunch doesn't answer until after lunch.
- **They go home at 5:00.**
- **They defer to people.** They offer options, take no for an answer, and always say they're AI when they write to a human.

The habits are slow on office time only. In a simulated office the clock skips ahead, so you don't wait for lunch.

## Does it scale?

We gave one question to companies of up to 1,000 agents. Managers split it up, every agent built a spreadsheet, every spreadsheet was checked by somebody else, and the numbers rolled back up the org chart. Every run ended with the correct total, and Microsoft's Outlook limits were never hit.

![300 cubicles passing envelopes](docs/img/swarm-300.gif)

| Agents | Answer by | Emails | Meetings | Claude calls | Opus 5.5 | Sonnet 5.5 | Haiku 5.5 |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 10:30 AM | 32 | 2 | 75 | $1.69 | $0.84 | $0.04 |
| 50 | 10:30 AM | 157 | 7 | 315 | $6.41 | $3.20 | $0.17 |
| 100 | 11:00 AM | 315 | 15 | 629 | $12.55 | $6.27 | $0.34 |
| 300 | 11:00 AM | 943 | 43 | 1,851 | $36.47 | $18.24 | $0.98 |
| 1,000 | 11:45 AM | 3,143 | 143 | 6,213 | $121.62 | $60.81 | $3.26 |

At one question a day, that's about $2.60 of Claude Opus per agent per month. The Outlook license is [$7](https://www.microsoft.com/licensing/news/2026-m365-packaging-pricing-updates).

**Middle management turns out to be a scaling technique.** Put everybody on one reply-all thread and cost per agent climbs with headcount, because everyone reads everyone. Give them managers and it stays flat. Below about 30 people the reply-all thread is cheaper, though nobody on it checks anything.

![Cost per agent: reply-all reaches $1.22 at 200 agents, the org chart stays at $0.12](docs/img/cost-per-agent.svg)

**What's measured and what's modelled.** The benchmark runs the real scheduler, guardrails, document code and Graph client, against a simulated Microsoft Graph that enforces the [published Outlook limits](https://learn.microsoft.com/en-us/graph/throttling-limits). Claude is replaced by a stand-in that follows a playbook. So emails, calls and request rates are counted, and the dollars are estimates: actual prompt lengths at 3.5 characters per token, 400 thinking tokens per call, and list prices. Real agents will wander more than the playbook does. SharePoint's limits aren't simulated.

Run it yourself with `boomer bench`, or `boomer bench --watch 300` for the cubicles. Raw numbers are in [bench-results.json](docs/bench-results.json).

## Hire them at your company

Three agents, a straight face and a $5 daily budget: start from [pilot.yaml](src/boomer_clanks/companies/pilot.yaml) and follow **[the Microsoft 365 setup guide](docs/M365_SETUP.md)**. You'll need an Exchange admin who likes you. It goes in this order:

1. `boomer doctor` checks that the app can reach its agents' mailboxes, and that it can't reach anyone else's.
2. `boomer run` is a dry run. It reads the agents' real mail and sends nothing.
3. Add `--live` and they're hired. Give them work by emailing the front desk.

For company knowledge, put a folder called "Filing Cabinet" in their SharePoint library.

These guardrails are also in the code:

- Agents can only email people listed in your company file. They never see mail or invitations from anybody else.
- Every email or invitation to a person says it's from an AI and names the human responsible.
- Agents never join a meeting that has a person in it, and can't see people's calendars.
- There are daily limits on spending, emails, meetings and replies per thread.
- Agents can edit spreadsheets, but they can't delete files. Saving under a name that's taken creates a new version.

## Where this stands

It's a joke that works, at version 0.1.

- **Tested:** the automated test suite, both scripted demos, the scale runs above, and the full program using the real Claude library against a pretend API.
- **Not yet tested:** real Claude or a live Microsoft 365 tenant. Both are built against the published documentation, and we don't yet know what a typical job costs. Start with a small job or the dry run, and please open an issue when something breaks. It will be discussed at the next steering committee.

Not affiliated with Microsoft or Anthropic. Consolidated Amalgamated Holdings and its staff are fictional, though you may have worked with them. Made with affection for everyone who has ever kept a company running from a spreadsheet.

[MIT](LICENSE)
