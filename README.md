<!-- SPDX-FileCopyrightText: 2025 Mel0nABC

 SPDX-License-Identifier: MIT -->
# MlnCommander: Your file manager to increment your limits

<img src="/images/banner.jpg" alt="Main banner" width="100%" height="auto">

MlnCommander is a dual-window file explorer that uses hotkeys to perform actions and save time from tedious double-clicking. It offers customizable colors and directory options. You can copy, move, create directories, create office files, and duplicate the current directory in the other explorer.

## Motivation

This started as a project to learn Python. Then, I searched for a native graphical environment for Linux and found Gtk. I realized I could adapt it to my needs, since despite excellent similar programs, I had specific needs, such as image previews.


## Requeriments

- python >= 3.13.7
- tk >= 8.6.16
- gtk4  > 4.10
- pango >= 1:1.56.4
- mailcap >= 2.1.54
- 7zip >= 25.01
- libportal >= 0.9.1
- libportal-gtk4 >= 0.9.1


## Installation

- git clone https://github.com/Mel0nABC/mlncommander
- cd mlncommander
- python -m venv venv
- source venv/bin/activate.fish | source venv/bin/activate.csh | source venv/bin/activate
- pip install -r requirements.txt
- ./venv/bin/python App.py

## AppImage

The repository carries a reproducible, rootless build script:

- `./packaging/build_appimage.sh`

The artifact lands at `packaging/out/mlnCommander_v<version>.AppImage`. The version
comes from `git describe --tags`, so a clean tag `v1.05` produces
`mlnCommander_v1.05.AppImage` (the same naming as the published releases) and a
commit after that tag produces `mlnCommander_v1.05-1-g6eaddc0.AppImage`. Use
`--output-dir DIR` to write it somewhere else.

The build needs the virtualenv from the Installation section (`venv/bin/python`
with PyGObject from the distribution) and `appimagetool` in `PATH`. Add `--clean`
to remove the `mlnCommander_v*.AppImage` files already in the output directory
before building, so repeated builds leave one artifact. It downloads
nothing, uses no root, assembles the AppDir in a temporary directory that it
removes on exit, and refuses to start if `appimagetool` is missing.

What the AppImage bundles: the application code (App.py, controls, entity,
utilities, views, icons, images, css, locales, files, LICENSE, LICENSES,
CHANGELOG), a relocated Python interpreter with its standard library, and the
virtualenv's site-packages. No path from the build machine's virtualenv survives
into the artifact: `AppRun` sets `PYTHONHOME` to the directory the AppImage is
mounted at, so the bundled interpreter always runs the bundled `App.py`.

What the host must still provide:

- an X11 display (XWayland is fine): the app queries the screen size through Tk
  while building the window, and Tk needs X11;
- the GTK 4 runtime with its GObject-introspection typelibs for the GTK version
  the virtualenv's PyGObject was built against (`gtk4` on Arch;
  `libgtk-4-1` plus `gir1.2-gtk-4.0` on Debian/Ubuntu);
- `libtk8.6` and `libtcl8.6`;
- glibc at least as new as the one used for the build, so an artifact built on
  Arch usually will not start on an older distribution.

For a more self-contained artifact, `--bundle-gtk` also copies `libgtk-4.so.1`
and the `girepository-1.0` typelib directory into the AppImage. That variant
works when the host has a compatible glibc and the same GTK ABI generation as
the build machine; it is **not** portable across distributions, because GTK and
its typelibs are version-locked to each other and to the libc they were built
against.

At the end the script smoke-tests the result: it extracts the AppImage to a
random temporary path, proves that every third-party import resolves from the
bundled tree and not from the repository's `venv`, and runs the app for at most
25 seconds on `DISPLAY` (default `:0`), confirming it registers
`com.mel0n.mlncommander` and stays up. `--skip-smoke` exists for headless CI, and
`--help` lists every option.

## Download

[Download AppImage v1.04.1](https://github.com/Mel0nABC/mlncommander/releases/download/v1.04.1/mlnCommander_v1.04.1.AppImage)


## Licenses

MlnCommander attempts to comply with the SPDX specifications and generally uses the MIT license.

In the LICENSES folder, you'll find several types of licenses, depending on whether you're using a third-party utility.