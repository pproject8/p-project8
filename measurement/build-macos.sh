#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ "$(uname -s)" != Darwin ]]; then
  echo "macOS에서 빌드하세요." >&2
  exit 1
fi
python3 -m venv .desktop-build-env
.desktop-build-env/bin/python -m pip install pyinstaller==6.22.3
.desktop-build-env/bin/python -m PyInstaller --onedir --windowed --name ThreadGuide \
  --osx-bundle-identifier org.pproject8.threadguide \
  --distpath dist --workpath .desktop-build --specpath .desktop-build src/thread_desktop.py
dist/ThreadGuide.app/Contents/MacOS/ThreadGuide --smoke-test
codesign --verify --deep --strict dist/ThreadGuide.app
arch="$(uname -m)"
release="dist/ThreadGuide-macOS-${arch}"
mkdir -p "$release"
ditto dist/ThreadGuide.app "$release/ThreadGuide.app"
cp docs/macos-app.md "$release/실행방법.md"
ditto -c -k --keepParent "$release" "dist/ThreadGuide-macOS-${arch}.zip"
shasum -a 256 "dist/ThreadGuide-macOS-${arch}.zip" > "dist/ThreadGuide-macOS-${arch}.zip.sha256"
