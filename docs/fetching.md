# Fetching from IBKR

The app fetches your account's activity from IBKR's Flex Web Service into an encrypted store
on your computer. From there, *Export* writes the CSVs for Xero — everything IBKR reported
since the last export — whenever a month (or a week) has closed. Fetching and exporting are
separate: a fetch only adds to the store, and an export only reads it.

## What you need from IBKR

Two things from [Client Portal](https://www.interactivebrokers.com/sso/Login): a token, which
lets the app fetch reports and nothing else, and a Flex query, which says what the reports
contain.

### The token

**Settings → Account Reports → Flex Web Service**: enable it, click *Generate New Token*,
choose how long it lasts (up to a year), and copy the number. Generating a new token
invalidates the old one; the app's *Account → Replace the Flex token…* takes the new one.

### The query

**Performance & Reports → Flex Queries → Activity Flex Query (+)**. IBKR's *Configure with AI*
is the quickest start: ask it for the sections below, then edit the query it makes and, in
each section's pop-up, click **Select All** — the AI picks only a few columns.

| Section | Also tick |
|---|---|
| Account Information | |
| Cash Report | the currency breakout |
| Trades | Orders |
| Transaction Fees | Summary |
| Corporate Actions | Detail |
| Cash Transactions | Detail |
| Transfers | Transfer |
| GST Details | |
| Statement of Funds | the currency breakout |

In the query's general settings, choose **Format: XML**, **Date Format: yyyyMMdd**,
**Time Format: HHmmss** and **Date/Time Separator: ; (semi-colon)**. The period does not
matter: the app asks for the dates it wants. Save, and note the **Query ID**.

If anything is missing, the first fetch says which section, column or option to add. One
query should cover one account: reports of several accounts are not supported yet.

## The first run

1. Open the app and click the **+** tab. Give the account a name, paste the token, and enter
   the query ID. The first account also creates the store: choose its password. Tick
   **Remember on this computer** if you would rather not type it at each launch — and keep
   the password safe anyway, since another computer will still ask for it.
2. Click **Add and fetch**. The first fetch takes the last 365 days, and IBKR can take
   several minutes to make a year's report; the status bar says what it is waiting for. For
   an account younger than a year, the app asks when its history starts.
3. **What Xero already has.** For each currency, enter the last date your Xero bank account
   already holds — *One date for all* fills them in together — or tick *Nothing in Xero yet*
   and choose where exporting should start. Exporting will start the day after. Xero's
   balance on that date is optional but recommended: the app checks it against IBKR's cash
   and shows any difference, with the transactions either side of the date. If a date is
   further back than 365 days, the app fetches back to it.

## Each month

An account's tab shows what is stored and what can be exported:

- **Fetch** — *Stored locally*, *Available at IBKR*, *Last fetched*. IBKR closes each day
  overnight, New York time; the app knows which days it may have closed.
- **Export** — *Frequency*, *Exported* (the last date exported), and *Next*, the next period
  and when IBKR will have closed it.

When a month has ended:

1. Click **Fetch**. It asks IBKR for everything it has closed since the stored data ends.
2. Click **Export**. For each currency with activity, it writes `<account> <CCY>.csv` and a
   report, `ibkr2xero_report.txt`, into `Documents/IBKR to Xero/<account>/<today> <from> to
   <to>/`; *Open folder* opens it.
3. Import each CSV into its Xero bank account with Xero's *Import a statement*.

The arrow beside *Export* lists earlier periods, to export one again, and a **Custom range…**.
Exporting a range again asks first, since importing it twice would put its lines into Xero
twice. *Account → Exports* chooses monthly, weekly, or flexible — everything fetched, without
periods.

**An export covers what IBKR reported in its range, not what is dated in it.** IBKR sometimes
reports a transaction days or months after its own date — a withholding-tax correction, say.
Such a line lands in the next export, dated by its own date, so nothing is missed or exported
twice. The export's report lists the lines either side of the range's ends.

## Reconciling with Xero

Below the boxes, **IBKR's cash at the end of** a day you pick shows each currency's cash
then, to compare with your Xero bank account's balance on the same day. When the two differ,
the lines listed under it — dated on one side of that day and reported on the other — are
usually why.

## When IBKR changes what was fetched

IBKR occasionally revises a closed day. The arrow beside *Fetch* has **Re-fetch a range…**: it
fetches those stored days again and shows what changed — lines added, removed or changed —
for you to *Keep* or *Discard*. Lines that were already exported are marked, to correct in
Xero by hand. If a fetch finds the stored data no longer joins IBKR's, it offers a re-fetch.

## The store and its password

Everything fetched is kept in the store, encrypted with a key that only its password opens
([where it is](installing.md#where-your-data-is-kept)). *Remember on this computer* keeps that
key in Windows Credential Manager or the macOS login keychain; the cog menu at the top right
turns it on or off and changes the password.

A forgotten password cannot be recovered. **Start over…** in the cog menu sets the store aside,
renamed with *(password forgotten \<date\>)*, and makes a new, empty one; nothing is deleted,
and the old password still opens the old store. The *Account* menu renames an account,
replaces its token or query ID, sets its GST rate, and removes it.

## From the command line

The same store, from a terminal. Questions — the password, the token, the dates in Xero — are
asked there; run without a terminal, a command that needs to ask stops and says so.

| Command | Does |
|---|---|
| `ibkr2xero account add NAME QUERY_ID` | adds an account, asking for its token; the first one creates the store |
| `ibkr2xero fetch` | fetches what IBKR has closed since the stored data ends |
| `ibkr2xero export` | exports what was reported since the last export; `--from`, `--to`, `-o DIR`, `-s` to skip zero amounts |
| `ibkr2xero balance --date DATE` | IBKR's cash at the end of a day, and the lines either side |
| `ibkr2xero refetch --from DATE --to DATE` | fetches stored days again and shows what changed |
| `ibkr2xero status` | what is stored, exported and next |
| `ibkr2xero account list` · `rename` · `remove` · `token` · `query` · `gst` · `granularity` | manages accounts |
| `ibkr2xero password` · `--remember` · `--forget` | changes the password, or what this computer remembers |
| `ibkr2xero start-over` | sets the store aside for a new one |

`-a NAME` picks the account when there is more than one, and `--store DIR` uses another
store's folder. `ibkr2xero COMMAND --help` says more about each.
