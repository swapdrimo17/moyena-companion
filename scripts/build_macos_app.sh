#!/usr/bin/env bash
# Build the Moyena.app prototype on macOS (Phase 2.1, A6) and report on it.
#
#   scripts/build_macos_app.sh            build once
#   scripts/build_macos_app.sh --twice    build twice and compare file hashes
#
# Output: dist/Moyena.app (git-ignored) and measurements/phase21-app-*.txt.
# Ad-hoc signature only: no Apple Developer certificate, no notarization.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ "$(uname)" == "Darwin" ]] || { echo "macOS only"; exit 1; }

stamp=$(date +%Y%m%d-%H%M%S)
mkdir -p measurements
report="measurements/phase21-app-$stamp.txt"
export PYTHONHASHSEED=0
export SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)

uv sync --group packaging --quiet

build() {  # $1 = dist dir
    local t0=$(date +%s)
    uv run pyinstaller --noconfirm --clean --log-level WARN \
        --distpath "$1" --workpath "build/pyi-$(basename "$1")" packaging/macos/Moyena.spec
    echo $(( $(date +%s) - t0 ))
}

manifest() {  # $1 = app path; sha256 of every file, signatures excluded
    (cd "$1" && find . -type f ! -path "*/_CodeSignature/*" -print0 | sort -z \
        | xargs -0 shasum -a 256)
}

{
    echo "Moyena.app build report $stamp"
    echo "commit: $(git rev-parse --short HEAD)"
    echo "macOS: $(sw_vers -productVersion) $(uname -m)"
    echo "python: $(uv run python -c 'import sys; print(sys.version.split()[0])')"
    echo "pyinstaller: $(uv run pyinstaller --version)"
} | tee "$report"

secs=$(build dist)
app=dist/Moyena.app
{
    echo "build seconds: $secs"
    echo "bundle size: $(du -sh "$app" | cut -f1)"
    echo "file count: $(find "$app" -type f | wc -l | tr -d ' ')"
    echo "--- Info.plist camera text"
    /usr/libexec/PlistBuddy -c "Print :NSCameraUsageDescription" "$app/Contents/Info.plist"
    echo "--- codesign -dv"
    codesign -dv "$app" 2>&1 | grep -E "Identifier|Signature|TeamIdentifier|Format|CDHash" || true
    echo "--- codesign --verify --deep --strict"
    codesign --verify --deep --strict "$app" 2>&1 && echo "verify: ok" || echo "verify: FAILED"
    echo "--- spctl (Gatekeeper; ad-hoc apps are expected to be rejected)"
    spctl --assess --type execute "$app" 2>&1 || true
    echo "--- model bundled? (must be no)"
    find "$app" -name "*.task" | grep -q . && echo "YES (bug)" || echo "no"
} | tee -a "$report"

if [[ "${1:-}" == "--twice" ]]; then
    manifest "$app" > build/manifest-1.txt
    secs2=$(build dist2)
    manifest dist2/Moyena.app > build/manifest-2.txt
    total=$(wc -l < build/manifest-1.txt | tr -d ' ')
    differ=$(diff build/manifest-1.txt build/manifest-2.txt | grep -c '^<' || true)
    {
        echo "--- reproducibility (second build ${secs2}s)"
        echo "files: $total, differing between builds: $differ"
        diff build/manifest-1.txt build/manifest-2.txt | grep '^<' | awk '{print $3}' | head -20
    } | tee -a "$report"
fi
echo "Saved $report"
echo "Next: open $app  (first launch: right-click > Open, because the signature is ad-hoc)"
