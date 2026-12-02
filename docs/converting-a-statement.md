# Converting a statement

For a one-off — a period before you started fetching, another account — the tool converts a
single Activity Statement downloaded from Client Portal. A Flex report saved as XML converts
the same way.

## Getting the statement

In the IB Client Portal, download an Activity Statement in **CSV** format:

1. Open **Performance & Reports → Statements**:

   ![Performance & Reports menu with Statements highlighted](../resources/Step_01.jpg)

2. Under **Default Statements**, run the **Activity Statement**:

   ![Default Statements list with the Activity Statement Run button highlighted](../resources/Step_02.jpg)

3. Pick the period (e.g. a custom date range) and click **Download CSV**:

   ![Activity Statement dialog with Custom Date Range and Download CSV highlighted](../resources/Step_03_csv.jpg)

## In the app

The **Convert a statement** tab: drop the statement onto it (or right-click → **Open…**),
choose the options — skip zero-amount transactions, accept unattributed GST, save the report,
the output folder — and click **Convert**. On success the report is shown with links to each
CSV and the saved report; on rejection the same area shows why, and *"No output files were
written."*

## On the command line

```sh
ibkr2xero statement.csv           # writes into statement/ next to the file
ibkr2xero statement.csv -o out/   # or into a chosen folder
```

```
account U1234567, period 2026-06-01 to 2026-06-30
  out\AUD.csv: 5 transactions, cash -12345.67 -> -23456.78
  out\USD.csv: 157 transactions, cash -5432.10 -> 8765.43
    note: synthetic MTM row for Cash Settling MTM: 2575
    note: synthetic ROUNDING row: -0.07
```

On a reconciliation failure nothing is written and the exit code is 2:

```
error: input rejected: cash does not reconcile (1 problem(s)):
  - AUD: section 'Interest' transactions sum to -1108.34 but Cash Report says -1108.33 (off by -0.01)
no output files were written.
```

| Option | Does |
|---|---|
| `-o DIR` | writes into `DIR` instead of a folder named after the statement |
| `-f`, `--force-overwrite` | overwrites existing files; without it, the run writes nothing if any exists |
| `-s`, `--skip-zero-transactions` | leaves out zero-amount lines such as option expiries; Xero discards them on import anyway |
| `-r NAME`, `--report-name NAME` | names the saved report (default `ibkr2xero_report.txt`) |
| `--no-save-report` | prints the report without saving it |
| `--accept-unattributed-gst` | accepts GST that cannot be verified on specific fee rows as one lump-sum line — see [GST](output.md#the-lines-the-tool-adds) |

The report counts as an output file: it is covered by the overwrite check, and nothing is
saved when the input is rejected.
