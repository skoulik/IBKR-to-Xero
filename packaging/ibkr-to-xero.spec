# PyInstaller spec for the installed program, on Windows and macOS alike.
# Implements: AD-069, AD-074 (D56)
#
# One folder, two programs over one shared _internal: the windowed GUI, "IBKR to Xero", and the
# console CLI, "ibkr2xero"; on macOS both in "IBKR to Xero.app/Contents/MacOS". The installer
# unpacks it once. The onefile CLI it replaces unpacked more than 50 MB into a temporary folder
# on every run, which antivirus took for a dropper's.
#
# Built by packaging/windows/build-installer.ps1 and packaging/macos/build-package.sh. On macOS,
# MACOS_APP_IDENTITY, a SHA-1, signs every binary with the hardened runtime: PyInstaller takes
# it from the executables to the folder and the bundle.

import os
import re
import sys
from importlib.metadata import version as installed_version
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

ROOT = Path(SPECPATH).parent
NAME = "IBKR to Xero"
CLI = "ibkr2xero"
# pyproject.toml's, through the installed package, which copy_metadata needs anyway.
VERSION = installed_version("ibkr-to-xero")
IDENTITY = os.environ.get("MACOS_APP_IDENTITY") or None
ICON = str(ROOT / "assets" / ("ibkr-to-xero.icns" if sys.platform == "darwin" else "ibkr-to-xero.ico"))

# The package's metadata, which --version and the window's title read, and its data, the
# window's icon among it. Given once: both programs share the folder.
DATAS = copy_metadata("ibkr-to-xero") + collect_data_files("ibkr_to_xero")

# DuckDB's optional imports, for its DataFrame, Arrow and notebook interop, which the program
# never uses. A clean build environment has none of them, but where they are installed they
# pull in gigabytes: pandas and pyarrow bring numpy, scipy, torch and on (4.1 GB, 2026-12-02).
EXCLUDES = ["IPython", "pandas", "polars", "pyarrow"]


def analysis(script, datas):
    return Analysis([str(ROOT / "packaging" / "entrypoints" / script)], datas=datas,
                    excludes=EXCLUDES)


def version_info(internal_name, file_name):
    """The Windows file properties; None elsewhere."""
    if sys.platform != "win32":
        return None
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct,
        VSVersionInfo)

    # Four numbers and no pre-release suffix: 1.2.3-rc1 is 1.2.3.0 here, while the strings
    # keep the full version.
    numbers = tuple(int(n) for n in re.match(r"(\d+)\.(\d+)\.(\d+)", VERSION).groups()) + (0,)
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[
            StringFileInfo([StringTable("040904B0", [
                StringStruct("CompanyName", "Sergei Kulik"),
                StringStruct("FileDescription", "IBKR to Xero"),
                StringStruct("FileVersion", VERSION),
                StringStruct("InternalName", internal_name),
                StringStruct("LegalCopyright", "MIT License"),
                StringStruct("OriginalFilename", file_name),
                StringStruct("ProductName", "IBKR to Xero"),
                StringStruct("ProductVersion", VERSION),
            ])]),
            VarFileInfo([VarStruct("Translation", [1033, 1200])]),
        ],
    )


gui = analysis("gui.py", DATAS)
cli = analysis("cli.py", [])

# No UPX: antivirus deletes compressed DLLs.
gui_exe = EXE(PYZ(gui.pure), gui.scripts, [], exclude_binaries=True, name=NAME, console=False,
              upx=False, icon=ICON, version=version_info(NAME, f"{NAME}.exe"),
              codesign_identity=IDENTITY)
cli_exe = EXE(PYZ(cli.pure), cli.scripts, [], exclude_binaries=True, name=CLI, console=True,
              upx=False, icon=ICON, version=version_info(CLI, f"{CLI}.exe"),
              codesign_identity=IDENTITY)

# The GUI first: a bundle's main program is the first executable in it.
coll = COLLECT(gui_exe, gui.binaries, gui.datas, cli_exe, cli.binaries, cli.datas,
               name=NAME, upx=False)

if sys.platform == "darwin":
    # LSBackgroundOnly False: the bundle takes "console" from the last executable, the CLI's,
    # and a console program makes PyInstaller mark the whole app background-only - no Dock
    # icon, no menu bar, never brought to the front.
    app = BUNDLE(coll, name=f"{NAME}.app", icon=ICON, version=VERSION,
                 bundle_identifier="com.skoulik.ibkr-to-xero",
                 info_plist={"CFBundleVersion": VERSION, "LSBackgroundOnly": False})
