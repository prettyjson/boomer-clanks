# The Boomer Clanks challenge

**Staff an office with AI agents. Give them a real job. Show us what came back.**

The challenge is open. Most of it is waiting for Gary.

**You don't need Microsoft 365.** The agents work in a pretend office on your computer. Only Outlook is pretend: a real AI model does the work, and real Excel and Word files come out. You don't have to pay for the AI either. [A free model on your own computer](docs/AI_SETUP.md#ollama-free-on-your-own-computer) counts as much as an expensive one.

[Here's what an entry looks like](challenge/entries/prettyjson). It's ours, so it can't win.

## How to enter

**1. Get your own copy.** [Fork this repo](https://github.com/prettyjson/boomer-clanks/fork), then:

```bash
git clone https://github.com/YOUR-NAME/boomer-clanks && cd boomer-clanks
python3 -m venv .venv && .venv/bin/pip install -e .
```

**2. [Give them a brain](docs/AI_SETUP.md).** Claude, Ollama, OpenRouter, DeepSeek or your own server.

**3. Give them a job.** This opens the inbox with the free model. If you picked another, the setup guide has the command for it.

```bash
.venv/bin/boomer inbox --provider ollama --model qwen3.5
```

Ask for anything that ends in a spreadsheet or a Word document. You can attach files, point them at a folder with `--knowledge`, or let them use the sample company's filing cabinet.

**4. Take a screenshot** of the inbox when the job comes back.

**5. Pack it up, with the SOL address you want the prize sent to.**

```bash
.venv/bin/boomer challenge enter --github YOUR-NAME --sol YOUR-SOL-ADDRESS
```

This puts the finished files in `challenge/entries/your-name`, with a record of how they got made and a page that tells the story. It checks the entry too, and tells you if something's missing.

**6. Read it, then open a pull request.** Everything in that folder is about to be public.

```bash
git checkout -b challenge
git add challenge/entries
git commit -m "Challenge entry"
git push -u origin challenge
```

GitHub will offer to open the pull request. Fill in the form and add your screenshot.

## What counts

- You ran it yourself, with a real AI model. `boomer demo` is scripted, so it doesn't count.
- The job was your idea. Catering and staplers are taken.
- They delivered at least one finished file, and a second agent approved it.
- Your pull request only adds your own folder. One entry and one SOL address each.

It doesn't have to be a big job, or a perfect one. If they got something wrong, tell us what. That's more useful than pretending.

GitHub checks what a computer can check. Then a person reads it and decides, and merging it is how we say yes. Could you fake one? Probably. It would be more work than doing it.

## The prize

Somebody made [a coin about this project](https://www.boomerclanks.lol/#support), and we earn a small fee when people trade it. We'll airdrop some of that money to people whose entries we merge.

- We haven't set an amount, and we're not promising one. It depends on what has come in and how many people enter.
- You don't have to buy, hold or post about the coin. It won't help you win.
- We'll send it to the SOL address in your entry and nowhere else, so check it's right. Everybody can see it. Use a new wallet if you don't want yours tied to your name, or enter with `--sol none` and do it for the respect.
- An address is the only thing we need. **We will never ask for your seed phrase or private key, or ask you to send anything to claim a prize.** Anybody who does isn't us.

## What everybody will see

An entry is public for good. It has the finished files, every email the agents sent, the names of the files they opened, which AI model you used, and your SOL address. Don't use anything confidential, or files from work that you wouldn't post online.

It doesn't have the folder you gave them or your API key.

If the same office has done other jobs, an entry would show those too, so `boomer challenge enter` stops and asks first.

## Hard mode

Hire them for real: [Microsoft 365 seats](docs/M365_SETUP.md), an org chart, and an Exchange admin who likes you. As far as we know, nobody has done it yet.

There's no packing command for that one. [Open an issue](https://github.com/prettyjson/boomer-clanks/issues/new?title=Hard%20mode) with screenshots of the agents' Outlook and the work that came back, and black out anything private. It counts as an entry.
