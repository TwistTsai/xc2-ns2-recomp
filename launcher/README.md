# XC2 NS2 recomp launcher

Tauri 2 launcher for this repository's `xc2_boot.exe`. It ships no game files and never writes to your dump. It works on a
checkout of the repository: it finds the checkout from its own location (or Settings, Repository folder), checks your dump, runs
the repository's setup engine (`engine/xc2_setup.py`), writes `nxrt.ini` in the run folder and starts the game.

- Windows build: `npm ci`, then `npm run tauri build -- --no-bundle`; the exe is `src-tauri/target/release/xc2-launcher.exe`.
- Linux build (AppImage): `npm ci`, then
  `npm run tauri build -- --bundles appimage --config '{"bundle":{"active":true}}'`; the file lands in
  `src-tauri/target/release/bundle/appimage/`. `tools/build/make-release-linux.sh` runs this as part of the Linux package.
- Development: `npm run tauri dev`; `cargo test` in `src-tauri` runs the unit tests.
- Setup state is read from what exists on disk (the copied ExeFS, the lifted libraries, `xc2_boot.exe`, the shader cache and
  the install manifest), so a paused setup continues where it stopped. The full log is `setup/setup.log` in a package
  install and `work/setup.log` in a checkout.
- On Linux the launcher starts `xc2_boot.exe` (a Windows PE) through Steam's Proton, `umu-run`, or Wine. Settings > Runner
  accepts a custom command; Proton/Wine prefixes live under `~/.local/share/xc2-ns2-recomp/` (or
  `RECOMPLAUNCHER_DATA` when RecompLauncher starts the launcher). The Play page also offers **Add to Steam**.
- The icon is drawn by `icon/make_icon.py` (no outside artwork); `npx tauri icon icon/icon.png -o src-tauri/icons` makes the sizes.
- Headless commands for scripts and the Desktop installer: `--status` prints one JSON line with the install layout,
  setup state, executable path state and Steam shortcut ids; `--add-to-steam --before-setup --close-steam` adds or
  refreshes the Steam shortcut even before `xc2_boot.exe` is built. Both lines carry `event: end` and `api: 1`.
