# IBKR-to-Xero

Turns your Interactive Brokers account activity into per-currency CSV files for Xero's
bank-statement import — and proves the cash adds up before it writes anything.

```
*Date,*Amount,Payee,Description,Reference,Cheque Number
2026-06-12,21749.53,Interactive Brokers,-100 ABCD price: 217.5 comm: -0.47,STOCK,
2026-06-19,0,Interactive Brokers,+1 WXYZ 18JUN26 95 C (expired),OPTION,
2026-06-26,31.15,Interactive Brokers,-1 EFGH 16JUL26 130 C price: 0.35 comm: -3.85 (incl. GST),OPTION,
2026-06-15,-60000,Interactive Brokers,Disbursement,,
2026-06-03,-1108.33,Interactive Brokers,AUD Debit Interest for May-2026,,
```

## What it does

- **Fetches from IBKR and exports what is new.** Reports come from IBKR's Flex Web Service
  into an encrypted store on your computer; each month (or week) one click writes everything
  IBKR reported since the last export. Or it converts a single Activity Statement CSV
  downloaded from Client Portal.
- **One file per currency**, each in its own currency: nothing is converted, and
  base-currency summaries are left out.
- **Reconcile or write nothing.** For every currency, *Starting Cash + the transactions =
  Ending Cash* from IBKR's own Cash Report. Anything unexplained — an unknown cash component,
  an unsupported trade type, a residual beyond rounding — rejects the input with a report,
  and no file is written. Wrong output is worse than none.
- **Trades read like trades**, `-100 ABCD price: 217.5 comm: -0.47`, with the instrument
  type in the `Reference` column for Xero's bank rules; stocks, options, futures, bonds,
  forex and corporate actions are supported.
- A desktop app and a command-line tool, for Windows and macOS on Apple silicon.

## Install

Download the installer from the
[latest release](https://github.com/skoulik/IBKR-to-Xero/releases/latest):

| Platform | File |
|---|---|
| Windows 10/11 (64-bit) | `IBKR-to-Xero-Setup-<version>-windows-x64.exe` |
| macOS 14.4 or later, Apple silicon | `IBKR-to-Xero-<version>-macos-arm64.pkg` |

Each bundles its own Python, so nothing else is needed.
[Installing](docs/installing.md) covers the details, uninstalling and installing from source.

## Documentation

- [Installing](docs/installing.md) — the installers, uninstalling, where your data is kept,
  and installing from source.
- [Fetching from IBKR](docs/fetching.md) — the token and query to set up at IBKR, the first
  run, the monthly round, and reconciling with Xero.
- [Converting a statement](docs/converting-a-statement.md) — one Activity Statement CSV at a
  time, in the app or on the command line.
- [What the files contain](docs/output.md) — what each kind of transaction becomes, the
  lines the tool adds, and how reconciliation works.

## Development

```sh
pip install -e .[dev,gui]
pytest
```

How it is built is [ARCHITECTURE.md](ARCHITECTURE.md); what is planned is [TODO.md](TODO.md).
Tests that need a real statement look in the gitignored `examples/` and skip without it.

## License

[MIT](LICENSE)
