#!/usr/bin/env bash
# Implements: AD-069, AD-070, AD-076
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "Usage: $0 VERSION" >&2
  exit 2
fi

VERSION="$1"
BUILD_ROOT="build/release/macos"
DIST_ROOT="$BUILD_ROOT/dist"
STAGE_ROOT="$BUILD_ROOT/stage"
SCRIPTS_ROOT="$BUILD_ROOT/scripts"
PACKAGES_ROOT="$BUILD_ROOT/packages"
RESOURCES_ROOT="$BUILD_ROOT/resources"
RELEASE_ROOT="release"
BUNDLE_ID="com.skoulik.ibkr-to-xero"
APP="$DIST_ROOT/IBKR to Xero.app"
# Signing is optional, so a local build works without the identities. When
# MACOS_APP_IDENTITY / MACOS_INSTALLER_IDENTITY name identities (by SHA-1: the
# signing keychain holds several certificates with the same common name) in an
# unlocked keychain on the search list, the app is signed with the hardened
# runtime - the spec reads MACOS_APP_IDENTITY - and the product package with
# the Installer identity, ready for notarisation. MACOS_KEYCHAIN, if set, is
# passed to productbuild.
APP_IDENTITY="${MACOS_APP_IDENTITY:-}"
INSTALLER_IDENTITY="${MACOS_INSTALLER_IDENTITY:-}"
KEYCHAIN="${MACOS_KEYCHAIN:-}"
PRODUCT_SIGN=()
if [[ -n "$INSTALLER_IDENTITY" ]]; then
  PRODUCT_SIGN=(--sign "$INSTALLER_IDENTITY" --timestamp)
  if [[ -n "$KEYCHAIN" ]]; then
    PRODUCT_SIGN+=(--keychain "$KEYCHAIN")
  fi
fi
# Apple silicon only: Intel Macs are not supported, and PyInstaller builds for
# the architecture it runs on (PySide6 has no universal2 wheels).
if [[ "$(uname -m)" != "arm64" ]]; then
  echo "Build on Apple silicon: Intel Macs are not supported (this is $(uname -m))." >&2
  exit 1
fi
ARCH="arm64"

# The spec reads the version from the installed package; the package's name
# must say the same.
INSTALLED=$(python -c "from importlib.metadata import version; print(version('ibkr-to-xero'))")
if [[ "$INSTALLED" != "$VERSION" ]]; then
  echo "Asked to build $VERSION, but the installed ibkr-to-xero is $INSTALLED. Reinstall it." >&2
  exit 1
fi

rm -rf "$BUILD_ROOT"
mkdir -p \
  "$DIST_ROOT" \
  "$STAGE_ROOT/Applications" \
  "$SCRIPTS_ROOT" \
  "$PACKAGES_ROOT" \
  "$RESOURCES_ROOT" \
  "$RELEASE_ROOT"

# One app, both programs in Contents/MacOS over one runtime:
# packaging/ibkr-to-xero.spec.
python -m PyInstaller --noconfirm --clean \
  --workpath "$BUILD_ROOT/work" \
  --distpath "$DIST_ROOT" \
  packaging/ibkr-to-xero.spec

# The CLI beside the GUI makes PyInstaller mark the app background-only unless
# the spec overrides it, and nothing else would show it: the app would merely
# open behind other windows, with no Dock icon.
if [[ "$(plutil -extract LSBackgroundOnly raw -o - "$APP/Contents/Info.plist")" != "false" ]]; then
  echo "The app is marked background-only: check LSBackgroundOnly in the spec." >&2
  exit 1
fi

if [[ -n "$APP_IDENTITY" ]]; then
  codesign --verify --deep --strict --verbose=2 "$APP"
fi

# ditto, not cp -R: it keeps the bundle's symlinks and extended attributes
# exactly as signed.
ditto "$APP" "$STAGE_ROOT/Applications/IBKR to Xero.app"
cp packaging/macos/cli-postinstall "$SCRIPTS_ROOT/postinstall"
chmod 755 "$SCRIPTS_ROOT/postinstall"
cp LICENSE "$RESOURCES_ROOT/LICENSE"

# Bundles are relocatable by default: if a previous copy of the app has been
# moved out of /Applications, the installer would silently update it there
# instead - and the CLI's link would point at nothing. Pin the install location.
pkgbuild --analyze --root "$STAGE_ROOT" "$BUILD_ROOT/gui-component.plist"
/usr/libexec/PlistBuddy -c "Set :0:BundleIsRelocatable false" "$BUILD_ROOT/gui-component.plist"

# Component packages become the choices in the macOS Installer's Customize
# screen. The final product package remains a single download.
pkgbuild \
  --root "$STAGE_ROOT" \
  --component-plist "$BUILD_ROOT/gui-component.plist" \
  --identifier "$BUNDLE_ID.gui" \
  --version "$VERSION" \
  --install-location / \
  "$PACKAGES_ROOT/IBKR-to-Xero-GUI.pkg"

# The CLI is the app's own: this package installs no file, only the link to it.
pkgbuild \
  --nopayload \
  --scripts "$SCRIPTS_ROOT" \
  --identifier "$BUNDLE_ID.cli" \
  --version "$VERSION" \
  "$PACKAGES_ROOT/IBKR-to-Xero-CLI.pkg"

PRODUCT="$RELEASE_ROOT/IBKR-to-Xero-$VERSION-macos-$ARCH.pkg"
productbuild \
  --distribution packaging/macos/distribution.xml \
  --package-path "$PACKAGES_ROOT" \
  --resources "$RESOURCES_ROOT" \
  ${PRODUCT_SIGN[@]+"${PRODUCT_SIGN[@]}"} \
  "$PRODUCT"

if [[ -n "$INSTALLER_IDENTITY" ]]; then
  pkgutil --check-signature "$PRODUCT"
fi
