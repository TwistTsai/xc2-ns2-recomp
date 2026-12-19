#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Installs XC2 NS2 recomp on SteamOS and similar Linux systems, in Desktop Mode: the Linux release package (or the
standalone launcher when a full package is not published yet), the Steam shortcut and the launcher. Then opens the
launcher, where the player chooses their game files and builds the game. Every step that changes something asks first.
Running it again finishes or repairs an earlier run: the game's files in an install that is there are left alone.

Python's standard library only. A release carries it as xc2-ns2-recomp-install.py, which
xc2-ns2-recomp-install.desktop downloads and runs.

    xc2_install.py                     from the latest releases
    xc2_install.py --packages DIR      from local package/AppImage files (for testing an unpublished build)
    xc2_install.py --text              in the terminal, also where zenity could show dialogs

A desktop without zenity gets a terminal window.
"""

import argparse
import contextlib
import hashlib
import html
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
from pathlib import Path, PurePosixPath

REPO = "TwistTsai/xc2-ns2-recomp"  # a release replaces it with its own repository
APP_ID = "io.github.weile10000.xc2-ns2-recomp"
APPIMAGE = "xc2-launcher.AppImage"
PACKAGE_END = "-linux-x64.tar.gz"
NEEDED_BYTES = 60 * 10**9  # an install with the game's files unpacked and built
# for the launcher's questions: a launcher too old for its commands then cannot open a window, and ends instead
NO_DISPLAY = "xc2-installer-no-display"


class Stop(Exception):
    """The installer cannot go on; the message says why."""


def plain(text):
    return str(text).strip("\n")


class Terminal:
    """The questions, and what is said, in a terminal. A closed window must not stop the clean-up, so printing never fails."""

    def __init__(self, read=input, write=print):
        self.read, self.write = read, write

    def say(self, text=""):
        with contextlib.suppress(OSError, ValueError):
            self.write(text)

    def alert(self, text):
        """Something that must not be missed."""
        self.say(f"\n{plain(text)}")

    def close(self):
        pass

    def line(self, question):
        try:
            return self.read(question).strip()
        except EOFError:
            raise Stop("No answer: run the installer in a terminal.") from None

    def yes(self, question, default=True):
        while True:
            answer = self.line(f"\n{plain(question)} {'[Y/n]' if default else '[y/N]'} ").lower()
            if not answer:
                return default
            if answer in ("y", "yes", "n", "no"):
                return answer.startswith("y")
            self.say("Type y or n.")

    def choose(self, question, choices, cancel=None):
        """The number of a choice; Enter takes the first."""
        self.say(f"\n{plain(question)}")
        for number, choice in enumerate(choices, 1):
            self.say(f"  {number}. {choice}")
        while True:
            answer = self.line(f"Choose 1-{len(choices)} [1]: ") or "1"
            if answer.isdigit() and 1 <= int(answer) <= len(choices):
                return int(answer)

    def folder(self, default):
        """The folder for the game, as typed."""
        self.say("\nWhere should the game go? If it is installed already, type that folder, so that it is not installed twice.")
        return self.line(f"Folder [{default}]: ").strip("'\"") or str(default)

    @contextlib.contextmanager
    def busy(self, text):
        """Around something that takes a while."""
        self.say(f"\n{plain(text)}")
        yield

    def transfer(self, argv, path, size, name, run):
        """Runs a download of `size` bytes into `path`, showing how far it is. curl's exit code."""
        self.say(f"\nDownloading {name} ({size / 1e6:.0f} MB)")
        return run([*argv, "--progress-bar"]).returncode


class ProgressWindow:
    def __init__(self, process):
        self.process = process

    def send(self, line):
        with contextlib.suppress(OSError, ValueError):
            self.process.stdin.write(line + "\n")
            self.process.stdin.flush()

    def gone(self):
        """Whether the player closed it, or pressed Cancel."""
        return self.process.poll() is not None

    def close(self):
        with contextlib.suppress(OSError, ValueError):
            self.process.stdin.close()
        end(self.process)


def end(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


class Zenity:
    """The same in zenity's dialogs. What is said is shown with the next dialog."""

    TITLE = "XC2 NS2 Recomp installer"
    WIDTH = 560

    def __init__(self, run=subprocess.run, start=subprocess.Popen, pause=time.sleep):
        self.run, self.start, self.pause = run, start, pause
        self.said = []

    def say(self, text=""):
        if plain(text):
            self.said.append(plain(text))

    def _text(self, text=""):
        parts, self.said = [*self.said, plain(text)], []
        # zenity reads its text as markup
        return html.escape("\n\n".join(p for p in parts if p), quote=False)

    def _dialog(self, kind, *arguments, **options):
        """(whether it was accepted, what it printed)."""
        argv = ["zenity", kind, f"--title={self.TITLE}", f"--width={self.WIDTH}", *arguments]
        done = self.run(argv, capture_output=True, text=True, **options)
        if done.returncode not in (0, 1):
            raise Stop(f"A dialog failed: {done.stderr.strip() or done.returncode}")
        return done.returncode == 0, done.stdout.rstrip("\n")

    def alert(self, text):
        self._dialog("--info", f"--text={self._text(text)}")

    def close(self):
        if self.said:
            self.alert("")

    def yes(self, question, default=True):
        extra = [] if default else ["--default-cancel"]
        return self._dialog("--question", "--ok-label=Yes", "--cancel-label=No", *extra, f"--text={self._text(question)}")[0]

    def choose(self, question, choices, cancel=None):
        rows = []
        for number, choice in enumerate(choices, 1):
            rows += ["TRUE" if number == 1 else "FALSE", str(number), choice]
        text = self._text(question)
        while True:
            accepted, picked = self._dialog("--list", "--radiolist", f"--text={text}", "--column=", "--column=Number",
                                            "--column=Choice", "--hide-column=2", "--print-column=2", "--hide-header",
                                            "--height=360", *rows)
            if not accepted:
                if cancel is None:
                    raise Stop("Stopped. Run the installer again to finish.")
                return cancel
            if picked.isdigit() and 1 <= int(picked) <= len(choices):
                return int(picked)

    def folder(self, default):
        while True:
            choice = self.choose("Where should the game go?",
                                 [str(default), "Another folder, or the one the game is installed in already"])
            if choice == 1:
                return str(default)
            accepted, picked = self._dialog("--file-selection", "--directory")
            if accepted and picked:
                folder = Path(picked)
                with contextlib.suppress(OSError):
                    # a drive or a games folder: the game gets a folder of its own in it
                    if not is_install(folder) and not has_launcher(folder) and any(folder.iterdir()):
                        folder = folder / "xc2-ns2-recomp"
                return str(folder)

    def _window(self, text, *arguments):
        argv = ["zenity", "--progress", f"--title={self.TITLE}", f"--width={self.WIDTH}", "--text=Please wait", *arguments]
        window = ProgressWindow(self.start(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           text=True))
        # on stdin, as a long text may contain backslashes; one line, in which zenity reads \n as a new one
        text = html.escape(plain(text), quote=False).replace("\\", "\\\\").replace("\n", "\\n")
        window.send(f"# {text}")
        return window

    @contextlib.contextmanager
    def busy(self, text):
        window = self._window(text, "--pulsate", "--no-cancel")
        try:
            yield
        finally:
            window.close()

    def transfer(self, argv, path, size, name, run):
        window = self._window(f"Downloading {name}", "--percentage=0")
        download = None
        try:
            download = self.start([*argv, "--silent"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            while download.poll() is None:
                have = path.stat().st_size if path.is_file() else 0
                window.send(f"# Downloading {name}: {have / 1e6:.0f} of {size / 1e6:.0f} MB")
                # 100 would tell zenity it has finished
                window.send(str(min(99, have * 100 // size) if size else 0))
                if window.gone():
                    raise Stop("The download was cancelled. Run the installer again to continue it.")
                self.pause(0.5)
            return download.returncode
        finally:
            if download is not None:
                end(download)
            window.close()


def payload_engine(folder):
    folder = Path(folder)
    return any((root / "engine" / "xc2_setup.py").is_file() for root in (folder, folder / "app"))


def has_launcher(folder):
    return (Path(folder) / APPIMAGE).is_file()


def is_install(folder):
    """A full release package's folder: the AppImage and the setup engine."""
    folder = Path(folder)
    return has_launcher(folder) and payload_engine(folder)


def read_json(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def end_line(output):
    """A launcher command's last line, or None when it gave none (a launcher without the command)."""
    for line in reversed(output.splitlines()):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and value.get("event") == "end" and value.get("api") == 1:
            return value
    return None


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def release_assets(release):
    """{"package": asset or None, "launcher": asset or None} of a GitHub release's answer."""
    assets = [a for a in (release.get("assets") or []) if isinstance(a, dict) and a.get("name")]
    names = [(a, str(a["name"])) for a in assets]

    package = next((a for a, n in names if n.startswith("XC2-package-dist-") and n.endswith(PACKAGE_END)), None)
    if package is None:
        package = next((a for a, n in names if n.startswith("XC2-") and n.endswith(PACKAGE_END)), None)
    launcher = next((a for a, n in names if n.startswith("xc2-launcher") and n.endswith(".AppImage")), None)
    if launcher is None:
        launcher = next((a for a, n in names if n.endswith(".AppImage")), None)
    return {"package": package, "launcher": launcher}


def select_release(releases):
    """The newest full Linux package and standalone launcher across GitHub's release list."""
    package = launcher = None
    for release in releases:
        if not isinstance(release, dict):
            continue
        found = release_assets(release)
        if package is None:
            package = found["package"]
        if launcher is None:
            launcher = found["launcher"]
    return {"package": package, "launcher": launcher}


def local_assets(folder):
    """The newest full package and standalone AppImage in a local folder."""
    folder = Path(folder)

    def newest(patterns):
        found = []
        for pattern in patterns:
            found.extend(folder.glob(pattern))
        found = sorted({p for p in found if p.is_file()}, key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
        return found[0] if found else None

    return {
        "package": newest(("XC2-package-dist-*-linux-x64.tar.gz", "XC2-*-linux-x64.tar.gz")),
        "launcher": newest(("xc2-launcher*.AppImage", "*.AppImage")),
    }


def download(asset, folder, ui, run=subprocess.run):
    """The asset, downloaded into `folder` and checked against GitHub's SHA-256 of it. A part file is continued."""
    name = Path(asset["name"]).name
    digest = str(asset.get("digest") or "")
    if not digest.startswith("sha256:") or len(digest) != len("sha256:") + 64:
        raise Stop(f"GitHub lists no checksum for {name}, so it cannot be verified.")
    want, size = digest[len("sha256:"):].lower(), int(asset.get("size") or 0)
    path = Path(folder) / name
    have = path.stat().st_size if path.is_file() else 0
    if have > size or (have == size and have and sha256_file(path) != want):
        path.unlink()
        have = 0
    if not (have and have == size):
        argv = ["curl", "--fail", "--location", "--show-error", "--retry", "3", "--continue-at", "-", "--output", str(path),
                asset["browser_download_url"]]
        if ui.transfer(argv, path, size, name, run):
            raise Stop(f"The download of {name} failed. Run the installer again to continue it.")
    if sha256_file(path) != want:
        path.unlink()
        raise Stop(f"{name} does not match its checksum and was deleted. Run the installer again.")
    return path


def _inside(name):
    path = PurePosixPath(name)
    return not path.is_absolute() and ".." not in path.parts and path.parts != ()


def unpack_package(archive, dest):
    """Unpacks the release's tarball as the folder `dest`, which is not there or is empty. All of it or nothing."""
    dest = Path(dest)
    stage = Path(tempfile.mkdtemp(prefix=".xc2-unpack-", dir=dest.parent))
    try:
        with tarfile.open(archive) as tar:
            members = tar.getmembers()
            tops = {PurePosixPath(m.name).parts[0] for m in members if _inside(m.name)}
            if len(tops) != 1 or not all(_inside(m.name) and (m.isfile() or m.isdir()) for m in members):
                raise Stop(f"{Path(archive).name} is not an XC2 Linux package.")
            safer = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
            tar.extractall(stage, members=members, **safer)
        top = stage / tops.pop()
        if not is_install(top):
            raise Stop(f"{Path(archive).name} is not an XC2 Linux package.")
        (top / APPIMAGE).chmod(0o755)
        if dest.is_dir():
            dest.rmdir()  # fails if something appeared in it
        top.rename(dest)
    except (OSError, tarfile.TarError) as e:
        raise Stop(f"Cannot unpack into {dest}: {e}") from None
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def install_appimage(archive, folder):
    """Installs a standalone launcher AppImage into an empty or launcher-only folder."""
    folder = Path(folder)
    if folder.exists():
        if not folder.is_dir():
            raise Stop(f"{folder} is not a folder.")
        contents = list(folder.iterdir())
        if any(p.name != APPIMAGE for p in contents):
            raise Stop(f"{folder} has other files in it. Choose a new or empty folder, or the one the game is installed in.")
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / APPIMAGE
    source = Path(archive)
    if source.resolve() != dest.resolve():
        shutil.copy2(source, dest)
    dest.chmod(0o755)


def front_end(text, env, ui_run=subprocess.run):
    """Dialogs on a desktop with zenity, else the terminal."""
    if not text and (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")) and shutil.which("zenity", path=env.get("PATH")):
        return Zenity(ui_run)
    return Terminal()


def in_a_terminal(argv, env, tty):
    """The command that runs the installer again in a terminal window, for a desktop without zenity."""
    if tty or not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return None
    for terminal in (["konsole", "--hold", "-e"], ["gnome-terminal", "--"], ["xdg-terminal-exec"]):
        if shutil.which(terminal[0], path=env.get("PATH")):
            return [*terminal, sys.executable, "-I", str(Path(__file__).resolve()), *argv, "--text"]
    return None


class Installer:
    def __init__(self, ui, home, packages=None, run=subprocess.run, start=subprocess.Popen, env=None):
        self.ui, self.say = ui, ui.say
        self.home = Path(home)
        self.packages = Path(packages).expanduser().resolve() if packages else None
        self.run, self.start = run, start
        self.env = dict(os.environ if env is None else env)
        config_home = Path(self.env.get("XDG_CONFIG_HOME") or (self.home / ".config"))
        if not config_home.is_absolute():
            config_home = self.home / ".config"
        self.config_path = config_home / APP_ID / "launcher.json"
        self.summary = []
        self._release = None

    # ---- what is on this system ----

    def steam_root(self):
        for folder in (".steam/steam", ".local/share/Steam", ".var/app/com.valvesoftware.Steam/.local/share/Steam"):
            if (self.home / folder / "userdata").is_dir():
                return self.home / folder
        return None

    def has_proton(self, steam):
        libraries = [steam]
        with contextlib.suppress(OSError):
            for line in (steam / "steamapps" / "libraryfolders.vdf").read_text(errors="replace").splitlines():
                words = line.split('"')
                if len(words) >= 4 and words[1] == "path":
                    libraries.append(Path(words[3]))
        folders = [library / "steamapps" / "common" for library in libraries]
        for folder in folders + [steam / "compatibilitytools.d"]:
            with contextlib.suppress(OSError):
                if any("proton" in entry.name.lower() and entry.is_dir() for entry in folder.iterdir()):
                    return True
        return False

    # ---- the steps ----

    def release(self):
        """The assets to install: of the latest releases, or the files in --packages."""
        if self._release is None:
            if self.packages:
                if not self.packages.is_dir():
                    raise Stop(f"Not a folder: {self.packages}")
                found = local_assets(self.packages)
                if found["package"] is None and found["launcher"] is None:
                    raise Stop(f"No XC2 Linux package or launcher AppImage in {self.packages}.")
                self._release = found
            else:
                url = f"https://api.github.com/repos/{REPO}/releases?per_page=20"
                done = self.run(["curl", "--fail", "--location", "--silent", "--show-error", "--max-time", "30", "--retry", "2",
                                 "--user-agent", "xc2-installer", "--header", "Accept: application/vnd.github+json", url],
                                capture_output=True, text=True)
                try:
                    answer = json.loads(done.stdout) if done.returncode == 0 else None
                except ValueError:
                    answer = None
                if not isinstance(answer, list):
                    raise Stop(f"Could not get the latest releases from GitHub. {done.stderr.strip()}")
                self._release = select_release(answer)
                if self._release["package"] is None and self._release["launcher"] is None:
                    raise Stop("No release has an XC2 Linux package or launcher AppImage yet. Publish the Linux workflow "
                               "artifact with publish_release, or pass --packages DIR with a local build.")
        return self._release

    def fetch(self, kind, folder):
        """The release's `kind` as a file, downloaded into `folder` if need be. None when the release has none."""
        asset = self.release()[kind]
        if asset is None or self.packages:
            return asset
        return download(asset, folder, self.ui, self.run)

    def choose_folder(self):
        default = self.home / "Games" / "xc2-ns2-recomp"
        saved = read_json(self.config_path)
        for known in (saved.get("game_dir"), saved.get("repo_dir"), default):
            if not known:
                continue
            folder = Path(str(known)).expanduser()
            if not folder.is_absolute() or not (is_install(folder) or has_launcher(folder)):
                continue
            self.say(f"\nThe game is installed in {folder}.")
            if self.ui.yes("Use that install?"):
                return folder
            break
        while True:
            folder = Path(self.ui.folder(default))
            if str(folder) == "~" or str(folder).startswith("~/"):
                folder = self.home / str(folder)[2:]
            if not folder.is_absolute():
                self.say("Type the whole path, starting with / or ~/.")
            elif '"' in str(folder):
                self.say('A folder with a " in its path cannot be added to Steam.')
            elif is_install(folder) or has_launcher(folder):
                return folder
            elif folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
                self.say("That folder has other files in it. Choose a new or empty folder, or the one the game is installed in.")
            else:
                return folder

    def install_game(self, folder):
        parent = folder.parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise Stop(f"Cannot create {parent}: {e}") from None
        assets = self.release()
        needed = NEEDED_BYTES if assets["package"] is not None else 1_000_000_000
        free = shutil.disk_usage(parent).free
        if free < needed:
            short = f"Only {free / 1e9:.0f} GB is free there. This install needs about {needed / 1e9:.0f} GB."
            if not self.ui.yes(f"{short}\nInstall anyway?", default=False):
                raise Stop("Free some space, or choose a folder on another drive.")
        if not self.ui.yes(f"Install the game into {folder}?"):
            raise Stop("Nothing was installed.")
        downloads = parent / ".xc2-ns2-recomp-download"
        downloads.mkdir(exist_ok=True)
        if assets["package"] is not None:
            archive = self.fetch("package", downloads)
            # a standalone launcher previously installed in this folder is replaced by the full package
            backup = None
            if folder.is_dir() and any(folder.iterdir()):
                contents = list(folder.iterdir())
                if not all(p.name == APPIMAGE for p in contents):
                    shutil.rmtree(downloads, ignore_errors=True)
                    raise Stop(f"{folder} has other files in it. Choose a new or empty folder, or the one the game is installed in.")
                backup = downloads / ".previous-launcher.AppImage"
                shutil.move(str(folder / APPIMAGE), str(backup))
            try:
                with self.ui.busy("Unpacking the game"):
                    unpack_package(archive, folder)
            except Stop:
                if backup is not None and backup.is_file():
                    folder.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(backup), str(folder / APPIMAGE))
                shutil.rmtree(downloads, ignore_errors=True)
                raise
            shutil.rmtree(downloads, ignore_errors=True)
            self.summary.append(f"The game is in {folder}.")
        else:
            if assets["launcher"] is None:
                shutil.rmtree(downloads, ignore_errors=True)
                raise Stop("The release has no Linux package or launcher AppImage.")
            archive = self.fetch("launcher", downloads)
            try:
                with self.ui.busy("Installing the launcher"):
                    install_appimage(archive, folder)
            except Stop:
                shutil.rmtree(downloads, ignore_errors=True)
                raise
            shutil.rmtree(downloads, ignore_errors=True)
            self.summary.append(f"The standalone launcher is in {folder}.")
            self.say("\nNo full Linux package is published yet, so only the standalone launcher is installed.")

    def own_scope(self):
        """What goes before a program that must outlive this window (the launcher, and a Steam it restarts): a systemd scope of
        its own, where the session can make one."""
        prefix = ["systemd-run", "--user", "--scope", "--quiet", "--collect"]
        try:
            done = self.run([*prefix, "true"], env=self.env, capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return []
        return prefix if done.returncode == 0 else []

    def launcher(self, folder, *arguments, display=True, timeout=300):
        """The end line of one of the launcher's commands, or None."""
        argv = [str(folder / APPIMAGE), *arguments]
        env = dict(self.env)
        if not display:
            env.pop("DISPLAY", None)
            env["WAYLAND_DISPLAY"] = NO_DISPLAY
        else:
            argv = [*self.own_scope(), *argv]
        try:
            done = self.run(argv, cwd=str(folder), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, errors="replace", timeout=timeout, start_new_session=True)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return end_line(done.stdout)

    def open_launcher(self, folder):
        argv = [*self.own_scope(), str(folder / APPIMAGE)]
        try:
            self.start(argv, cwd=str(folder), env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            self.say(f"The launcher did not start: {e}")

    def add_to_steam(self, folder, status):
        if not status.get("package"):
            self.say("\nA Steam shortcut waits for a full Linux package: the standalone launcher has no game payload yet.")
            return
        added = bool(status.get("steam_shortcuts"))
        if added:
            question, default = "The game is in Steam already. Refresh its shortcut and artwork?", False
        else:
            question, default = "Add the game to Steam?", True
        if not self.ui.yes(f"{question} Steam closes and starts again, so close any game that is running.", default):
            return
        with self.ui.busy("Adding the game to Steam. Steam can take a minute to close."):
            answer = self.launcher(folder, "--add-to-steam", "--before-setup", "--close-steam")
        if answer is None or answer.get("state") != "done":
            self.say((answer or {}).get("message") or "The launcher could not add the game to Steam.")
            self.summary.append("The game was not added to Steam: run this installer again, or use the launcher's Play page.")
            return
        self.say(answer.get("message", ""))
        self.summary.append("The game is in your Steam library.")

    def go(self):
        say = self.say
        say("This installs the XC2 NS2 recomp launcher. It contains no game code or data: you need your own 3.0.1 dump.")
        if "gamescope" in self.env.get("XDG_CURRENT_DESKTOP", "").lower():
            raise Stop("Run the installer in Desktop Mode: it closes Steam, which Game Mode cannot do without.")
        steam = self.steam_root()
        if steam is None:
            say("\nSteam was not found (or nobody has signed in to it), so the Steam step is skipped.")
        elif not self.has_proton(steam):
            say('\nNo Proton was found. Before building, install "Proton Experimental" from your Steam library.')

        folder = self.choose_folder()
        if is_install(folder):
            say("Its files are left as they are. Updates come from the launcher's About page.")
        else:
            if has_launcher(folder):
                say(f"\n{folder} has a standalone launcher. A full Linux package, when available, replaces it.")
            self.install_game(folder)

        with self.ui.busy("Checking the installation"):
            status = self.launcher(folder, "--status", display=False, timeout=120)
        if status is None or status.get("state") != "done":
            say(f"\nThe launcher in {folder} is older than this installer, or does not start.")
            if self.ui.yes("Open it, to update it on its About page?"):
                self.open_launcher(folder)
            raise Stop("Run this installer again after updating.")
        if status.get("busy"):
            what = "The game is running" if status["busy"] == "game" else "The launcher is working on the game"
            raise Stop(f"{what}. Run the installer again when that has finished.")

        if steam is not None:
            self.add_to_steam(folder, status)

        say("\n".join(["\nDone.", *(f"  {line}" for line in self.summary)]))
        if not status.get("setup_complete"):
            if status.get("package"):
                question = ("The game is not built yet: in the launcher, choose your game files and press Set up.\n\n"
                            "Open the launcher now?")
            else:
                question = ("The standalone launcher is ready, but it still needs a full Linux package or a source checkout "
                            "to set up the game.\n\nOpen the launcher now?")
            if self.ui.yes(question):
                self.open_launcher(folder)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description="Installs XC2 NS2 recomp and its Steam shortcut on Linux.")
    parser.add_argument("--packages", metavar="DIR", help="install the Linux package or AppImage files in DIR")
    parser.add_argument("--text", action="store_true", help="ask in the terminal, not in dialogs")
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        print("Run the installer as yourself, not as root: it installs into your home folder.")
        return 1
    ui = front_end(args.text, os.environ)
    if isinstance(ui, Terminal):
        # --text asks for this terminal; without it, a desktop that has no zenity gets one
        window = None if args.text else in_a_terminal(argv, os.environ, sys.stdin is not None and sys.stdin.isatty())
        if window:
            os.execvp(window[0], window)
        ui.say("XC2 NS2 Recomp installer")

    def stop(number, _frame):
        raise KeyboardInterrupt

    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, stop)
    try:
        Installer(ui, Path.home(), args.packages).go()
        ui.close()
    except Stop as e:
        return failed(ui, str(e))
    except KeyboardInterrupt:
        print("\nStopped. Run the installer again to finish.", file=sys.stderr)
        return 130
    except Exception as e:
        traceback.print_exc()
        return failed(ui, f"Something went wrong: {e}\nRun the installer again to finish.")
    return 0


def failed(ui, message):
    with contextlib.suppress(Stop, OSError):
        ui.alert(message)
    return 1


if __name__ == "__main__":
    sys.exit(main())
