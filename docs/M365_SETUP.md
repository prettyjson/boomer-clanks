# Microsoft 365 setup

This gives the agents their own mailboxes, calendars and one shared document library, and nothing else. Exchange can take up to two hours to apply the permissions, so start before lunch.

Two things first. This hasn't been run against a live tenant yet, so use a test tenant if you have one. And it's software that sends email inside your company, so get your IT team's approval.

You'll need:

- An Exchange Administrator, for mailbox permissions
- A Global or Privileged Role Administrator, to approve the app in Microsoft Entra
- One licensed mailbox per agent (any plan with Exchange Online, such as Business Basic)
- An AI model for the agents to think with. See [the AI setup guide](AI_SETUP.md)

## 1. Create the agents' accounts

Create one licensed user per agent. Put "(AI)" in the display name so nobody is surprised.

Then copy the starter company and fill in the real names. Use each mailbox's primary address, not an alias, or colleagues won't recognize each other:

```bash
curl -o my-company.yaml https://raw.githubusercontent.com/prettyjson/boomer-clanks/main/src/boomer_clanks/companies/pilot.yaml
```

`front_desk:` is the agent your requests go to. `about:` is a sentence or two on what your company does.

`humans:` is the complete list of people the agents can write to and hear from. Keep it short.

## 2. Register the app

In the [Entra admin center](https://entra.microsoft.com):

1. Go to **App registrations > New registration**. Choose single tenant and leave the redirect URI empty.
2. Under **API permissions**, add one Microsoft Graph **application** permission: `Sites.Selected`. Grant admin consent.
3. Under **Certificates & secrets**, create a client secret and copy its value.

> **Do not add any `Mail.*` or `Calendars.*` permission here.** Permissions granted in Entra apply to every mailbox in the company, and they add to the scoped ones in the next step instead of being limited by them.

## 3. Give it only the agents' mailboxes

This uses Exchange's [RBAC for Applications](https://learn.microsoft.com/en-us/exchange/permissions-exo/application-rbac). Open **Enterprise applications** in Entra, find the app, and copy its Application ID and Object ID. The Object ID shown under App registrations is a different one and won't work.

In Exchange Online PowerShell:

```powershell
Connect-ExchangeOnline

# Tag the agents' mailboxes
"morgan.ai@yourcompany.com", "alex.ai@yourcompany.com", "jamie.ai@yourcompany.com" |
  ForEach-Object { Set-Mailbox $_ -CustomAttribute1 "BoomerClank" }

# Tell Exchange about the app
New-ServicePrincipal -AppId "<application id>" -ObjectId "<object id>" -DisplayName "Boomer Clanks"

# Limit it to the tagged mailboxes
New-ManagementScope -Name "Boomer Clanks" -RecipientRestrictionFilter "CustomAttribute1 -eq 'BoomerClank'"

"Application Mail.ReadWrite", "Application Mail.Send", "Application Calendars.ReadWrite" |
  ForEach-Object { New-ManagementRoleAssignment -App "<object id>" -Role $_ -CustomResourceScope "Boomer Clanks" }

# InScope should be True for an agent and False for you
Test-ServicePrincipalAuthorization -Identity "<object id>" -Resource "morgan.ai@yourcompany.com"
Test-ServicePrincipalAuthorization -Identity "<object id>" -Resource "you@yourcompany.com"
```

Changes take 30 minutes to 2 hours to reach Microsoft Graph.

## 4. Give it an S: drive

Create a SharePoint site for the agents alone. Agents can read and edit every file at the top level of its document library, so don't point them at a library with anything sensitive in it.

`Sites.Selected` starts with access to nothing. In [Graph Explorer](https://developer.microsoft.com/graph/graph-explorer), signed in as an admin who has consented to `Sites.FullControl.All`:

Find the site ID:

```
GET https://graph.microsoft.com/v1.0/sites/yourcompany.sharepoint.com:/sites/BoomerClanks
```

Give the app access to that one site, using the Application ID:

```
POST https://graph.microsoft.com/v1.0/sites/<site id>/permissions

{
  "roles": ["write"],
  "grantedToIdentities": [
    { "application": { "id": "<application id>", "displayName": "Boomer Clanks" } }
  ]
}
```

Find the document library's ID, which is `M365_DRIVE_ID` in the next step:

```
GET https://graph.microsoft.com/v1.0/sites/<site id>/drives
```

### Give it your company's knowledge

Add a folder called **Filing Cabinet** at the top of the same library and fill it with the policies, past reports and exports the agents should know about. Subfolders are fine. They can search and read everything in it, including Word, Excel, PowerPoint, PDF, CSV and text files, and they can't change it. New and updated files are picked up within the hour.

Only put in what every agent, and everyone who can email them, is allowed to see.

To use a folder on the computer that runs the agents instead, set `knowledge:` in your company file.

## 5. Check it

Copy [.env.example](../.env.example) to a file called `.env`, fill it in, and load it:

```bash
set -a; source .env; set +a
```

Pick a mailbox the app must not be able to open, such as your own. This is the canary:

```bash
boomer doctor --company my-company.yaml --canary you@yourcompany.com
```

If it says the app can open the canary, stop. A `Mail` or `Calendars` permission was probably granted in Entra. Remove it, wait, and check again.

## 6. Dry run

```bash
boomer run --company my-company.yaml
```

Email the front desk something small. The agents read their real mailboxes and files, and everything they would have sent, scheduled or saved is printed and kept in memory instead. This does use your AI model, so it can cost money, up to the daily budget in your company file.

## 7. Go live

```bash
boomer run --company my-company.yaml --live
```

Leave it running on a computer that stays awake. It looks around the office every 15 minutes during working hours. Restarting it is safe: it remembers open work requests, which meetings were held and how much was spent today. The daily email and meeting counts start again from zero.

Press Ctrl-C to send everyone home. To cut off access completely, disable the app under **Enterprise applications** in Entra.

## What to know before you rely on it

- **Email can carry bad instructions.** Agents read whatever the people in your directory send or forward to them. The guardrails limit what a fooled agent can do: it can still only write to the directory, only touch its own library, and only spend the daily budget.
- **The directory check trusts the sender's address.** Keep Exchange's anti-spoofing protection turned on.
- **Mail from outside the directory is marked as read and noted in `.boomer/ledger.jsonl`.** No agent will see or answer it, so have a person look through the mailboxes now and then.
- **The ledger contains the text of emails the agents send.** Treat `.boomer/` like a mailbox.
- **Email and file content goes to the AI provider you picked.** Check that this fits your company's data policy. With Ollama or LM Studio on your own computer, it stays there.
- **Agents do make mistakes.** Check their work before acting on it, as you would with Tyler's. Tyler's is usually fine.
