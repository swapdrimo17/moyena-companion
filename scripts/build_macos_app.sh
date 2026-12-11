#!/usr/bin/env bash
# Build the Moyena.app prototype on macOS (Phase 2.1, A6) and report on it.
#
#   scripts/build_macos_app.sh            build once
#   scripts/build_macos_app.sh --twice    build twice and compare file hashes
#
# Output: dist/Moyena.app (git-ignored) and measurements/phase21-app-*.txt.
# Ad-hoc signature only: no Apple Developer certificate, no notarization.
# Exits non-zero if any step or check fails; the app in dist/ is then not usable.
#
# Two traps avoided here: "set -e" is off inside $(...) and after "local x=$(...)",
# and "cmd | grep -q" under pipefail can fail because grep stops reading early.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ "$(uname)" == "Darwin" ]] || { echo "macOS only"; exit 1; }

stamp=$(date +%Y%m%d-%H%M%S)
mkdir -p measurements
report="measurements/phase21-app-$stamp.txt"

finish() {
    local status=$?
    if [[ $status -ne 0 ]]; then
        echo "BUILD FAILED (exit status $status): do not use the app in dist/" | tee -a "$report" >&2
    fi
}
trap finish EXIT

export PYTHONHASHSEED=0
SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)
export SOURCE_DATE_EPOCH

uv sync --group packaging --quiet

build() {  # $1 = dist dir; sets build_secs. Call it plainly, never in $(...) or "if".
    local name t0 t1 helper helpers
    name=$(basename "$1")
    t0=$(date +%s)
    # Only this script's own earlier output, so that nothing stale can be packaged.
    rm -rf "build/pyi-$name" "build/pyi-helper-$name" "build/helper-$name"
    uv run pyinstaller --noconfirm --clean --log-level WARN \
        --distpath "$1" --workpath "build/pyi-$name" packaging/macos/Moyena.spec
    uv run pyinstaller --noconfirm --clean --log-level WARN \
        --distpath "build/helper-$name" --workpath "build/pyi-helper-$name" \
        packaging/macos/MoyenaPerception.spec
    # MediaPipe lives only in this sandboxed helper. Adding it changes the app, so
    # the app is signed again; the helper keeps its own signature and entitlements.
    helper="build/helper-$name/MoyenaPerception.app"
    helpers="$1/Moyena.app/Contents/Helpers"
    if [[ -e "$helpers" ]]; then
        echo "$helpers already exists: PyInstaller did not replace the old app" >&2
        exit 1
    fi
    mkdir -p "$helpers"
    ditto "$helper" "$helpers/MoyenaPerception.app"
    codesign --force --sign - "$1/Moyena.app"
    t1=$(date +%s)
    build_secs=$((t1 - t0))
}

manifest() {  # $1 = app path; sha256 of every file, signatures excluded
    (cd "$1" && find . -type f ! -path "*/_CodeSignature/*" -print0 | sort -z \
        | xargs -0 shasum -a 256)
}

describe_and_check() {  # $1 = app path; prints every check, then fails if any failed
    local app=$1 bad=0 size files entitlements found
    size=$(du -sh "$app" | cut -f1)
    files=$(find "$app" -type f | wc -l | tr -d ' ')
    echo "build seconds: $build_secs"
    echo "bundle size: $size"
    echo "file count: $files"
    echo "--- Info.plist camera text"
    /usr/libexec/PlistBuddy -c "Print :NSCameraUsageDescription" "$app/Contents/Info.plist"
    echo "--- codesign -dv"
    codesign -dv "$app" 2>&1 | grep -E "Identifier|Signature|TeamIdentifier|Format|CDHash" || true
    echo "--- codesign --verify --deep --strict"
    if codesign --verify --deep --strict "$app" 2>&1; then
        echo "verify: ok"
    else
        echo "verify: FAILED"
        bad=$((bad + 1))
    fi
    echo "--- spctl (Gatekeeper; ad-hoc apps are expected to be rejected)"
    spctl --assess --type execute "$app" 2>&1 || true
    echo "--- helper entitlements (must be app-sandbox only)"
    entitlements=$(codesign -d --entitlements - --xml \
        "$app/Contents/Helpers/MoyenaPerception.app" 2>/dev/null \
        | plutil -convert json -o - - 2>/dev/null) || entitlements="none, or unreadable"
    echo "$entitlements"
    if [[ "$entitlements" != '{"com.apple.security.app-sandbox":true}' ]]; then
        echo "entitlements: FAILED"
        bad=$((bad + 1))
    fi
    echo "--- MediaPipe outside the helper? (must be no)"
    found=$(find "$app" -ipath "*mediapipe*" ! -path "$app/Contents/Helpers/*")
    if [[ -n "$found" ]]; then
        echo "YES (bug)"
        echo "$found"
        bad=$((bad + 1))
    else
        echo "no"
    fi
    echo "--- self-check"
    if ! "$app/Contents/MacOS/Moyena" --self-check; then
        echo "self-check: FAILED"
        bad=$((bad + 1))
    fi
    echo "--- model bundled? (must be no)"
    found=$(find "$app" -iname "*.task")
    if [[ -n "$found" ]]; then
        echo "YES (bug)"
        echo "$found"
        bad=$((bad + 1))
    else
        echo "no"
    fi
    echo "--- checks failed: $bad"
    [[ $bad -eq 0 ]]
}

commit=$(git rev-parse --short HEAD)
macos=$(sw_vers -productVersion)
python=$(uv run python -c 'import sys; print(sys.version.split()[0])')
pyinstaller=$(uv run pyinstaller --version)
{
    echo "Moyena.app build report $stamp"
    echo "commit: $commit"
    echo "macOS: $macos $(uname -m)"
    echo "python: $python"
    echo "pyinstaller: $pyinstaller"
} | tee "$report"

build dist
app=dist/Moyena.app
describe_and_check "$app" | tee -a "$report"

if [[ "${1:-}" == "--twice" ]]; then
    manifest "$app" > build/manifest-1.txt
    build dist2
    manifest dist2/Moyena.app > build/manifest-2.txt
    total=$(wc -l < build/manifest-1.txt | tr -d ' ')
    # diff exits 1 when the files differ, which is a result here, not an error.
    changes=$(diff build/manifest-1.txt build/manifest-2.txt) || [[ $? -eq 1 ]]
    # Each path once, whether changed or present in only one of the builds.
    paths=$(awk '/^[<>]/ { sub(/^[<>] [0-9a-f]+  /, ""); if (!seen[$0]++) print }' <<< "$changes")
    differ=$(awk 'NF { n++ } END { print n + 0 }' <<< "$paths")
    {
        echo "--- reproducibility (second build ${build_secs}s)"
        echo "files: $total, differing between builds: $differ"
        awk 'NF && NR <= 20' <<< "$paths"
    } | tee -a "$report"
fi
echo "Saved $report"
echo "Next: open $app  (first launch: right-click > Open, because the signature is ad-hoc)"
