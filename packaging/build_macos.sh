#!/usr/bin/env bash
# Builds dist/TidalAPO.app and dist/TidalAPO-macos-arm64.zip on an Apple Silicon Mac.
#
# Requirements: macOS 12+ on Apple Silicon, Homebrew (https://brew.sh), Python 3.12 arm64
# (python.org installer or `brew install python@3.12`).
#
#   bash packaging/build_macos.sh            # with tests
#   bash packaging/build_macos.sh --skip-tests
set -euo pipefail
cd "$(dirname "$0")/.."

brew list mpv >/dev/null 2>&1 || brew install mpv
PY="${PYTHON:-python3.12}"
[ -d .venv-build ] || "$PY" -m venv .venv-build
. .venv-build/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-build.txt
if [ "${1:-}" != "--skip-tests" ]; then
  QT_QPA_PLATFORM=offscreen TIDALAPO_REQUIRE_LIBMPV=1 python -m pytest -q
fi
python packaging/make_icon.py --icns
python -m PyInstaller packaging/tidalapo_macos.spec --noconfirm --clean
dist/TidalAPO.app/Contents/MacOS/TidalAPO-cli self-test
rm -f dist/TidalAPO-macos-arm64.zip
ditto -c -k --sequesterRsrc --keepParent dist/TidalAPO.app dist/TidalAPO-macos-arm64.zip
echo "Done: dist/TidalAPO.app (zipped: dist/TidalAPO-macos-arm64.zip)"
