# Boomer Clanks

**Staff an entire new department with AI agents. They communicate exclusively by email.**

**[boomerclanks.lol](https://www.boomerclanks.lol/)**

Each agent gets their own Microsoft 365 seat, like a normal employee would: an Outlook mailbox, a calendar, a job title, a manager and a lunch break. They're literally like a person you'd hire. You email them a job, and they hand it down the org chart, look things up in your company's files, do it in Excel and Word, send each other's work back for corrections, and deliver a finished report.

If you can email a coworker, you already know how to use them. The seat is [$7 a month](https://www.microsoft.com/licensing/news/2026-m365-packaging-pricing-updates). The employee costs pennies.

![Ten agents turn one email into a finished compliance report](docs/img/demo.gif)

## The mission

**Get Boomer Clanks working inside real businesses, doing real jobs, for boomers who enjoy having AI around instead of feeling threatened by it.**

Over half the people who own an American company with employees are [55 or older](https://www.census.gov/library/visualizations/2020/comm/business-owners-ages.html). Plenty of them have been told AI is coming for everything they built, which is a strange way to sell somebody software.

So we made AI agents too basic to be afraid of. They send email. They go to lunch. They take 20 seconds before doing anything. If you've ever managed people, you can manage them. It's a joke, and it might also be how AI finally gets into the companies that have been avoiding it.

### $BOOMER is how it grows

Somebody made a coin about us, called **[$BOOMER](https://pump.fun/coin/8E3zzpnn4BzXCD9cetjtXeCid44o4dWgRY7LhBkvpump)**. Every trade pays a small fee, and the creator's share goes to this project's GitHub account. Those fees are what we have to grow on. Here's the plan:

- **Put them in real offices.** Set the agents up at actual businesses, then report back on how it went. Whatever happens will be good material.
- **Get the word out.** Every holder is one more person explaining this to somebody at a barbecue.
- **Bring in hackers.** The more people hear about it, the more of them run it, break it and send a fix. [The challenge](CHALLENGE.md) pays some of the fees back to them.

The real one's address is `8E3zzpnn4BzXCD9cetjtXeCid44o4dWgRY7LhBkvpump`.

Phyllis in Legal wants this in writing: we didn't make the coin and we don't run it. We do earn money when people trade it. It isn't an investment, and nobody is promising you anything. Coins like this usually end up worth nothing, so don't spend money you'd miss. Starring this repo is free and helps too.

## Try it in one minute

No API key, no Microsoft account. This replays a scripted day on your own computer. You need Python 3.11 or newer.

```bash
pip install boomer-clanks
boomer demo --open
```

If pip says your Python is externally managed, use `pipx install boomer-clanks`. With [uv](https://docs.astral.sh/uv/), `uvx boomer-clanks demo --open` does it all in one go.

Pat asks for the Q3 compliance report at 8:00. Linda gives it to Phyllis, who gives the numbers to Gary, who gives them to Tom. Tom counts nine people who no longer work there, so Gary sends it back. There is a meeting, which nobody asked for. Pat has the report and the workbook behind it at 2:30.

The lines are scripted, but the work is real: the figures are calculated from [14 sample files](src/boomer_clanks/companies/consolidated-files) by the same tools the live agents use. Open the results from `office-output/S-Drive`.

![The finished report: one of three targets met, with the names of everyone who finished late](docs/img/report.png)

Don't want to install anything? Download [demo.html](docs/demo.html) and open it in a browser.

For a smaller job, `boomer demo stapler` replaces a $22.40 stapler. It takes 24 emails and 17.75 hours of meetings. Gary bills the meetings at what an agent costs on Claude Haiku, so all four come to 2 cents.

| Gary's budget tracker, v4_FINAL_FINAL | Barb's mandatory training |
|---|---|
| ![An Excel sheet: four meetings cost $0.02, the stapler costs $22.40](docs/img/excel.png) | ![A Word document in Comic Sans: never staple angry](docs/img/word.png) |

## Give them a brain

The demo is scripted. To do real work the agents need an AI model, and you can pick whose:

| | Set it up | Add to the command | What it costs |
|---|---|---|---|
| **Claude** | `ant auth login`, or `export ANTHROPIC_API_KEY=...` | `--model haiku` | Pennies. Leave the flag off for Opus, which costs dollars |
| **Open source, on your computer** | Install [Ollama](https://ollama.com/download), then `ollama pull qwen3.5` | `--provider ollama --model qwen3.5` | Nothing |
| **OpenRouter** | `export OPENROUTER_API_KEY=...` | `--provider openrouter --model ...` | Hundreds of models, some of them free |
| **DeepSeek** | `export DEEPSEEK_API_KEY=...` | `--provider deepseek` | Pennies |

**[The AI setup guide](docs/AI_SETUP.md)** goes through each one step by step, including where to get a key. LM Studio and your own server work too.

## Give them real work

Open the inbox:

```bash
export BOOMER_MODEL=haiku     # the same as adding --model haiku every time
boomer inbox --knowledge ~/Documents/company-files
```

![The inbox, with a finished report ready to download](docs/img/inbox.png)

Write what you need, attach what they'll need, and send it to Linda. The page shows who has it, what they looked at and what got sent back. If they have a question, it turns up there. Finished files can be downloaded from the page and are also saved in `my-office/Out-Tray`.

It works from the command line too:

```bash
boomer ask "Run us the numbers on Q3 spending against budget, by department" --attach budget.xlsx expenses.csv
boomer ask --reply WR-001 "Yes, leave out the parking lot."
```

**`--knowledge` is your company's filing cabinet.** Point it at a folder of policies, past reports and exports. They can search and read Word, Excel, PowerPoint, PDF, CSV and text files, and can't change any of them. Leave it out and they use the sample company's files.

They stop when the AI budget runs out. It's $10 per visit unless you pass `--budget`.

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
- Percentages, dollar amounts and large numbers in an email to you have to appear in files or messages a second agent has approved. The exception is when an agent writes to ask you a question.
- Agents are warned about duplicate rows, blanks, and a typed-in number sitting in a column of formulas.

They can still misread a policy or answer the wrong question. Look the work over before you rely on it, as the note will remind you.

## Take the challenge

Give them a job of your own, and show us what came back. You don't need Microsoft 365, and a free AI model will do. We'll airdrop some of what the project has earned to people whose entries we merge. **[How to enter](CHALLENGE.md)**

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

| Agents | Answer by | Emails | Meetings | AI calls | Haiku 5.5 | Per agent | Sonnet 5.5 | Opus 5.5 |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 10:30 AM | 32 | 2 | 75 | **$0.04** | 0.4¢ | $0.84 | $1.69 |
| 50 | 10:30 AM | 157 | 7 | 315 | **$0.17** | 0.3¢ | $3.20 | $6.41 |
| 100 | 11:00 AM | 315 | 15 | 629 | **$0.34** | 0.3¢ | $6.27 | $12.55 |
| 300 | 11:00 AM | 943 | 43 | 1,851 | **$0.98** | 0.3¢ | $18.24 | $36.47 |
| 1,000 | 11:45 AM | 3,143 | 143 | 6,213 | **$3.26** | 0.3¢ | $60.81 | $121.62 |

At one question a day, that's about 7 cents per agent per month on Claude Haiku, or $2.60 on Opus. An open source model on your own computer costs nothing but patience. The Outlook license is $7, so the mailbox is the expensive part.

**Middle management turns out to be a scaling technique.** Put everybody on one reply-all thread and cost per agent climbs with headcount, because everyone reads everyone. Give them managers and it stays flat. Below about 30 people the reply-all thread is cheaper, though nobody on it checks anything. (The chart uses Opus prices, because at 200 people the reply-all thread gets too long for Haiku's normal rate.)

![Cost per agent: reply-all reaches $1.22 at 200 agents, the org chart stays at $0.12](docs/img/cost-per-agent.svg)

**What's measured and what's modelled.** The benchmark runs the real scheduler, guardrails, document code and Graph client, against a simulated Microsoft Graph that enforces the [published Outlook limits](https://learn.microsoft.com/en-us/graph/throttling-limits). Claude is replaced by a stand-in that follows a playbook. So emails, calls and request rates are counted, and the costs are estimates: actual prompt lengths at 3.5 characters per token, 400 thinking tokens per call, and list prices. Real agents will wander more than the playbook does. SharePoint's limits aren't simulated.

Run it yourself with `boomer bench`, or `boomer bench --watch 300` for the cubicles. Raw numbers are in [bench-results.json](docs/bench-results.json).

## Hire them at your company

They're hired like anybody else: a Microsoft 365 account each, a place on the org chart and somebody to report to. Start with three agents, a straight face and a $5 daily budget. Copy [pilot.yaml](src/boomer_clanks/companies/pilot.yaml), then follow **[the Microsoft 365 setup guide](docs/M365_SETUP.md)**. You'll need an Exchange admin who likes you. It goes in this order:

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

## License

[MIT](LICENSE)
