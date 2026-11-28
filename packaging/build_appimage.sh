#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
#
# build_appimage.sh - reproducible, rootless AppImage build for MLNCommander.
#
# What it does (S29, S30):
#   1. Creates a throw-away work directory under $TMPDIR (removed on exit) and
#      assembles an AppDir there. Nothing is written inside the repository
#      except the final artifact in packaging/out/.
#   2. Bundles the application code (App.py, controls, entity, utilities, views,
#      icons, images, css, locales, files, LICENSE, LICENSES, CHANGELOG) plus a
#      relocated Python interpreter (the venv's real binary, the standard
#      library it belongs to, and the venv's site-packages).
#   3. Installs com.mel0n.mlncommander.appimage.desktop as the AppDir desktop
#      entry with icons/mlncommander_transparente.png as AppIcon, and derives
#      the version and filename from `git describe --tags`, so tagging the
#      commit produces mlnCommander_v<tag>.AppImage.
#   4. Produces one AppImage, prints its path and size, and refuses to start if
#      appimagetool is not installed.
#   5. Smoke-tests the artifact: extracts it to a random temporary path,
#      proves that the bundled interpreter resolves every third-party import
#      from the bundled tree (never from this repository's venv), and runs the
#      app under a timeout, confirming it really activates.
#
# Host requirements for the produced AppImage (the default build):
#   - A running display. The app queries the screen size through Tk, which
#     needs an X11 display (XWayland is fine). DISPLAY defaults to :0 here.
#   - GTK 4 runtime (>= the version PyGObject in the venv was built against)
#     and its GObject-introspection typelibs (girepository-1.0): GTK4, Gdk,
#     Gsk, Pango, GLib, Gio. Normally installed by the distribution
#     (Arch: gtk4; Debian/Ubuntu: libgtk-4-1 + gir1.2-gtk-4.0).
#   - Tk 8.6 shared libraries (libtk8.6, libtcl8.6) because
#     utilities/screen_info.py imports tkinter while the window is built.
#   - glibc at least as new as the library used on the build machine. Arch
#     glibc is usually newer than other distributions, so an artifact built
#     here will not start on an older distro.
#   - No Python is required on the host: the interpreter is bundled.
#
# Caveat about GDK_BACKEND / GSK_RENDERER: the legacy launcher script
# `mlncommander` exports GDK_BACKEND=x11 and GSK_RENDERER=cairo. The AppImage
# does not: verified on this build machine, GTK starts without them, and
# forcing them would override the user's own GDK/GSK configuration. Set them
# in the environment when troubleshooting a specific driver.
#
# Options:
#   --bundle-gtk        Also copy libgtk-4.so.1 and the girepository typelib
#                       directory into the AppDir. This makes the artifact more
#                       self-contained, but it is NOT portable across
#                       distributions: the copied GTK and typelibs are built for
#                       the build machine's glibc/ABI and are version-locked to
#                       each other. Use it for artifacts aimed at a system with
#                       the same GTK generation, not as a universal binary.
#   --skip-smoke        Do not run the AppImage smoke test (headless CI only).
#   --keep-work         Keep the temporary work directory for debugging.
#   --venv DIR          Virtualenv to bundle (default: <repo>/venv).
#   --output-dir DIR    Where to write the AppImage (default: packaging/out).
#   --clean             Remove the AppImage files already in the output directory
#                       before building, so repeated builds leave one artifact.
#                       Only files matching mlnCommander_v*.AppImage are removed.
#   --typelib-dir DIR   Override the GObject-introspection typelib directory
#                       used by --bundle-gtk (auto-detected by default).
#   -h, --help          Show this help.
#
# No network access is performed. If a dependency is missing the script stops
# and says so instead of downloading anything.

set -euo pipefail

SCRIPT_DIR="${BASH_SOURCE[0]%/*}"
[ "$SCRIPT_DIR" = "${BASH_SOURCE[0]}" ] && SCRIPT_DIR="."
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

BUNDLE_GTK=0
SKIP_SMOKE=0
KEEP_WORK=0
CLEAN_ARTIFACTS=0
VENV="$REPO_ROOT/venv"
OUT_DIR="$REPO_ROOT/packaging/out"
TYPELIB_DIR=""

APP_NAME="MLNCommander"
APP_ID="com.mel0n.mlncommander"
DESKTOP_SRC="com.mel0n.mlncommander.appimage.desktop"
DESKTOP_NAME="$APP_ID.desktop"
ICON_SRC="icons/mlncommander_transparente.png"
ICON_NAME="AppIcon.png"
SMOKE_TIMEOUT="${SMOKE_TIMEOUT:-25}"
APP_PATHS=(
    App.py
    controls
    entity
    utilities
    views
    icons
    images
    css
    locales
    files
    LICENSE
    LICENSES
    CHANGELOG
)

info() { printf '==> %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
die() {
    printf 'ERROR: %s\n' "$*" >&2
    exit 1
}

usage() {
    sed -n '/^# build_appimage.sh/,/^#   -h, --help/p' "${BASH_SOURCE[0]}" |
        sed 's/^# \{0,1\}//'
}

while [ "$#" -gt 0 ]; do
    case "$1" in
    --bundle-gtk)
        BUNDLE_GTK=1
        shift
        ;;
    --skip-smoke)
        SKIP_SMOKE=1
        shift
        ;;
    --clean)
        CLEAN_ARTIFACTS=1
        shift
        ;;
    --keep-work)
        KEEP_WORK=1
        shift
        ;;
    --venv)
        [ "$#" -ge 2 ] || die "--venv needs a directory"
        VENV="$2"
        shift 2
        ;;
    --output-dir)
        [ "$#" -ge 2 ] || die "--output-dir needs a directory"
        OUT_DIR="$2"
        shift 2
        ;;
    --typelib-dir)
        [ "$#" -ge 2 ] || die "--typelib-dir needs a directory"
        TYPELIB_DIR="$2"
        shift 2
        ;;
    -h | --help)
        usage
        exit 0
        ;;
    *)
        die "unknown argument: $1 (try --help)"
        ;;
    esac
done

# ---------------------------------------------------------------------------
# Preconditions. Checked before any file is written.
# ---------------------------------------------------------------------------

command -v appimagetool >/dev/null 2>&1 ||
    die "appimagetool is not in PATH. Install it (Arch: pacman -S appimagetool; other distributions: the appimagetool package or the AppImageKit release). This script does not download anything."

for tool in git tar cp mktemp du timeout readlink ldd awk sed grep; do
    command -v "$tool" >/dev/null 2>&1 || die "required tool not found in PATH: $tool"
done

[ -d "$REPO_ROOT/.git" ] ||
    die "$REPO_ROOT is not a git repository; the version is derived from git describe --tags"

[ -x "$VENV/bin/python" ] ||
    die "no virtualenv interpreter at $VENV/bin/python. Create it first (python -m venv venv && venv/bin/python -m pip install -r requirements.txt); PyGObject must come from the distribution."

PY_VER="$("$VENV/bin/python" -c 'import sys; print("%d.%d" % sys.version_info[:2])')" ||
    die "cannot query the Python version of $VENV/bin/python"
PY_BIN="$(readlink -f "$VENV/bin/python")" || die "cannot resolve $VENV/bin/python"
[ -x "$PY_BIN" ] || die "resolved interpreter is not executable: $PY_BIN"

STDLIB_DIR="$("$VENV/bin/python" -c 'import os; print(os.path.dirname(os.__file__))')" ||
    die "cannot locate the standard library of $VENV/bin/python"
[ -d "$STDLIB_DIR" ] || die "standard library directory not found: $STDLIB_DIR"

SITE_PACKAGES="$("$VENV/bin/python" -c 'import sysconfig; print(sysconfig.get_path("purelib"))')" ||
    die "cannot locate site-packages of $VENV/bin/python"
[ -d "$SITE_PACKAGES" ] || die "site-packages directory not found: $SITE_PACKAGES"

for path in "${APP_PATHS[@]}"; do
    [ -e "$REPO_ROOT/$path" ] || die "application payload missing: $path"
done
[ -f "$REPO_ROOT/$DESKTOP_SRC" ] || die "desktop file missing: $DESKTOP_SRC"
[ -f "$REPO_ROOT/$ICON_SRC" ] || die "icon missing: $ICON_SRC"

# ---------------------------------------------------------------------------
# Version and artifact name, derived from git describe --tags.
#   clean tag v1.05            -> mlnCommander_v1.05.AppImage
#   commit after v1.05         -> mlnCommander_v1.05-1-g6eaddc0.AppImage
#   untagged repository        -> mlnCommander_v<sha>.AppImage
# ---------------------------------------------------------------------------

exact="$(git -C "$REPO_ROOT" describe --tags --exact-match --dirty 2>/dev/null || true)"
describe="$(git -C "$REPO_ROOT" describe --tags --dirty --always 2>/dev/null || true)"
[ -n "$describe" ] || die "git describe --tags failed in $REPO_ROOT"

case "$exact" in
"" | *-dirty) VERSION="${describe#v}" ;;
*) VERSION="${exact#v}" ;;
esac
VERSION="${VERSION//\//_}"
[ -n "$VERSION" ] || die "derived version is empty"

ARCH="$(uname -m)"
mkdir -p "$OUT_DIR" || die "cannot create output directory: $OUT_DIR"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
OUTPUT="$OUT_DIR/mlnCommander_v${VERSION}.AppImage"

if [ "$CLEAN_ARTIFACTS" -eq 1 ]; then
    shopt -s nullglob
    stale=("$OUT_DIR"/mlnCommander_v*.AppImage)
    shopt -u nullglob

    if [ "${#stale[@]}" -gt 0 ]; then
        for old in "${stale[@]}"; do
            rm -f -- "$old" || die "cannot remove $old"
            info "removed old artifact: $(basename -- "$old")"
        done
    else
        info "--clean: no previous AppImage in $OUT_DIR"
    fi
fi

# ---------------------------------------------------------------------------
# Work directory. Created outside the repository and removed on exit.
# ---------------------------------------------------------------------------

WORK="$(mktemp -d "${TMPDIR:-/tmp}/mlncommander-appimage.XXXXXX")" ||
    die "cannot create a work directory"
cleanup() {
    if [ "$KEEP_WORK" -eq 1 ]; then
        printf '==> work directory kept: %s\n' "$WORK" >&2
    else
        rm -rf -- "$WORK"
    fi
}
trap cleanup EXIT

APPDIR="$WORK/AppDir"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/lib/python$PY_VER"

info "repository:  $REPO_ROOT"
info "version:     $VERSION (from git describe: $describe)"
info "arch:        $ARCH"
info "interpreter: $PY_BIN (Python $PY_VER)"
info "stdlib:      $STDLIB_DIR"
info "site-pkgs:   $SITE_PACKAGES"
info "work dir:    $WORK"
info "output:      $OUTPUT"
[ "$BUNDLE_GTK" -eq 1 ] && info "mode:        bundling GTK4 + typelibs" ||
    info "mode:        GTK4 and typelibs from the host"

# ---------------------------------------------------------------------------
# Copy helpers. tar is used so excluded paths are never materialized.
# ---------------------------------------------------------------------------

# copy_tree SRC DST [tar --exclude=... args...]
copy_tree() {
    local src="$1" dst="$2"
    shift 2
    mkdir -p "$dst"
    tar -C "$src" "$@" -cf - . | tar -C "$dst" -xf -
}

STDLIB_EXCLUDES=(
    --exclude=./site-packages
    --exclude=./dist-packages
    --exclude=./test
    --exclude=./idlelib
    --exclude=./turtledemo
    --exclude=./ensurepip
    --exclude=./pydoc_data
    --exclude='./config-*'
    --exclude=__pycache__
    --exclude='*.py[cod]'
)

# Development-only packages: not imported by the application at runtime.
SITE_EXCLUDES=(
    --exclude=./pip
    --exclude='./pip-*'
    --exclude=./pytest
    --exclude='./pytest-*'
    --exclude=./_pytest
    --exclude=./iniconfig
    --exclude='./iniconfig-*'
    --exclude=./pluggy
    --exclude='./pluggy-*'
    --exclude=./pygments
    --exclude='./pygments-*'
    --exclude=__pycache__
    --exclude='*.py[cod]'
)

APP_EXCLUDES=(--exclude=__pycache__ --exclude='*.py[cod]')

# ---------------------------------------------------------------------------
# Bundle the interpreter, its standard library, and the venv's site-packages.
# The bundle is a relocated Python prefix: PYTHONHOME=<appdir>/usr at runtime,
# so no path from this machine (or from the venv) survives into the artifact.
# ---------------------------------------------------------------------------

info "copying interpreter"
cp -L --preserve=mode,timestamps "$PY_BIN" "$APPDIR/usr/bin/python$PY_VER"
chmod 755 "$APPDIR/usr/bin/python$PY_VER"

# The interpreter is normally linked against libpython (Arch, Debian, Fedora).
# Bundle it when present; the dynamic loader finds it through LD_LIBRARY_PATH,
# which AppRun sets to the bundled lib directory only.
libpython_path="$(ldd "$PY_BIN" | awk '/libpython/ {print $3; exit}')"
if [ -n "$libpython_path" ]; then
    [ -e "$libpython_path" ] || die "interpreter needs libpython but it is missing: $libpython_path"
    info "bundling libpython: $libpython_path"
    cp -L --preserve=mode,timestamps "$libpython_path" "$APPDIR/usr/lib/$(basename "$libpython_path")"
else
    info "interpreter has no libpython dependency; nothing to bundle"
fi

info "copying standard library ($STDLIB_DIR)"
copy_tree "$STDLIB_DIR" "$APPDIR/usr/lib/python$PY_VER" "${STDLIB_EXCLUDES[@]}"

info "copying site-packages ($SITE_PACKAGES)"
copy_tree "$SITE_PACKAGES" "$APPDIR/usr/lib/python$PY_VER/site-packages" "${SITE_EXCLUDES[@]}"

# ---------------------------------------------------------------------------
# Application payload.
# ---------------------------------------------------------------------------

info "copying application payload"
for path in "${APP_PATHS[@]}"; do
    if [ -d "$REPO_ROOT/$path" ]; then
        copy_tree "$REPO_ROOT/$path" "$APPDIR/$path" "${APP_EXCLUDES[@]}"
    else
        cp -p "$REPO_ROOT/$path" "$APPDIR/$path"
    fi
done

# ---------------------------------------------------------------------------
# Desktop entry and icon.
# ---------------------------------------------------------------------------

info "installing desktop entry and icon"
cp -p "$REPO_ROOT/$DESKTOP_SRC" "$APPDIR/$DESKTOP_NAME"
cp -p "$REPO_ROOT/$ICON_SRC" "$APPDIR/$ICON_NAME"
cp -p "$APPDIR/$ICON_NAME" "$APPDIR/.DirIcon"

# ---------------------------------------------------------------------------
# Optional GTK4 + typelib bundling.
# ---------------------------------------------------------------------------

find_shared_lib() {
    local name="$1" path candidate dir
    if command -v ldconfig >/dev/null 2>&1; then
        path="$(ldconfig -p 2>/dev/null | awk -v n="$name" '$1 == n {print $NF; exit}')"
        if [ -n "$path" ] && [ -e "$path" ]; then
            printf '%s\n' "$path"
            return 0
        fi
    fi
    for dir in /usr/lib /usr/lib64 /lib64 /lib \
        /usr/lib/x86_64-linux-gnu /usr/lib/aarch64-linux-gnu; do
        [ -d "$dir" ] || continue
        for candidate in "$dir/$name" "$dir/$name".*; do
            [ -e "$candidate" ] || continue
            printf '%s\n' "$candidate"
            return 0
        done
    done
    return 1
}

find_typelib_dir() {
    local dir
    if command -v pkg-config >/dev/null 2>&1; then
        dir="$(pkg-config --variable=typelibdir gobject-introspection-1.0 2>/dev/null || true)"
        if [ -n "$dir" ] && [ -d "$dir" ]; then
            printf '%s\n' "$dir"
            return 0
        fi
    fi
    for dir in /usr/lib/girepository-1.0 /usr/lib64/girepository-1.0 \
        /usr/lib/x86_64-linux-gnu/girepository-1.0 \
        /usr/lib/aarch64-linux-gnu/girepository-1.0; do
        [ -d "$dir" ] || continue
        printf '%s\n' "$dir"
        return 0
    done
    return 1
}

GI_BUNDLED=0
if [ "$BUNDLE_GTK" -eq 1 ]; then
    gtk_lib="$(find_shared_lib libgtk-4.so.1)" ||
        die "--bundle-gtk was requested but libgtk-4.so.1 was not found; install the GTK4 runtime"
    [ -n "$TYPELIB_DIR" ] || TYPELIB_DIR="$(find_typelib_dir)" ||
        die "--bundle-gtk was requested but no girepository-1.0 typelib directory was found"
    [ -d "$TYPELIB_DIR" ] || die "typelib directory not found: $TYPELIB_DIR"

    info "bundling GTK4: $(readlink -f "$gtk_lib")"
    cp -L --preserve=mode,timestamps "$gtk_lib" "$APPDIR/usr/lib/libgtk-4.so.1"

    info "bundling typelibs: $TYPELIB_DIR"
    copy_tree "$TYPELIB_DIR" "$APPDIR/usr/lib/girepository-1.0"
    GI_BUNDLED=1

    warn "this artifact carries GTK4 from $(. /etc/os-release 2>/dev/null && printf '%s' "${PRETTY_NAME:-this build machine}") and is only portable to systems with a compatible glibc and the same GTK ABI generation; it is not a universal binary"
fi

# ---------------------------------------------------------------------------
# AppRun: start the bundled interpreter on the bundled App.py, independent of
# where the AppImage is mounted. No absolute path is hardcoded.
# ---------------------------------------------------------------------------

cat >"$APPDIR/AppRun" <<EOF
#!/bin/bash
# Generated by packaging/build_appimage.sh - do not edit.
set -e
HERE="\$(dirname "\$(readlink -f "\$0")")"
export APPDIR="\$HERE"
export PYTHONHOME="\$APPDIR/usr"
export PYTHONNOUSERSITE=1
export PYTHONDONTWRITEBYTECODE=1
export LD_LIBRARY_PATH="\$APPDIR/usr/lib\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"
EOF
if [ "$GI_BUNDLED" -eq 1 ]; then
    cat >>"$APPDIR/AppRun" <<'EOF'
export GI_TYPELIB_PATH="$APPDIR/usr/lib/girepository-1.0${GI_TYPELIB_PATH:+:$GI_TYPELIB_PATH}"
EOF
fi
cat >>"$APPDIR/AppRun" <<EOF
exec "\$APPDIR/usr/bin/python$PY_VER" "\$APPDIR/App.py" "\$@"
EOF
chmod 755 "$APPDIR/AppRun"

# ---------------------------------------------------------------------------
# Build the single AppImage.
# ---------------------------------------------------------------------------

info "running appimagetool"
(
    cd "$WORK"
    ARCH="$ARCH" VERSION="$VERSION" appimagetool "$APPDIR" "$OUTPUT"
) || die "appimagetool failed"

[ -x "$OUTPUT" ] || die "appimagetool reported success but $OUTPUT is not executable"

size_bytes="$(wc -c <"$OUTPUT")"
size_human="$(du -h "$OUTPUT" | cut -f1)"

# ---------------------------------------------------------------------------
# Smoke test: extract to a random path and prove the artifact works there.
# ---------------------------------------------------------------------------

smoke_imports() {
    local root="$1"
    local -a envargs=(
        "PYTHONHOME=$root/usr"
        "PYTHONNOUSERSITE=1"
        "PYTHONDONTWRITEBYTECODE=1"
        "PYTHONPATH="
        "LD_LIBRARY_PATH=$root/usr/lib"
    )
    [ "$GI_BUNDLED" -eq 1 ] && envargs+=("GI_TYPELIB_PATH=$root/usr/lib/girepository-1.0")
    env "${envargs[@]}" "$root/usr/bin/python$PY_VER" - "$root" "$VENV" "$REPO_ROOT" <<'PY'
import os
import sys

root, venv, repo = (os.path.realpath(p) for p in sys.argv[1:4])
sys.path.insert(0, root)

import cairo
import defusedxml
import docx
import gi
import lxml
import odf
import openpyxl
import watchdog
import yaml

modules = [cairo, defusedxml, docx, gi, lxml, odf, openpyxl, watchdog, yaml]
problems = []
for module in modules:
    location = os.path.realpath(getattr(module, "__file__", "") or "")
    if not location.startswith(root + os.sep):
        problems.append(f"{module.__name__} resolved outside the bundle: {location}")

leaks = [p for p in sys.path if p and os.path.realpath(p).startswith(venv)]
if leaks:
    problems.append("the repository venv is on sys.path: " + ", ".join(leaks))

if os.path.realpath(sys.executable) != os.path.realpath(
    os.path.join(root, "usr", "bin", "python" + "%d.%d" % sys.version_info[:2])
):
    problems.append(f"interpreter is not the bundled one: {sys.executable}")

if os.path.realpath(sys.prefix) != os.path.join(root, "usr"):
    problems.append(f"sys.prefix is not the bundled prefix: {sys.prefix}")

for entry in sys.path:
    if entry and os.path.realpath(entry).startswith(repo + os.sep) and not os.path.realpath(
        entry
    ).startswith(root + os.sep):
        problems.append(f"repository path on sys.path: {entry}")

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

if problems:
    print("SMOKE IMPORTS: FAILED")
    for problem in problems:
        print("  - " + problem)
    sys.exit(1)

print("SMOKE IMPORTS: OK")
print(f"  interpreter: {sys.executable}")
print(f"  prefix:      {sys.prefix}")
for module in modules:
    print(f"  {module.__name__}: {module.__file__}")
print(
    "  Gtk: %d.%d.%d"
    % (Gtk.get_major_version(), Gtk.get_minor_version(), Gtk.get_micro_version())
)
PY
}

dbus_name_owned() {
    command -v gdbus >/dev/null 2>&1 || return 2
    gdbus call --session \
        --dest org.freedesktop.DBus \
        --object-path /org/freedesktop/DBus \
        --method org.freedesktop.DBus.NameHasOwner \
        "$APP_ID" 2>/dev/null | grep -q '(true,'
}

smoke_run() {
    local root="$1"
    local display="${DISPLAY:-:0}"
    local log="$WORK/smoke-run.log"
    local timeout_pid detected=0 rc=0 i alive
    local dbus_status=0
    dbus_name_owned || dbus_status=$?
    if [ "$dbus_status" -eq 0 ]; then
        die "another MLNCommander instance already owns $APP_ID on the session bus; close it before the smoke test"
    fi

    info "smoke: running the app for at most ${SMOKE_TIMEOUT}s on DISPLAY=$display"
    DISPLAY="$display" timeout "$SMOKE_TIMEOUT" "$root/AppRun" >"$log" 2>&1 &
    timeout_pid=$!

    for ((i = 0; i < SMOKE_TIMEOUT * 2; i++)); do
        alive=0
        kill -0 "$timeout_pid" 2>/dev/null && alive=1
        if [ "$alive" -eq 0 ]; then
            break
        fi
        if dbus_name_owned; then
            detected=1
            break
        fi
        sleep 0.5
    done

    wait "$timeout_pid" || rc=$?

    if [ "$detected" -eq 1 ]; then
        info "smoke: the app acquired $APP_ID on the session bus and stayed up (its window was activated)"
        info "smoke: run log follows"
        sed 's/^/    /' "$log"
        return 0
    fi

    printf 'smoke: run log follows\n' >&2
    sed 's/^/    /' "$log" >&2
    if grep -qi 'Traceback' "$log"; then
        die "smoke test failed: the application raised an exception"
    fi
    if [ "$dbus_status" -eq 2 ]; then
        die "smoke test inconclusive: gdbus is unavailable so activation could not be confirmed (exit code $rc)"
    fi
    die "smoke test failed: the application never activated $APP_ID (exit code $rc)"
}

if [ "$SKIP_SMOKE" -eq 1 ]; then
    warn "smoke test skipped on request (--skip-smoke)"
else
    smoke_dir="$WORK/smoke"
    mkdir -p "$smoke_dir"
    info "smoke: extracting the AppImage to a random path"
    (
        cd "$smoke_dir"
        "$OUTPUT" --appimage-extract >/dev/null
    ) || die "the produced AppImage cannot extract itself"
    smoke_root="$smoke_dir/squashfs-root"
    [ -x "$smoke_root/AppRun" ] || die "extracted AppImage has no executable AppRun"

    info "smoke: checking that imports resolve from the bundled tree"
    smoke_imports "$smoke_root" || die "smoke test failed: bundled imports are not self-contained"

    smoke_run "$smoke_root" || die "smoke test failed"
fi

# ---------------------------------------------------------------------------
# Summary.
# ---------------------------------------------------------------------------

cat <<EOF

AppImage:  $OUTPUT
Size:      $size_human ($size_bytes bytes)
Version:   $VERSION
Arch:      $ARCH
Mode:      $( [ "$BUNDLE_GTK" -eq 1 ] && echo "Python + site-packages + GTK4 + typelibs" || echo "Python + site-packages, GTK4 and typelibs from the host" )

Host still needs:
  - an X11 display (DISPLAY=:0 was used for the smoke test); Tk queries the
    screen size at startup
  - GTK 4 with matching GObject-introspection typelibs$( [ "$BUNDLE_GTK" -eq 1 ] && echo " (bundled copy is build-machine specific)" || echo "" )
  - libtk8.6 / libtcl8.6
  - glibc at least as new as the build machine's
EOF
if [ "$GI_BUNDLED" -eq 1 ]; then
    cat <<EOF
  - CAVEAT: GTK4 and its typelibs are bundled from the build machine. This
    artifact is not portable to distributions with another glibc or GTK ABI.
EOF
fi
