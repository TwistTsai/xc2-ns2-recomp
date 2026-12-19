import hashlib
import io
import json
import os
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import xc2_install as xi  # noqa: E402

# A stand-in launcher: records its arguments and display, and answers like the real headless commands.
LAUNCHER = r"""#!/bin/sh
here=$(dirname "$0")
echo "$* DISPLAY=${DISPLAY-unset} WAYLAND_DISPLAY=${WAYLAND_DISPLAY-unset}" >> "$here/calls"
case "$1" in
--status)
    [ -e "$here/old" ] && exit 1
    busy=null; [ -e "$here/busy" ] && busy='"game"'
    built=false; [ -e "$here/built" ] && built=true
    ids='[]'; [ -e "$here/in-steam" ] && ids='[7]'
    pkg=true; [ -e "$here/standalone" ] && pkg=false
    echo "{\"event\":\"end\",\"api\":1,\"state\":\"done\",\"package\":$pkg,\"busy\":$busy,\"setup_complete\":$built,\"steam_shortcuts\":$ids}" ;;
--add-to-steam)
    : > "$here/in-steam"
    echo '{"event":"end","api":1,"state":"done","message":"Added.","steam_shortcuts":[7]}' ;;
*) : > "$here/opened" ;;
esac
"""

STANDALONE_LAUNCHER = LAUNCHER.replace("pkg=true;", "pkg=false;")


def script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


def package(folder, name="xc2-ns2-recomp-9.9.9", extra=(), links=()):
    path = folder / "XC2-package-dist-9.9.9-linux-x64.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        files = [
            (f"{name}/xc2-launcher.AppImage", LAUNCHER, 0o755),
            (f"{name}/engine/xc2_setup.py", "# setup\n", 0o644),
            (f"{name}/runtime/xc2_rt.dll", "runtime\n", 0o644),
            (f"{name}/tools/python/bin/python3", "python\n", 0o755),
        ]
        for member, text in extra:
            files.append((member, text, 0o755))
        for member, text, mode in files:
            data = text.encode()
            info = tarfile.TarInfo(member)
            info.size, info.mode = len(data), mode
            tar.addfile(info, io.BytesIO(data))
        for member, target in links:
            info = tarfile.TarInfo(member)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tar.addfile(info)
    return path


def appimage(folder, name="xc2-launcher.AppImage", text=STANDALONE_LAUNCHER):
    path = folder / name
    script(path, text)
    return path


class Answers:
    """A terminal that answers from a list, and keeps what it was asked and told."""

    def __init__(self, *answers):
        self.answers, self.asked, self.told = list(answers), [], []
        self.terminal = xi.Terminal(self.read, self.told.append)

    def read(self, question):
        self.asked.append(question)
        if not self.answers:
            raise EOFError
        return self.answers.pop(0)

    def text(self):
        return "\n".join(self.told)


class Temp(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)


class Packages(Temp):
    def test_package_is_unpacked_whole(self):
        dest = self.root / "game"
        xi.unpack_package(package(self.root), dest)
        self.assertTrue(xi.is_install(dest))
        self.assertTrue(os.access(dest / "xc2-launcher.AppImage", os.X_OK))
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".xc2")], [])

    def test_package_that_reaches_outside_or_links_is_refused(self):
        cases = [
            ("..", [("../escaped", "x")], []),
            ("..", [("xc2-ns2-recomp-9.9.9/../../escaped", "x")], []),
            ("..", [("/escaped", "x")], []),
            ("..", [("other-folder/file", "x")], []),
            ("..", [], [("xc2-ns2-recomp-9.9.9/escape", "/etc/passwd")]),
        ]
        for index, (dummy, extra, links) in enumerate(cases):
            with self.subTest(index=index):
                archive = package(self.root, extra=extra, links=links)
                dest = self.root / f"game-{index}"
                with self.assertRaises(xi.Stop):
                    xi.unpack_package(archive, dest)
                self.assertFalse(dest.exists())
                self.assertFalse((self.root / "escaped").exists())
                archive.unlink()

    def test_folder_with_files_is_not_replaced(self):
        dest = self.root / "game"
        dest.mkdir()
        (dest / "mine").write_text("keep")
        with self.assertRaises(xi.Stop):
            xi.unpack_package(package(self.root), dest)
        self.assertEqual((dest / "mine").read_text(), "keep")

    def test_not_a_package_is_refused(self):
        archive = self.root / "XC2-package-dist-9.9.9-linux-x64.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            data = b"hello"
            info = tarfile.TarInfo("xc2-ns2-recomp-9.9.9/README.txt")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        with self.assertRaises(xi.Stop):
            xi.unpack_package(archive, self.root / "game")
        self.assertFalse((self.root / "game").exists())

    def test_standalone_appimage_installs(self):
        source = appimage(self.root, "xc2-launcher_0.4.1_amd64.AppImage")
        dest = self.root / "standalone"
        xi.install_appimage(source, dest)
        self.assertTrue(xi.has_launcher(dest))
        self.assertFalse(xi.is_install(dest))
        self.assertTrue(os.access(dest / "xc2-launcher.AppImage", os.X_OK))


class Assets(Temp):
    def test_release_assets(self):
        names = [
            "XC2-package-dist-0.4.1.zip",
            "XC2-package-dist-0.4.1-linux-x64.tar.gz",
            "xc2-launcher.AppImage",
            "xc2-ns2-recomp-install.py",
            "xc2-launcher_0.4.1_amd64.deb",
        ]
        found = xi.release_assets({"assets": [{"name": n} for n in names]})
        self.assertEqual(found["package"]["name"], names[1])
        self.assertEqual(found["launcher"]["name"], names[2])
        self.assertEqual(xi.release_assets({"assets": []}), {"package": None, "launcher": None})

    def test_select_release_scans_all_releases(self):
        releases = [
            {"assets": [{"name": "xc2-launcher.AppImage"}]},
            {"assets": [{"name": "XC2-package-dist-0.5.0-linux-x64.tar.gz"}]},
        ]
        found = xi.select_release(releases)
        self.assertEqual(found["package"]["name"], "XC2-package-dist-0.5.0-linux-x64.tar.gz")
        self.assertEqual(found["launcher"]["name"], "xc2-launcher.AppImage")
        self.assertEqual(xi.select_release([]), {"package": None, "launcher": None})

    def test_local_assets_picks_newest(self):
        old = package(self.root)
        new = self.root / "XC2-package-dist-0.6.0-linux-x64.tar.gz"
        new.write_bytes(b"new")
        old_img = appimage(self.root, "xc2-launcher-old.AppImage")
        new_img = appimage(self.root, "xc2-launcher-new.AppImage")
        now = time.time()
        os.utime(old, (now - 100, now - 100))
        os.utime(old_img, (now - 100, now - 100))
        os.utime(new, (now, now))
        os.utime(new_img, (now, now))
        found = xi.local_assets(self.root)
        self.assertEqual(found["package"], new)
        self.assertEqual(found["launcher"], new_img)


class Downloads(Temp):
    def asset(self, data=b"the package" * 1000, digest=None):
        source = self.root / "source"
        source.write_bytes(data)
        return {"name": "XC2-package-dist-1-linux-x64.tar.gz", "size": len(data),
                "browser_download_url": source.as_uri(),
                "digest": "sha256:" + (digest or hashlib.sha256(data).hexdigest())}

    def test_downloads_and_verifies_and_does_not_fetch_twice(self):
        asset = self.asset()
        calls = []

        def run(argv, **options):
            calls.append(argv)
            return subprocess.run([a for a in argv if a != "--progress-bar"] + ["--silent"], **options)

        into = self.root / "into"
        into.mkdir()
        ui = Answers().terminal
        path = xi.download(asset, into, ui, run)
        self.assertEqual(path.read_bytes(), (self.root / "source").read_bytes())
        xi.download(asset, into, ui, run)
        self.assertEqual(len(calls), 1)
        path.write_bytes(path.read_bytes()[:100])
        self.assertEqual(xi.download(asset, into, ui, run).read_bytes(), (self.root / "source").read_bytes())

    def test_wrong_or_missing_checksum(self):
        into = self.root / "into"
        into.mkdir()
        quiet = lambda argv, **o: subprocess.run(argv + ["--silent"], capture_output=True)
        with self.assertRaisesRegex(xi.Stop, "checksum"):
            xi.download(self.asset(digest="0" * 64), into, Answers().terminal, quiet)
        self.assertEqual(list(into.iterdir()), [])
        asset = self.asset()
        del asset["digest"]
        with self.assertRaisesRegex(xi.Stop, "cannot be verified"):
            xi.download(asset, into, Answers().terminal, quiet)


class WholeRun(Temp):
    """The installer against local packages, a stand-in home folder, and stand-ins for Steam and systemd-run."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(xi, "NEEDED_BYTES", 0)
        patch.start()
        self.addCleanup(patch.stop)
        self.home = self.root / "home"
        self.home.mkdir()
        self.packages = self.root / "packages"
        self.packages.mkdir()
        self.game = self.home / "Games" / "xc2-ns2-recomp"
        self.env = {"HOME": str(self.home), "DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "KDE",
                    "PATH": "/usr/local/bin:/usr/bin:/bin"}
        self.started = []
        steam = self.home / ".steam" / "steam"
        (steam / "userdata" / "123").mkdir(parents=True)
        (steam / "steamapps" / "common" / "Proton Experimental").mkdir(parents=True)
        self._fake_systemd = self.root / "systemd-run"
        self._fake_systemd.write_text("#!/bin/sh\nexit 1\n")
        self._fake_systemd.chmod(0o755)

    def run_cmd(self, argv, **options):
        if argv[0] == "systemd-run":
            return subprocess.CompletedProcess(argv, 1, "", "")
        options.setdefault("env", self.env)
        return subprocess.run(argv, **options)

    def start_cmd(self, argv, **options):
        self.started.append(argv)
        return None

    def install(self, *answers):
        talk = Answers(*answers)
        installer = xi.Installer(talk.terminal, self.home, self.packages, run=self.run_cmd, start=self.start_cmd,
                                 env=self.env)
        installer.go()
        return talk

    def calls(self):
        return (self.game / "calls").read_text().splitlines()

    def test_fresh_install_then_run_again(self):
        package(self.packages)
        talk = self.install("", "y", "y", "y")
        self.assertTrue(xi.is_install(self.game))
        self.assertEqual(self.calls(), [
            "--status DISPLAY=unset WAYLAND_DISPLAY=xc2-installer-no-display",
            "--add-to-steam --before-setup --close-steam DISPLAY=:0 WAYLAND_DISPLAY=unset",
        ])
        self.assertTrue(self.started)
        self.assertEqual(self.started[0][-1], str(self.game / "xc2-launcher.AppImage"))
        self.assertIn("The game is in your Steam library.", talk.text())

        (self.game / "built").touch()
        (self.game / "engine" / "xc2_setup.py").write_text("# newer\n")
        (self.game / "calls").unlink()
        talk = self.install("y", "")
        self.assertEqual((self.game / "engine" / "xc2_setup.py").read_text(), "# newer\n")
        self.assertIn("Its files are left as they are.", talk.text())
        self.assertEqual([c.split()[0] for c in self.calls()], ["--status"])

    def test_standalone_launcher_fallback(self):
        appimage(self.packages, "xc2-launcher.AppImage")
        talk = self.install("", "y", "y")
        self.assertTrue(xi.has_launcher(self.game))
        self.assertFalse(xi.is_install(self.game))
        self.assertEqual([c.split()[0] for c in self.calls()], ["--status"])
        self.assertTrue(self.started)
        self.assertIn("standalone launcher", talk.text())

    def test_existing_standalone_is_upgraded_by_full_package(self):
        self.game.mkdir(parents=True)
        script(self.game / "xc2-launcher.AppImage", STANDALONE_LAUNCHER)
        package(self.packages)
        self.install("y", "y", "n", "n")
        self.assertTrue(xi.is_install(self.game))

    def test_declining_the_game_installs_nothing(self):
        package(self.packages)
        with self.assertRaises(xi.Stop):
            self.install("", "n")
        self.assertFalse(self.game.exists())


class Shipped(unittest.TestCase):
    def test_desktop_file_runs_the_released_script(self):
        text = (HERE / "xc2-ns2-recomp-install.desktop").read_text()
        command = next(line for line in text.splitlines() if line.startswith("Exec="))
        self.assertIn("zenity --error", command)
        self.assertIn(f"https://github.com/{xi.REPO}/releases/latest/download/xc2-ns2-recomp-install.py", command)
        self.assertIn(f"https://raw.githubusercontent.com/{xi.REPO}/main/installer/xc2_install.py", command)
        self.assertIn("Terminal=false", text)
        # characters a desktop entry would need escaped inside the quotes
        for character in "$`\\":
            self.assertNotIn(character, command)

    def test_a_second_launch_leaves_the_first_alone(self):
        text = (HERE / "xc2-ns2-recomp-install.desktop").read_text()
        line = next(line for line in text.splitlines() if line.startswith("Exec="))
        shell, option, command = shlex.split(line[len("Exec="):])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "release.py").write_text(
                "import pathlib, time\n"
                f"root = pathlib.Path({str(root)!r})\n"
                "with open(root / 'runs', 'a') as runs: runs.write('run\\n')\n"
                "while not (root / 'stop').exists(): time.sleep(0.05)\n")
            script(root / "bin" / "zenity", f'#!/bin/sh\necho "$@" >> "{root}/dialogs"\n')
            released = f"https://github.com/{xi.REPO}/releases/latest/download/xc2-ns2-recomp-install.py"
            raw = f"https://raw.githubusercontent.com/{xi.REPO}/main/installer/xc2_install.py"
            local = (root / "release.py").as_uri()
            argv = [shell, option, command.replace(released, local).replace(raw, local)]
            env = {"HOME": temp, "PATH": f"{root}/bin:/usr/bin:/bin"}
            first = subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL)
            try:
                for _ in range(200):
                    if (root / "runs").is_file():
                        break
                    time.sleep(0.05)
                second = subprocess.run(argv, env=env, capture_output=True, timeout=20)
                self.assertEqual(second.returncode, 1)
                self.assertIn("already running", (root / "dialogs").read_text())
            finally:
                (root / "stop").touch()
                first.wait(timeout=20)
            self.assertEqual((root / "runs").read_text(), "run\n")
            self.assertEqual(subprocess.run(argv, env=env, capture_output=True, timeout=20).returncode, 0)


if __name__ == "__main__":
    unittest.main()
