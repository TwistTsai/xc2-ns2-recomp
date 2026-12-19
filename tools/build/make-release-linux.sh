#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Builds the native Linux player package from the Windows package:
#   tools/build/make-release-linux.sh <XC2-package-dist-<version>.zip> [--out DIR] [--version VERSION] [--appimage PATH]
#
# Input: the flat package written by tools/build/make-package.ps1. The runtime (xc2_rt.dll, xc2_rt.lib, xc2_rt.map,
# FFmpeg DLLs), the setup engine, the lifter, the shader cache chain, fonts and licences are kept as they are.
# Replaced: the launcher (the Tauri AppImage built here), the bundled Python (relocatable CPython 3.13.18 from
# python-build-standalone with capstone/lz4/zstandard/pillow/numpy/nxrecomp), Zig 0.17.0 (Linux x86_64) and the
# self-contained shader translator (dotnet publish -r linux-x64).
#
# xc2_boot.exe stays a Windows PE: on Linux/SteamOS the launcher builds it with the bundled Zig and starts it through
# Steam's Proton, umu-run, or Wine (Settings > Runner, or Add to Steam on the Play page).
#
# Run on x86_64 Linux (SteamOS Desktop Mode, Ubuntu, WSL2) with node 20+, npm, Rust (rustup), .NET 10 SDK, git, curl,
# unzip, rsync, python3, tar and Tauri's Linux build packages (see docs/BUILD.md).
# Output: <out>/XC2-package-dist-<version>-linux-x64.tar.gz (with a top-level xc2-ns2-recomp-<version>/ folder), plus
# the Desktop installer (xc2-ns2-recomp-install.py and xc2-ns2-recomp-install.desktop) next to it.
set -euo pipefail

usage() {
    echo "usage: $0 <XC2-package-dist-<version>.zip> [--out DIR] [--version VERSION] [--appimage PATH]" >&2
    exit 2
}

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT="$ROOT/work/release"
VERSION=""
WIN_ZIP=""
APPIMAGE=""
while [ $# -gt 0 ]; do
    case "$1" in
        --out) OUT=$(realpath -m "$2"); shift 2 ;;
        --version) VERSION="$2"; shift 2 ;;
        --appimage) APPIMAGE=$(realpath "$2"); shift 2 ;;
        -h|--help) usage ;;
        -*) usage ;;
        *)
            [ -z "$WIN_ZIP" ] || usage
            WIN_ZIP=$(realpath "$1")
            shift
            ;;
    esac
done
[ -n "$WIN_ZIP" ] || usage
[ -f "$WIN_ZIP" ] || { echo "input package not found: $WIN_ZIP" >&2; exit 2; }
[ "$(uname -s)" = Linux ] && [ "$(uname -m)" = x86_64 ] || {
    echo "build on x86_64 Linux: the AppImage and the Python build are for the machine they are built on" >&2
    exit 2
}
if grep -qi microsoft /proc/version 2>/dev/null; then
    # WSL appends the Windows PATH; linuxdeploy (the AppImage step) crashes on unreadable WindowsApps entries.
    PATH=$(echo "$PATH" | tr ':' '\n' | grep -v '^/mnt/' | paste -sd:)
    export PATH
fi

for t in unzip tar curl sha256sum git rsync node npm cargo dotnet python3; do
    command -v "$t" >/dev/null 2>&1 || { echo "missing required tool: $t (see docs/BUILD.md)" >&2; exit 2; }
done
dotnet --list-sdks >/dev/null 2>&1 || { echo "no .NET SDK found: install the .NET 10 SDK or set DOTNET_ROOT" >&2; exit 2; }

# Keep in step with make-release.ps1 / setup.rs (Ryujinx revision) and background on Python: the lock is the
# single source of the Python version, its archive hash and the five binary package versions.
ZIG_VERSION=0.17.0
ZIG_SHA256=1cbe9df9f27e6b78d14ccbca43b6703a404ef79ef1c463de901d7f088d4e2026
RYUBING_GIT=https://git.ryujinx.app/ryubing/ryujinx.git
RYUBING_COMMIT=a82350bb774f70fcbd41c9987bf67a3775409963

read -r PYTHON_VERSION PYTHON_TAG PYTHON_FILE PYTHON_SHA256 < <(python3 - "$ROOT/tools/build/python-lock.json" <<'PY'
import json, sys
p = json.load(open(sys.argv[1], encoding="utf-8"))["linux"]["python"]
print(p["version"], p["tag"], p["file"], p["sha256"])
PY
)
read -r CAP_VER LZ4_VER ZSTD_VER PILLOW_VER NUMPY_VER < <(python3 - "$ROOT/tools/build/python-lock.json" <<'PY'
import json, sys
p = json.load(open(sys.argv[1], encoding="utf-8"))["linux"]
print(p["capstone"]["version"], p["lz4"]["version"], p["zstandard"]["version"],
      p["pillow"]["version"], p["numpy"]["version"])
PY
)
[ -n "${PYTHON_FILE:-}" ] && [ -n "${CAP_VER:-}" ] || { echo "could not read the Linux Python lock" >&2; exit 2; }

CACHE="$OUT/cache"
STAGE="$OUT/stage-linux"
mkdir -p "$CACHE"
rm -rf "$STAGE"
mkdir -p "$STAGE/win"

echo "--- the Windows package"
unzip -q "$WIN_ZIP" -d "$STAGE/win"
if [ -f "$STAGE/win/xc2-launcher.exe" ]; then
    WIN_TOP="$STAGE/win"
else
    WINDIRS=$(find "$STAGE/win" -mindepth 1 -maxdepth 1 -type d)
    COUNT=$(printf '%s\n' "$WINDIRS" | sed '/^$/d' | wc -l)
    [ "$COUNT" -eq 1 ] || { echo "$WIN_ZIP is not a flat make-package.ps1 package" >&2; exit 1; }
    WIN_TOP="$WINDIRS"
fi
[ -f "$WIN_TOP/runtime/xc2_rt.dll" ] && [ -f "$WIN_TOP/engine/xc2_setup.py" ] || {
    echo "$WIN_ZIP is not a make-package.ps1 package (runtime/xc2_rt.dll or engine/xc2_setup.py missing)" >&2
    exit 1
}
if [ -z "$VERSION" ]; then
    VERSION=$(tr -d ' \r\n' < "$WIN_TOP/PAYLOAD-VERSION")
fi
[ -n "$VERSION" ] || { echo "cannot tell the version: pass --version" >&2; exit 2; }
NAME="xc2-ns2-recomp-${VERSION}"
PKG="$STAGE/$NAME"
mv "$WIN_TOP" "$PKG"
rm -rf "$STAGE/win"
rm -rf "$PKG/xc2-launcher.exe" "$PKG/tools/python" "$PKG/tools/build/zig" "$PKG/tools/spirv_harness" \
       "$PKG/tools/spirv-val" "$PKG/tools/cxxfilt" "$PKG/app" "$PKG/work"

echo "--- launcher (AppImage)"
if [ -n "$APPIMAGE" ]; then
    [ -f "$APPIMAGE" ] || { echo "AppImage not found: $APPIMAGE" >&2; exit 2; }
    cp "$APPIMAGE" "$PKG/xc2-launcher.AppImage"
else
    (
        cd "$ROOT/launcher"
        # Rust keeps source paths for panic messages: map the home folder and the checkout to neutral names.
        export RUSTFLAGS="--remap-path-prefix=$HOME=~ --remap-path-prefix=$ROOT=."
        export NO_STRIP=true APPIMAGE_EXTRACT_AND_RUN=1
        npm ci --no-audit --no-fund
        npm run tauri build -- --bundles appimage --config '{"bundle":{"active":true}}'
    )
    APPIMAGE=$(ls -t "$ROOT"/launcher/src-tauri/target/release/bundle/appimage/*.AppImage | head -1)
    [ -f "$APPIMAGE" ] || { echo "the Tauri build wrote no AppImage" >&2; exit 1; }
    cp "$APPIMAGE" "$PKG/xc2-launcher.AppImage"
fi
chmod +x "$PKG/xc2-launcher.AppImage"

echo "--- shader translator (linux-x64)"
RYU="${RYUBING_DIR:-$ROOT/work/refs/ryubing}"
if [ ! -d "$RYU/src/Ryujinx.Common" ]; then
    mkdir -p "$(dirname "$RYU")"
    git clone -q --filter=blob:none --no-checkout "$RYUBING_GIT" "$RYU"
    git -C "$RYU" checkout -q "$RYUBING_COMMIT"
fi
STAGED_RYU="$ROOT/third_party/fefw-recomp/tools/shaders/third_party/ryubing"
rm -rf "$STAGED_RYU"
mkdir -p "$STAGED_RYU/src"
for p in Ryujinx.Common Spv.Generator Ryujinx.Graphics.Shader; do
    rsync -a --exclude obj --exclude bin "$RYU/src/$p/" "$STAGED_RYU/src/$p/"
done
for f in Directory.Build.props Directory.Packages.props global.json nuget.config LICENSE.txt; do
    [ -f "$RYU/$f" ] && cp "$RYU/$f" "$STAGED_RYU/$f"
done
dotnet publish "$ROOT/third_party/fefw-recomp/tools/shaders/harness/SpirvHarness.csproj" \
    -c Release -r linux-x64 --self-contained true -o "$PKG/tools/spirv_harness" \
    -p:PublishSingleFile=false -p:DebugType=none -p:DebugSymbols=false -p:Deterministic=true "-p:PathMap=$ROOT=."
[ -x "$PKG/tools/spirv_harness/spirv_harness" ] || { echo "the shader translator did not publish" >&2; exit 1; }
set +e
"$PKG/tools/spirv_harness/spirv_harness" --help >/dev/null 2>&1
HELP_RC=$?
set -e
[ "$HELP_RC" -le 2 ] || { echo "the shader translator does not start (exit $HELP_RC)" >&2; exit 1; }

if command -v llvm-cxxfilt >/dev/null 2>&1; then
    mkdir -p "$PKG/tools/cxxfilt"
    cp "$(command -v llvm-cxxfilt)" "$PKG/tools/cxxfilt/llvm-cxxfilt"
    cp "$ROOT/licenses/Apache-2.0.txt" "$PKG/tools/cxxfilt/LICENSE.txt"
    echo "--- llvm-cxxfilt (guest symbol demangling)"
else
    echo "--- llvm-cxxfilt not on PATH: the setup keeps mangled guest names (optional)"
fi

echo "--- Zig $ZIG_VERSION"
zig="$CACHE/zig-x86_64-linux-$ZIG_VERSION.tar.xz"
if [ ! -f "$zig" ]; then
    curl -fsSL -o "$zig.part" "https://ziglang.org/download/$ZIG_VERSION/zig-x86_64-linux-$ZIG_VERSION.tar.xz"
    mv "$zig.part" "$zig"
fi
echo "$ZIG_SHA256  $zig" | sha256sum -c --quiet || { rm -f "$zig"; echo "sha256 mismatch: $zig" >&2; exit 1; }
mkdir -p "$PKG/tools/build/zig"
tar xf "$zig" -C "$PKG/tools/build/zig" --strip-components=1 --exclude='*/doc/*'
"$PKG/tools/build/zig/zig" version >/dev/null || { echo "the Linux Zig does not start" >&2; exit 1; }

echo "--- Python $PYTHON_VERSION ($PYTHON_TAG)"
py="$CACHE/$PYTHON_FILE"
if [ ! -f "$py" ]; then
    curl -fsSL -o "$py.part" "https://github.com/astral-sh/python-build-standalone/releases/download/$PYTHON_TAG/${PYTHON_FILE/+/%2B}"
    mv "$py.part" "$py"
fi
echo "$PYTHON_SHA256  $py" | sha256sum -c --quiet || { rm -f "$py"; echo "sha256 mismatch: $py" >&2; exit 1; }
tar xf "$py" -C "$PKG/tools"    # unpacks as python/
PYBIN="$PKG/tools/python/bin/python3"
"$PYBIN" -m pip install --quiet --no-cache-dir --disable-pip-version-check --only-binary=:all: \
    "capstone==$CAP_VER" "lz4==$LZ4_VER" "zstandard==$ZSTD_VER" "pillow==$PILLOW_VER" "numpy==$NUMPY_VER"
SITE="$PKG/tools/python/lib/python3.13/site-packages"
NXSRC="$ROOT/third_party/nxrecomp/recomp"
[ -d "$NXSRC/nxrecomp" ] || { echo "missing $NXSRC/nxrecomp (the recompiler sources are not in this checkout)" >&2; exit 1; }
for part in nxrecomp games; do
    [ -d "$NXSRC/$part" ] || continue
    mkdir -p "$SITE/$part"
    rsync -a --delete --exclude __pycache__ --exclude '*.pyc' "$NXSRC/$part/" "$SITE/$part/"
done
# No machine-specific shebangs or symlinks: the launcher runs bin/python3 only, and symlinks break on exFAT/NTFS SD cards.
rm -rf "$PKG/tools/python/share/terminfo" "$PKG/tools/python/share/man" "$PKG/tools/python/lib/pkgconfig" \
       "$PKG/tools/python/lib/libpython3.13.so" "$PKG/tools/python/lib/libpython3.13.a"
find "$PKG/tools/python/bin" -maxdepth 1 \( -name 'pip*' -o -name 'idle*' -o -name 'pydoc*' -o -name '2to3*' \) -delete
find "$PKG/tools/python/bin" -maxdepth 1 \( -name 'python*-config' -o -name 'idle*' -o -name 'pydoc*' -o -name '2to3*' \) -delete
rm -f "$PKG/tools/python/bin/python" "$PKG/tools/python/bin/python3"
if [ -f "$PKG/tools/python/bin/python3.13" ]; then
    mv "$PKG/tools/python/bin/python3.13" "$PYBIN"
fi
if [ -f "$PKG/tools/python/lib/python3.13/LICENSE.txt" ]; then
    cp "$PKG/tools/python/lib/python3.13/LICENSE.txt" "$PKG/licenses/LICENSE.Python.PSF.txt"
fi
find "$PKG/tools/python" -type l -print0 | while IFS= read -r -d '' l; do
    t=$(readlink -f "$l") || t=""
    rm -f "$l"
    [ -n "$t" ] && [ -e "$t" ] && cp -a --dereference "$t" "$l"
done
find "$PKG" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$PKG" -type f -name '*.pyc' -delete
"$PYBIN" -I -B -c "import capstone, lz4.block, zstandard, numpy, PIL.Image, nxrecomp"
[ -x "$PYBIN" ] || { echo "the bundled Python did not unpack at tools/python/bin/python3" >&2; exit 1; }

echo "--- README and package checks"
sed "s/@VERSION@/$VERSION/g" "$ROOT/tools/build/PACKAGE-README-LINUX.txt" > "$PKG/README.txt"

# Never ship game data, saves, keys or build products of the player's own game.
bad=$(find "$PKG" \( -iname '*.nso' -o -iname '*.nro' -o -iname '*.nca' -o -iname '*.nsp' -o -iname '*.xci' -o -iname '*.nup' \
    -o -iname '*.nsz' -o -iname '*.xcz' -o -iname '*.spv' -o -iname '*.keys' -o -iname '*.sav' -o -name xc2_boot.exe \
    -o -name xc2_boot.names -o -name xc2_boot_fatal.txt -o -name xc2_boot_crash.txt -o -name nxrt.ini \
    -o -name controls.ini -o -name exefs -o -name romfs -o -name shader_cache -o -name save -o -name saves \) -print)
[ -z "$bad" ] || { echo "game-derived or private files in the package:" >&2; echo "$bad" >&2; exit 1; }
links=$(find "$PKG" -type l)
[ -z "$links" ] || { echo "symbolic links in the package:" >&2; echo "$links" >&2; exit 1; }

# The package's own interpreter checks the staged tree and the locked packages; -B keeps __pycache__ out of it.
"$PYBIN" -I -B "$ROOT/tools/build/verify_payload.py" --root "$PKG" --version "$VERSION" --platform linux

# No build-machine path may survive in the package or in the AppImage payload.
check="$STAGE/appimage-check"
mkdir -p "$check"
(
    cd "$check"
    "$PKG/xc2-launcher.AppImage" --appimage-extract >/dev/null
)
leaks=""
for n in "$HOME" "$ROOT"; do
    [ "${#n}" -ge 8 ] || { echo "(the path check skips $n: too short to search for)"; continue; }
    leaks+=$(grep -rl --binary-files=text -F "$n" "$PKG" "$check" 2>/dev/null || true)$'\n'
done
rm -rf "$check"
[ -z "${leaks//$'\n'/}" ] || { echo "build-machine path ($HOME or $ROOT) in:" >&2; echo "$leaks" | sort -u >&2; exit 1; }

# Same bytes for the same inputs: sorted, owned by root, dated at the commit, no gzip timestamp, not group/world-writable
# (a stage on a Windows drive under WSL reads as mode 777).
tarball="$OUT/XC2-package-dist-$VERSION-linux-x64.tar.gz"
when=$(git -C "$ROOT" log -1 --format=%ct 2>/dev/null || echo 0)
tar -C "$STAGE" --sort=name --owner=0 --group=0 --numeric-owner --mode=go-w --mtime="@$when" -cf - "$NAME" | gzip -n -9 > "$tarball"
"$PYBIN" -I -B "$ROOT/tools/build/verify_payload.py" --root "$PKG" --version "$VERSION" --platform linux --archive "$tarball"
echo "wrote $tarball ($(( $(stat -c %s "$tarball") / 1048576 )) MiB)"
cp "$ROOT/installer/xc2_install.py" "$OUT/xc2-ns2-recomp-install.py"
cp "$ROOT/installer/xc2-ns2-recomp-install.desktop" "$OUT/xc2-ns2-recomp-install.desktop"
chmod +x "$OUT/xc2-ns2-recomp-install.py" "$OUT/xc2-ns2-recomp-install.desktop"
echo "wrote $OUT/xc2-ns2-recomp-install.py and $OUT/xc2-ns2-recomp-install.desktop"
