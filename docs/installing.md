# Installing

## The installers

Download the installer for your platform from the
[latest release](https://github.com/skoulik/IBKR-to-Xero/releases/latest):

| Platform | File |
|---|---|
| Windows 10/11 (64-bit) | `IBKR-to-Xero-Setup-<version>-windows-x64.exe` |
| macOS 14.4 or later, Apple silicon | `IBKR-to-Xero-<version>-macos-arm64.pkg` |

Each one bundles its own Python and installs the desktop app with the `ibkr2xero`
command-line tool beside it. Intel Macs are not supported by the installer; install from
source there instead (below).

**Windows.** The installer is not code-signed, so SmartScreen says "Windows protected your
PC" on first run: click **More info**, then **Run anyway**. It installs for you alone and asks
for no administrator rights; choose "Install for all users" on its first page for a
machine-wide install. Its options are a Start-menu shortcut, a desktop shortcut, and adding
the program folder to `PATH` so that a terminal finds `ibkr2xero`.

**macOS.** The package is signed and notarised by Apple, so it opens without a warning. It
installs `IBKR to Xero.app` into Applications; its *Command-line tool* option links
`/usr/local/bin/ibkr2xero` to the tool inside the app.

## Where your data is kept

| What | Windows | macOS |
|---|---|---|
| The store: fetched reports, accounts, what was exported | `%LOCALAPPDATA%\IBKR to Xero` | `~/Library/Application Support/IBKR to Xero` |
| The remembered password, if you ticked *Remember* | Credential Manager, `IBKR to Xero — store <id>` | the login keychain, the same name |
| Exports | `Documents\IBKR to Xero` | `~/Documents/IBKR to Xero` |

The store is encrypted with a key only its password opens: see
[the store and its password](fetching.md#the-store-and-its-password). A statement converted on
its own writes only where you tell it to.

## Uninstalling

On Windows, use **Settings → Apps** as usual. macOS packages carry no uninstaller — Apple
provides no mechanism for one — so remove the files directly:

```sh
sudo rm -rf "/Applications/IBKR to Xero.app"
sudo rm -f /usr/local/bin/ibkr2xero
sudo pkgutil --forget com.skoulik.ibkr-to-xero.gui
sudo pkgutil --forget com.skoulik.ibkr-to-xero.cli
```

Dragging the app to the Trash removes the command-line tool as well, leaving its link in
`/usr/local/bin` pointing at nothing. The `pkgutil --forget` lines only clear the receipt
database.

Uninstalling leaves your data where the table above says, so that a reinstall carries on
where you were. To remove it too, delete the store's folder and the remembered password —
which deletes the fetched reports and the record of what was exported — and your exports, if
you no longer want them.

## From source

Requires Python 3.12 or later. The dependencies (`cryptography`, `keyring`, `duckdb`, and
PySide6 for the app) are installed by pip; on Windows x64 and Apple silicon, DuckDB is this
project's own build, downloaded from its
[`duckdb-2.0.0-httpfs`](https://github.com/skoulik/IBKR-to-Xero/releases/tag/duckdb-2.0.0-httpfs)
release.

```sh
git clone https://github.com/skoulik/IBKR-to-Xero.git
cd IBKR-to-Xero
pip install -e .[gui]
ibkr2xero --help       # the command-line tool
ibkr2xero-gui          # the desktop app
```

Leave out `[gui]` for the command-line tool alone.
