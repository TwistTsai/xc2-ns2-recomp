Xenoblade Chronicles 2 - Switch 2 Edition (3.0.1), static recompilation for Linux x86_64
======================================================================================

Release @VERSION@ - what changed in this version is in RELEASE-NOTES.md next to this
file (English and Chinese).

This folder is the *player package* for Linux (SteamOS / Steam Deck Desktop Mode,
Ubuntu and other x86_64 distributions). It contains no game files: xc2_boot.exe is
built on your machine from your own dump, and the shaders are translated from it.
xc2_boot.exe is a Windows program; Proton, umu-run or Wine runs it.

Start here
----------
1. Extract this tarball and run  xc2-launcher.AppImage  (chmod +x it if your file
   manager did not keep the bit).
2. "Game files": pick the folder that holds exefs/ and romfs/, or press .nup and
   pick a package you made; then press "Use these game files".
3. Press "Set up". It takes 8-15 minutes on a Steam Deck (537 translation units,
   then about 12,150 shader programs). The step list and the log move the whole
   time; it is not hung.
4. Press "Play" (or press "Add to Steam" first to launch it from Steam / Game Mode).

Running xc2_boot.exe
--------------------
The launcher starts xc2_boot.exe through Steam's Proton when Steam is installed,
else through umu-run, else through Wine. Set another command in Settings > Runner
(a custom command is split like a shell: e.g.
"/path/to/Proton - Experimental/proton" waitforexitandrun).
Proton and Wine prefixes are kept under ~/.local/share/xc2-ns2-recomp/ (or under
RECOMPLAUNCHER_DATA when RecompLauncher started the launcher).

What is in here
---------------
The first time you run the launcher it moves the program files it came with into
app/ and leaves everything else where it is. That is the layout from then on:
program files in app/, your own files at the root.

  app/tools/python/bin/python3   Python 3.13 with the lifter and its packages
  app/tools/build/zig/zig        the cross compiler that builds the game
  app/tools/spirv_harness        translates the game's shaders (self-contained)
  app/tools/shader-cache         archive scan and cache builder
  app/tools/cxxfilt              optional symbol demangler for crash reports
  app/tools/report.py            packs the log and the settings into a report zip
  app/runtime/                   the recompiler runtime (NVN/NVN2 -> Vulkan)
  app/engine/                    the setup engine (xc2_setup.py) and its settings
  app/xc2/                       the module lists and the stub sources the lift reads
  app/third_party/               the recompiler's headers

  xc2-launcher.AppImage          the launcher: game files, set up, play, settings
  xc2_boot.exe                   built by Set up (the recompiled game, a Windows PE)
  fonts/                         the face the launcher and the overlay draw with
  licenses/                      our licence and every third-party one, per tool

An update replaces app/ as a whole, and swaps the launcher, README.txt,
RELEASE-NOTES.md, fonts/ and licenses/ one file at a time. Your save, your mods,
your shader cache and your dump stay where they are: an upgrade does not touch
them.

Update through the launcher's About page. If you extract a newer tarball over this
folder instead, the launcher notices PAYLOAD-VERSION on the next start and replaces
app/ with the new files.

The other file on the release page
----------------------------------
  XC2-package-dist-@VERSION@-linux-x64.tar.gz  THIS: what you download to play
  xc2-launcher-@VERSION@-src.zip               the launcher's Rust/JS source, for
                                               people who want to read or build it

If something goes wrong
-----------------------
Run this from the install folder and attach the zip it prints to the issue:

  app/tools/python/bin/python3 app/tools/report.py

It starts the game once with the diagnostics on, then packs the log, the
validation output and your settings into work/reports/report-<stamp>.zip.

Your own files
--------------
An update never reads, moves or deletes anything in this list.

  save/                       your save data
  shader_cache/               translated shaders (rebuilt from your dump)
  build/                      what Set up generates: the lift, the objects, the
                              patched exefs, the install manifest
  mods/                       mods, in the emulator layout
  game/                       your dump, where you pointed the launcher
  exefs/ romfs/               the links Set up makes to it
  work/                       scratch: reports, prefill logs
  work/logs/                  play logs, one per session
  setup/                      the setup's own state and logs
  nxrt.ini controls.ini       the runtime settings and your pad mapping
  nxrt.log                    the runtime log of the last session
  setup/setup.log             the log of the last Set up

Every path here is relative to this folder, so the whole thing can be moved or
renamed and the game still finds its saves.

Licences: licenses/ (including the bundled Python PSF licence and the third-party
notices).
