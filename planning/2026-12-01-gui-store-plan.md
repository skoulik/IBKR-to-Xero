# Exports independent of fetching, then the GUI — plan

*Drafted 2026-12-01 with Sergei. This is step 6 of the build order in
[2026-11-11-flex-store-plan.md](2026-11-11-flex-store-plan.md): the desktop window over the
operations step 5 built ([2026-11-21-store-cli-plan.md](2026-11-21-store-cli-plan.md)), then a
release. Planning the window showed that where an export may cut depended on how the data had
been fetched ([found below](#found-first-run)), and that tracking what Xero holds line by line
made exports hard to repeat. Sergei's answers are [D70](#d70) and [D73](#d73): an export reads
only the database, and the tool remembers only how far it has exported. They are built first,
as step 6a; the window is step 6b. Decided: D70–D74, nothing left open. As each part is built
its items join [ARCHITECTURE.md](../ARCHITECTURE.md), from AD-139.*

## Decided

- <a id="d70"></a>**D70 — Fetching and exporting are independent** *(Sergei, 2026-12-01;
  revises [D3](2026-11-11-flex-store-plan.md#d3) for the store)*. A fetch only adds reports to
  the database, however often it runs. An export only reads the database, and cuts wherever
  the account's granularity says ([D72](#d72)). Nothing stored depends on where fetch periods
  fall:
  - **MTM is dated.** The Statement of Funds itemises it ([found below](#found-sof-mtm)): one
    line per contract per day from its `Position MTM` rows, keyed by IB account, contract and
    date, and a futures trade's trade-day part (its row's amount less commission and tax), keyed
    by its trade. A fetch checks that per period they sum to the Cash Report's
    `cashSettlingMtm`, as today's single line is checked. An export sums them
    ([D74](#d74)).
  - **ROUNDING belongs to the export** ([D73](#d73) says how it is worked out). The store keeps
    every line's exact amount.
  - **GST has no period-end line.** Flex itemises GST
    ([D19](2026-11-11-flex-store-plan.md#d19)), so a remainder that no row explains rejects the
    fetch.
  - **The Statement of Funds becomes a required section** of a report kept in the store, and
    the validator ([D16](2026-11-11-flex-store-plan.md#d16)) names it. A one-shot conversion,
    of an Activity Statement or of a Flex file, keeps its per-statement lines: there the
    statement is the export.

  *Why:* the first run's double count ([found below](#found-first-run)) and granularity both
  came from lines made per stored period. With none left, fetching never shows in what Xero
  receives. *Declined:* splitting fetch requests at chunk boundaries and at Xero dates. That
  fixes both, but it ties every fetch to the export setting, and a change of setting would mean
  fetching again.
- <a id="d71"></a>**D71 — *Fetch* and *Export*, both split buttons** *(Sergei, 2026-12-01)*.
  An account tab has two actions, since fetching and exporting are independent (D70). Each is a
  button with a menu on its arrow (Qt's `QToolButton` in `MenuButtonPopup` mode): a click does
  the routine thing, and the arrow holds the rest.
  - ***Export*.** A click exports from the day after the last exported date ([D73](#d73)) to the
    end of the newest period available at the account's granularity ([D72](#d72)); two months
    behind, that is both months in one set of files. The menu lists the available periods,
    newest first, so that they can be sent one at a time. A period ending on or before the last
    exported date is labelled *exported*, and choosing it asks first, since importing it again
    would put its lines into Xero twice. Last comes *Custom range…*: a dialog with two dates,
    prefilled with what a click would export. Under *flexible*, a click exports up to the last
    day fetched, and the menu holds only *Custom range…*. A long list of periods folds older
    years into submenus.
  - ***Fetch*.** A click catches up. The menu holds *Re-fetch a range…*: a dialog with two
    dates, then the change list with *Keep* and *Discard*
    ([D66](2026-11-21-store-cli-plan.md#d66)). A fetch refused because the cash does not join
    ([D5](2026-11-11-flex-store-plan.md#d5)) offers that dialog, its dates around the break.

  *Why the corrections are in the GUI:* a refused fetch blocks the account until it is
  re-fetched, and the users who need the GUI never meet the CLI
  ([D15](2026-11-11-flex-store-plan.md#d15)). *Declined:* a third button, *Fetch and export*,
  which would save one click a month; corrections in a menu of their own on the tab.
- <a id="d72"></a>**D72 — Export granularity: monthly, weekly or flexible; monthly by default**
  *(Sergei, 2026-12-01)*. An account setting, shown in the add-account dialog and on the tab,
  and changeable at any time. It defines the periods D71's menu lists. Monthly and weekly
  export whole periods, each available once the store reaches its last day; weeks run Monday to
  Sunday. Flexible exports whatever has been fetched. The CLI follows the setting: `export`
  exports what a click would, and `--from` and `--to` give a custom range. *Why monthly:* month
  ends are where a bookkeeper checks Xero against IBKR, and they match IBKR's monthly statements
  and the BAS months. *Declined:* fortnightly. A true fortnight needs a start date of its own
  and drifts across month ends, and whoever wants one can choose weekly. Also declined: flexible
  as the default, and no default (a forced choice in an already long first run).
- <a id="d73"></a>**D73 — Exports cover report dates, and only the last exported date is kept**
  *(Sergei, 2026-12-01; revises [D10](2026-11-11-flex-store-plan.md#d10) and
  [D12](2026-11-11-flex-store-plan.md#d12), supersedes
  [D67](2026-11-21-store-cli-plan.md#d67))*.
  - **An export is a range of report dates:** every line reported in it, each CSV row dated by
    its own date ([D5](2026-11-11-flex-store-plan.md#d5)). The same range always gives the same
    files, so exporting a range again needs no special case. A backdated transaction is
    reported after the last export, whatever its own date, so it lands in the next one: a
    reported period never changes (I1). The periods of D71's menu are report-date periods.
  - **The tool remembers, per currency, the last report date exported**, in `ledger.enc`. The
    first run's Xero dates ([D12](2026-11-11-flex-store-plan.md#d12)) set it, and they are the
    per-currency dates `ledger.enc` already holds. An export moves it to the export's end when
    the export starts no later than the day after it. An export starting later leaves it, and
    says so, since moving it would skip the days between silently.
  - **Nothing asks whether a file was imported into Xero.** There are no pending or confirmed
    files, no `confirm` command, and no `exports.db`. The one record that could not be rebuilt
    ([D6](2026-11-11-flex-store-plan.md#d6)) is now a date per currency.
  - **`ROUNDING`**, per currency, is the change in IBKR's cash across the export, rounded at
    both ends, less the rounded rows. A day's cash is the stored Starting Cash plus every line
    reported by then. Xero's balance then equals IBKR's cash to the cent at every export's end,
    and a repeated export reproduces the same line.
  - **A balance at a chosen date**, from the database alone, so that the user can reconcile by
    hand. Per currency: IBKR's cash at the end of that day, and the lines whose own date and
    report date fall on either side of it. Xero goes by transaction date, so those lines are
    what Xero's figure may differ by. The account tab shows the balances at the end of the
    stored data, with a date field to choose another day; the CLI's is `ibkr2xero balance
    [--date DATE]`.
  - **The first run also asks for Xero's balance on each currency's last date** — recommended,
    and optional (Sergei). Given, it is checked against the database's cash on that date once
    `fetch_back` has reached it. A difference is shown with the lines either side of the date,
    and the user can correct the answer or continue.
  - **A re-fetch's change list** marks the lines reported on or before the last exported date
    as exported ([D66](2026-11-21-store-cli-plan.md#d66)).
  - **An export's folder** is named for when it was made and the range it covers:
    `<date made> <from> to <to>` under the account's folder
    ([D68](2026-11-21-store-cli-plan.md#d68)).

  *Why:* tracking what Xero holds line by line made a re-export and a custom range special
  cases. Direct access to Xero (M5) will read its balance and last date itself; until then, the
  balance at a date gives the user what to reconcile against. Report dates are what make one
  date per currency enough. *Declined:* D10's record of exported lines, pending until confirmed;
  and a last exported date by own date, which would skip backdated transactions silently.
- <a id="d74"></a>**D74 — MTM is one line per currency per export** *(Sergei, 2026-12-01)*. The
  store keeps MTM per contract per day (D70); an export writes the sum of those in its range as
  one line per currency, dated at the export's end, described and tagged as today
  ([D29](2026-11-14-earlier-decisions.md#d29)). *Why:* each line in a Xero bank account is
  reconciled by hand, and per contract per day was about a hundred lines over the last
  financial year; the balance at a date stays exact, since it reads the daily lines.
  *Declined:* the stored lines as they are, and one line per currency per day.

## Step 6a — the store's exports, as D70 and D73 have them

- **`flex.py`:** the Statement of Funds read into the model as dated MTM entries. Its required
  attributes join the validator's table.
- **`reconcile.py`:** reports bound for the store reconcile with MTM itemised. The MTM entries
  must sum to the component, and no `MTM`, `ROUNDING` or `GST` line is made; a GST remainder
  rejects. It is a parameter, so the one-shot path is unchanged.
- **`database.py`:** `line` keeps the exact amount; MTM lines are added; the parser version and
  schema are raised, which rebuilds `data.db` from the originals
  ([D6](2026-11-11-flex-store-plan.md#d6)). Lines selected by report date; the cash at a day;
  the lines either side of a day. `exports.db` and its record are removed. No store holding real
  data exists yet, only the test stores, so nothing needs migrating.
- **`operations.py`:** `export(start, end)` over report dates, with the MTM summed (D74) and
  `ROUNDING`, moving the last exported dates; the periods available at the granularity; `balance(day)`; `status` with the
  last exported dates. `pending`, `resolve` and `reexport` are removed.
- **`store.py`:** the granularity in `ledger.enc`, beside the GST rate; the per-currency dates
  become the last exported dates, with Xero's balance on them when given.
- **The CLI:** `export [--from DATE] [--to DATE]`, `balance [--date DATE]`, `account gst NAME
  RATE` ([D57](2026-11-11-flex-store-plan.md#d57)) and `account granularity NAME
  monthly|weekly|flexible`; the first run's questions add the optional balance. `confirm` and
  `export --again` are removed.
- **ARCHITECTURE.md:** the items of the export record, the export, the confirmation, the
  re-export, the export folder and the commands (AD-116, AD-124 to AD-126, AD-130, AD-133,
  AD-136, AD-137) change in the document first, as 6a's opening commit, before the code.
- **Tests:** synthetic reports with Statement of Funds rows; a backdated line reported after an
  export lands in the next; an export repeated gives the same files; the rounding holds across
  a run of exports; the balance at a day, and the lines either side of it. On the real reports,
  when present: the first-run check that found the bug becomes a test, and its first export
  must carry exactly June's MTM; the year's lines must equal the months' lines.

## The window

Tabs: one per account, in the store's order, then *Convert a statement*, then a `+` that adds
an account. A menu at the tab bar's corner holds what belongs to the whole store: change the
password, remember or forget it on this computer, start over, and *About*.

- **With no store**, only *Convert a statement* and `+` show, and the window opens on the
  conversion: until someone adds an account, the window is today's.
- **With a store**, it opens on the first account. It remembers nothing between launches
  ([D45](2026-11-14-earlier-decisions.md#d45) holds for the whole window).
- **The password**, when this computer does not remember the key: the account tabs show a
  password field in place of their content until it is typed, once per launch. The conversion
  tab never needs it.

The layout is signed off from the window itself, built and run, not from a sketch.

Earlier plans fixed these for the window, and this plan builds them without reopening them:

- **A tab per account, and a tab converting a downloaded statement as today**
  ([D15](2026-11-11-flex-store-plan.md#d15), Sergei's first sketch). Today's window
  ([AD-061](../ARCHITECTURE.md#ad-061)) becomes that tab unchanged, still one-shot and
  stateless ([D45](2026-11-14-earlier-decisions.md#d45)).
- **Adding or editing an account has fields for its Flex token and query ID**, written straight
  into the encrypted store, the token never shown again in full
  ([D15](2026-11-11-flex-store-plan.md#d15), [D9](2026-11-11-flex-store-plan.md#d9)).
- **The password has a *Remember on this computer* box**, with D9's warning beside it
  ([D9](2026-11-11-flex-store-plan.md#d9), [D59](2026-11-14-store-modules-plan.md#d59)).
- **The first run asks per currency for the last date already in Xero**, with one answer for
  all, or "nothing in Xero yet" with a start date ([D12](2026-11-11-flex-store-plan.md#d12),
  [D13](2026-11-11-flex-store-plan.md#d13)); D73 adds the optional balance.
- **The window rereads before each action and holds nothing between them**
  ([D21](2026-11-11-flex-store-plan.md#d21)). A busy account says only that another window or
  command is working on it ([D60](2026-11-14-store-modules-plan.md#d60)).
- **Removing an account deletes it, after a confirmation**
  ([D61](2026-11-14-store-modules-plan.md#d61)). **Starting over sets the old store aside**
  ([D62](2026-11-14-store-modules-plan.md#d62)). **Changing the password does not ask for the
  current one** ([D63](2026-11-14-store-modules-plan.md#d63)).
- **The GST rate becomes editable** as an account setting, 10% by default
  ([D57](2026-11-11-flex-store-plan.md#d57): "until the GUI can edit it, it stays 10%").
- **Operations never ask** (step 5). Every question is a dialog shown between two operations,
  never inside one.

## An account tab

- **Status**, from `status()`: the IB account and its base currency; the stored range, and when
  IBKR last generated a report; per currency, the last date exported; the granularity, and the
  next period with the day it becomes available.
- **Balances** at the end of the stored data, per currency, with a date field to choose another
  day and the lines either side of it ([D73](#d73)).
- **The actions:** *Fetch* and *Export*, each with its menu ([D71](#d71)).
- **The account's settings** in a menu on the tab: rename, replace the token, change the query
  ID, the GST rate, the granularity, remove.
- **Results** in one area, as the conversion tab's Done page shows them: the export's report
  verbatim in monospace, links to each CSV and the report, *Open folder*. A refusal goes in the
  same area in red, with what was not kept or not written, the CLI's closing line for that
  command.

## The first run

`+` asks for the account's name, the query ID, the token (masked) and the granularity, monthly
preset; when there is no store yet, also a new password, typed twice, and the *Remember* box.
Then:

1. **A fetch of the last 365 days.** IBKR takes eight to twenty minutes to generate a year
   (I1), and its progress is shown as it arrives. If IBKR refuses because the account is younger
   than a year, the tab asks for a start date and fetches from there.
2. **The Xero dates.** A dialog lists each currency with a date field or *Nothing in Xero yet*
   (with an optional start date), and has a field that sets one date for all. Beside each date,
   Xero's balance on it, marked recommended and left blank if the user prefers.
3. **`fetch_back`** to the earliest date. A currency first seen there is asked about the same
   way.
4. **The balances given are checked** against the database, as D73 has it.

The tab then shows its status, ready to export.

## Running an operation

- **Off the UI thread**, on a worker, as the conversion is ([AD-006](../ARCHITECTURE.md#ad-006)).
- **One at a time per window.** While one runs, every tab's actions are disabled, and the tabs
  can still be viewed. Two accounts fetching at once would be possible, since the locks are per
  account, but the only long fetch is a first run's.
- **The questions sit between operations, on the UI thread.** A re-fetch, for instance:
  `refetch` (worker), then the change list with *Keep* and *Discard*, then `keep` (worker).
- **Progress:** IBKR's progress lines and the time elapsed, under an indeterminate bar.
- **Closing the window during a fetch** asks first. Closing abandons the fetch: a report is kept
  only once it has been checked, and the lock dies with the process
  ([D21](2026-11-11-flex-store-plan.md#d21)). Any other operation takes seconds, and closing
  waits for it to finish.

## Modules

`gui.py` is 470 lines with only the conversion in it. It becomes a package,
`ibkr_to_xero/gui/`:

| Module | What it holds |
|---|---|
| `window.py` | The tabs, the store menu, the password field |
| `convert_page.py` | Today's window as a tab, moved unchanged |
| `account_page.py` | An account tab |
| `dialogs.py` | Adding an account, the Xero dates and balances, the two range dialogs, a re-fetch's change list, the password, the confirmations |
| `worker.py` | One worker, for an engine run or an operation |

`ibkr_to_xero.gui:main` stays the entry point, for `ibkr2xero-gui` and for
`packaging/entrypoints/gui.py`. The texts both front ends show (D9's warning, D61's, D73's on
exporting a range again) move to one module that both import, so the two never word a thing
differently.

## Tests of the window

- **`tests/test_gui_store.py`**, with pytest-qt, skipped without PySide6 as
  `tests/test_gui.py` is. Each flow runs on a temporary store with the fake Flex client of
  `tests/test_operations.py`, and a test seam answers the dialogs. The flows: the first run with
  its dates and balances, fetch, export by a click, from the period menu and by a custom range,
  an exported period asked about first, a re-fetch kept and discarded, a refused fetch offering
  the re-fetch, the balance at a date, a busy account, a wrong password, adding, renaming and
  removing an account, starting over.
- **The conversion tab's test**, unchanged.
- **The live checks, by hand, on Sergei's query:** a first run into a new store, a month's
  catch-up and export, an import into Xero, and the balance checked against Xero's. After
  them, `examples/flex-prototype/` is deleted (`TODO.md`).

## Then the release

- **README:** fetching from IBKR — making the token and the query (IBKR's pages, and the AI
  configurator's *Select All* in each section, the Statement of Funds included), the first run,
  the monthly round, reconciling with the balance at a date, and the CLI's commands.
- **The GUI and the CLI in one folder**
  ([D56](2026-11-14-earlier-decisions.md#d56); AD-069, AD-076, AD-077, which the code does not
  realise yet).
- **`keyring` checked in the frozen builds** on both platforms: `ibkr2xero password
  --remember`, then `status` without a password being asked, and the window's *Remember* box
  likewise.
- **v0.3.0:** a draft release ([D47](2026-11-14-earlier-decisions.md#d47)) checked on both
  platforms, then published.

## Found while planning

- <a id="found-first-run"></a>**A first run double-counted the synthetic lines of the part
  already in Xero** (step 5, checked 2026-12-01 on the real reports in `examples/flex/`; fixed
  by D70). The first fetch stores 365 days as one period. When a currency's Xero date fell
  inside that period, the first export still carried the whole period's synthetic lines, since
  they were dated at its end. In the check, a fetch of 2025-07-01 to 2026-06-30 with every Xero
  date at 2026-05-31 exported one USD `MTM` line for the whole year. June alone carries a
  different amount, so the July-to-May part, which Xero already held, would have been imported
  a second time. The `ROUNDING` lines were wrong the same way, by cents. `_straddling`'s list of
  lines to check missed them, because their own date and their report date were both the
  period's end.
- <a id="found-sof-mtm"></a>**The Statement of Funds dates every part of Cash Settling MTM**
  (checked 2026-12-01 on the same reports). The section is in Sergei's query but unused so far
  (I2). Its `Position MTM` rows with activity code `ADJ` carry the daily variation, one row
  per contract per day, unique by contract and date; their `transactionID` is not unique. A
  futures trade's own row carries the trade-day part, as its `amount` less `tradeCommission`
  and `tradeTax`, and names its `tradeID`. In June the daily rows sum exactly to the Cash
  Report's `cashSettlingMtm`, and June has no futures trades. Over the financial year, the
  daily rows plus the trade-day parts of its six futures trades sum exactly to it as well.
