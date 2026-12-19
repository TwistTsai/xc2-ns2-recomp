"""Exercise report creation without launching a game."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import report


class Reports(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(report, "ROOT", tmp.name))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("XC2_REPORT_INPUTS", None)
        os.environ["XC2_RUNNER"] = "true"
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        (self.root / "xc2_boot.exe").touch()
        self.reports = self.root / "work/reports"
        self.reports.mkdir(parents=True)
        (self.reports / "frame-times.csv").write_text("stale")
        (self.root / "xc2_boot_crash.txt").write_text("unrelated")
        (self.root / "launch.env").write_text("NXRT_XC2_FPS=60\nNXRT_LOG=stale")
        self.calls = []

    @staticmethod
    def host_path(value):
        s = str(value)
        return Path(s[2:]) if s.startswith("Z:") else Path(s)

    def intercept(self, argv, cwd, env):
        self.assertEqual(cwd, str(self.root))
        self.assertEqual(argv[argv.index("--log")+1], env["NXRT_LOG"])
        self.assertEqual(argv[argv.index("--link")+1], "host")
        self.host_path(env["NXRT_LOG"]).write_text("fresh")
        self.calls.append((self.host_path(argv[argv.index("--exefs")+1]), env))
        return Mock(poll=lambda: 0)

    def collect(self, *args):
        before = set(self.reports.glob("*.zip"))
        with patch.object(sys, "argv", ["report.py", *args]), patch.object(report.subprocess, "Popen", self.intercept):
            report.main()
        archive, = set(self.reports.glob("*.zip")) - before
        with zipfile.ZipFile(archive) as z:
            self.assertNotIn("xc2_boot_crash.txt", z.namelist())
            return {name: z.read(name) for name in z.namelist()}

    def test_cli(self):
        patched = self.root / "build/exefs-patched"
        patched.mkdir(parents=True)
        (patched / "main").touch()
        self.assertEqual(report.standalone_inputs()[0], str(self.root / "exefs"))
        (patched / "m3_state.json").touch()
        for fps, rate, hz in [(0,0,30), (30,0,30), (60,60,60), (90,90,90), (120,120,120), (240,240,240), (241,60,60)]:
            (self.root / "nxrt.ini").write_text(f'[XC2]\nfps = {fps} ; hi\n[system]\nlanguage="ja"')
            files = self.collect("--no-validation")
            self.assertEqual(files["run.log"], b"fresh")
            self.assertNotIn("frame-times.csv", files)
            exefs, env = self.calls[-1]
            self.assertEqual(exefs, patched)
            self.assertEqual(env["NXRT_SYSTEM_LANGUAGE"], "ja")
            self.assertEqual((env["NXRT_XC2_FPS"], env["NXRT_NVN_PRESENT_INTERVAL_HZ"]), (str(rate), str(hz)))
            if not report.IS_WIN:
                self.assertTrue(env["NXRT_LOG"].startswith("Z:"))
                self.assertIn(str(self.root), env.get("STEAM_COMPAT_MOUNTS", ""))
        self.assertEqual(len({env["NXRT_NVN_FRAME_CSV"] for _, env in self.calls}), len(self.calls))

    def test_launcher(self):
        os.environ["XC2_REPORT_INPUTS"] = json.dumps(["chosen", {"NXRT_XC2_FPS":"90", "NXRT_NVN_PRESENT_INTERVAL_HZ":"90"}])
        original = self.intercept

        def with_csv(argv, cwd, env):
            self.host_path(env["NXRT_NVN_FRAME_CSV"]).write_bytes(b"current\n")
            return original(argv, cwd, env)

        self.intercept = with_csv
        self.assertEqual(self.collect()["frame-times.csv"], b"current\n")
        self.assertEqual(self.calls[0][0], Path("chosen"))
        self.assertNotIn("XC2_REPORT_INPUTS", self.calls[0][1])

    def test_interrupted_frame_csv(self):
        path = self.root / "this-run.csv"
        rows = b"present,start_ms,end_ms,wait_ms,game_fps\r\n1,1.000,2.000,0.000,60.00\r\n"
        path.write_bytes(rows + b"2,3.000,4.000,0.00")
        self.assertIn("unfinished", report.finish_frame_csv(path))
        self.assertEqual(path.read_bytes(), rows)
        self.assertEqual(report.finish_frame_csv(path), "")
        path.write_bytes(b"")
        self.assertTrue(report.finish_frame_csv(path))
        self.assertFalse(path.exists())

    def test_historical(self):
        old = self.root / "old.log"
        old.write_bytes(b"old")
        (self.root / "nxrt.ini").write_text("unrelated")
        files = self.collect("--from-log", str(old))
        self.assertEqual(files["run.log"], b"old")
        self.assertNotIn(b"unrelated", files["environment.txt"])
        self.assertNotIn("frame-times.csv", files)
        self.assertFalse(self.calls)
        with self.assertRaises(SystemExit):
            self.collect("--from-log", str(self.root / "missing.log"))

    def test_linux_paths_and_runner_words(self):
        if report.IS_WIN:
            self.skipTest("Linux path rules")
        self.assertEqual(report.to_game_path("/games/xc2"), "Z:/games/xc2")
        self.assertEqual(report.to_game_path("Z:/already"), "Z:/already")
        self.assertEqual(report.to_game_path("__safe_mode_no_mods__"), "__safe_mode_no_mods__")
        self.assertEqual(report.to_game_path("relative/path"), "relative/path")
        self.assertEqual(report._split_runner(["A=1", "B=/x", "/usr/bin/wine", "run"]),
                         ({"A": "1", "B": "/x"}, ["/usr/bin/wine", "run"]))
        self.assertEqual(report.resolve_runner("/usr/bin/wine"), ["/usr/bin/wine"])
        self.assertEqual(report.resolve_runner("/usr/bin/true"), ["/usr/bin/true"])
        self.assertTrue(report._is_umu(["env", "A=1", "/usr/bin/umu-run"]))
        self.assertTrue(report._is_umu(["env", "-u", "WINEPREFIX", "-i", "umu-run"]))
        self.assertFalse(report._is_umu(["wine"]))

        for key in ("RECOMPLAUNCHER_DATA", "WINEPREFIX", "XDG_DATA_HOME"):
            os.environ.pop(key, None)
        with patch.object(report, "_steam_proton_words", return_value=None), \
                patch.object(report.shutil, "which", side_effect=lambda n: "/u/umu-run" if n == "umu-run" else "/u/wine"):
            self.assertEqual(report.resolve_runner("auto"), ["/u/umu-run"])
            with patch.dict(os.environ, {"RECOMPLAUNCHER_DATA": "/g/recompdata"}):
                self.assertEqual(report.resolve_runner("auto"), ["WINEPREFIX=/g/recompdata/wine", "/u/umu-run"])
