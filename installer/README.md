# Linux installer for XC2 NS2 Recomp

Download `xc2-ns2-recomp-install.desktop` from
<https://github.com/TwistTsai/xc2-ns2-recomp/releases/latest/download/xc2-ns2-recomp-install.desktop> and open it in
Desktop Mode. It downloads the latest installer script from the fork's latest GitHub release (with a raw `main` fallback),
then runs it. A browser may save the file as `...desktop.download`: remove the `.download`.

The installer uses zenity dialogs when available; on a desktop without zenity it opens a terminal window. Over SSH, or
with `--text`, run `python3 installer/xc2_install.py` in a terminal.

## What it does

1. Asks where the game goes (`~/Games/xc2-ns2-recomp` by default), or reuses an existing installation found in
   `launcher.json`.
2. Downloads the newest Linux package `XC2-package-dist-<version>-linux-x64.tar.gz` from the fork's releases, verifies
   GitHub's SHA-256 digest, and unpacks it safely. If no full package is published, it installs the newest standalone
   `xc2-launcher.AppImage` instead and explains that a full package is still required to build the game.
3. Calls the launcher's headless `--status` command to check the install.
4. Offers to add `xc2_boot.exe` to Steam with `--add-to-steam --before-setup --close-steam` (Steam closes and restarts).
5. Offers to open the launcher, where you choose your own 3.0.1 dump and press **Set up**.

Running the `.desktop` file again repairs or finishes an earlier run; an existing installation keeps its files.
The download runs one installer at a time through a `flock` lock under `~/.cache/xc2-ns2-recomp-install/`.

## Local packages

To install an unpublished build, put `XC2-package-dist-*-linux-x64.tar.gz` or `xc2-launcher*.AppImage` in a folder and run:

```sh
python3 installer/xc2_install.py --packages /path/to/build --text
```

## Publishing assets for the `.desktop` file

The `.github/workflows/linux.yml` workflow builds the AppImage and deb, tests this installer, uploads the
`xc2-linux-installer` artifact (installer `.desktop`, installer `.py`, AppImage and deb), and offers `publish_release`
when started manually (true by default). Pushes to `main` that touch `launcher/`, `installer/`, or the workflow also
create or update the `linux-latest` release automatically, so the `.desktop` file can install the standalone launcher
directly. When a full `XC2-package-dist-*-linux-x64.tar.gz` is published in the same repository, the installer prefers
that full package automatically.

## Testing

```sh
python3 -m unittest discover -s installer/tests -p 'test_*.py' -v
```
