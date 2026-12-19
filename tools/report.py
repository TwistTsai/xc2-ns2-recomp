#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
r"""Run the game once with every diagnostic on and pack what it said into one zip.

    app\tools\python\python.exe app\tools\report.py                  run, window, diagnostics on
    app\tools\python\python.exe app\tools\report.py --headless --seconds 30
    app\tools\python\python.exe app\tools\report.py --from-log work\logs\play-....log

A bug report about rendering is worth nothing as prose: the facts that decide a diagnosis are the validation
layer's VUIDs, the capability lines the driver reports, whether the device was lost, and the frame times. This
runs the game with all of them on and writes work\reports\report-<stamp>.zip, which can be attached to an issue
as-is. It never kills a game you started yourself; with --seconds it stops the one it started.

Pure standard library, so the Python that ships in the package runs it. No PowerShell, no .NET.
"""
import argparse
import ctypes
import datetime
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
import time
import zipfile

def resolve_install_root(script_path):
    """Resolve the install/repo root from report.py's location.

    Supports both the #92 phase-2 split package layout (<install>\\app\\tools\\report.py -> <install>)
    and the legacy flat / repo checkout layout (<install>\\tools\\report.py -> <install>).
    """
    parent = os.path.dirname(os.path.dirname(os.path.abspath(script_path)))
    if os.path.basename(parent).lower() == "app" and not os.path.isfile(os.path.join(parent, "xc2_boot.exe")):
        outer = os.path.dirname(parent)
        if os.path.isdir(outer):
            return outer
    return parent


ROOT = resolve_install_root(__file__)

VUID_RE = re.compile(r"(VUID-[A-Za-z0-9_-]+|Undefined-Value-[A-Za-z]+)")

IS_WIN = sys.platform == "win32"
# Environment values the Windows runtime reads as paths: they must be given as the game sees them
# (host paths on Windows, Z:/... under Wine/Proton), while the Python side keeps using host paths.
GAME_PATH_ENV = (
    "NXRT_FS_EXEFS", "NXRT_FS_MODS", "NXRT_FS_ROMFS", "NXRT_FS_SAVE_DIR", "NXRT_INI",
    "NXRT_LAUNCHER_DIR", "NXRT_LOG", "NXRT_NVN_FRAME_CSV", "NXRT_NVN_BC7_CACHE",
    "NXRT_NVN_SHADER_CACHE", "NXRT_NVN_DUMP_MISSING", "NXRT_NVN_HOT_STATE_FILE",
    "NXRT_NVN_SKIP_FS_FILE", "NXRT_NVN_SHOT_DIR", "NXRT_NVN_DUMP_INT_OUT",
    "NXRT_DLSS_HOT_FILE", "NXRT_GFX_SCREENSHOT", "NXRT_ALBUM_DIR", "NXRT_FATAL_REPORT_PATH",
    "NXRT_PL_FONT_DIR", "NXRT_PROMPTS_DIR", "NXRT_AUDIO_WAV_DUMP", "NXRT_TEX_OVERRIDE_DIR",
    "NXRT_FILM_DUMP", "NXRT_FS_TRACE_STACK_FILE", "NXRT_AOC_DIR",
)


def to_game_path(path):
    """A host path as xc2_boot.exe (a Windows binary) sees it: native on Windows, Z:/... for absolute
    paths on Linux. Relative paths (including __safe_mode_no_mods__) stay exactly as given."""
    s = str(path).replace("\\", "/")
    if IS_WIN or s.startswith(("Z:", "z:")) or not s.startswith("/"):
        return s
    return "Z:" + s


def _vdf_values(text, key):
    quoted = '"%s"' % key
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith(quoted):
            continue
        rest = s[len(quoted):].strip()
        if len(rest) >= 2 and rest[0] == '"' and rest[-1] == '"':
            out.append(rest[1:-1].replace("\\\\", "\\"))
    return out


def _steam_proton_words():
    home = os.environ.get("HOME")
    if not home:
        return None
    home_p = Path(home)
    launcher = _launcher_data()
    if launcher:
        data = launcher / "proton"
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        base = Path(xdg) if xdg and os.path.isabs(xdg) else home_p / ".local" / "share"
        data = base / "xc2-ns2-recomp" / "proton"
    root = libs = None
    for rel in (".local/share/Steam", ".steam/steam", ".steam/root",
                ".var/app/com.valvesoftware.Steam/.local/share/Steam"):
        cand = home_p / rel
        if not cand.exists():
            continue
        try:
            cand = cand.resolve(strict=True)
        except OSError:
            continue
        vdf = cand / "steamapps" / "libraryfolders.vdf"
        if not vdf.is_file():
            continue
        root = cand
        libs = []
        for raw in [str(cand)] + _vdf_values(vdf.read_text(encoding="utf-8", errors="replace"), "path"):
            try:
                lib = Path(raw).resolve(strict=True)
            except OSError:
                continue
            if (lib / "steamapps").is_dir() and lib not in libs:
                libs.append(lib)
        break
    if root is None:
        return None
    override = os.environ.get("PROTON_DIR")
    if override:
        pdir = Path(override) if (Path(override) / "proton").is_file() else None
    else:
        found = []
        for lib in libs:
            common = lib / "steamapps" / "common"
            if not common.is_dir():
                continue
            for entry in common.iterdir():
                if entry.name.startswith("Proton") and (entry / "proton").is_file():
                    found.append(entry)
        pdir = None
        if found:
            def rank(entry):
                if "Experimental" in entry.name:
                    return (2, [])
                nums = [int(x) for x in re.findall(r"\d+", entry.name)]
                return (1 if nums else 0, nums)
            pdir = max(found, key=rank)
    if pdir is None:
        return None
    data.mkdir(parents=True, exist_ok=True)
    words = ["STEAM_COMPAT_DATA_PATH=%s" % data,
             "STEAM_COMPAT_CLIENT_INSTALL_PATH=%s" % root]
    manifest_p = pdir / "toolmanifest.vdf"
    manifest = manifest_p.read_text(encoding="utf-8", errors="replace") if manifest_p.is_file() else ""
    appids = _vdf_values(manifest, "require_tool_appid")
    if appids:
        for lib in libs:
            acf_p = lib / "steamapps" / ("appmanifest_%s.acf" % appids[0])
            if not acf_p.is_file():
                continue
            dirs = _vdf_values(acf_p.read_text(encoding="utf-8", errors="replace"), "installdir")
            if not dirs:
                continue
            entry = lib / "steamapps" / "common" / dirs[0] / "_v2-entry-point"
            if entry.is_file():
                words.extend([str(entry), "--verb=waitforexitandrun", "--"])
                break
    words.extend([str(pdir / "proton"), "waitforexitandrun"])
    return words


def _launcher_data():
    value = os.environ.get("RECOMPLAUNCHER_DATA")
    return Path(value) if value and os.path.isabs(value) else None


def _wine_prefix():
    if os.environ.get("WINEPREFIX"):
        return None
    data = _launcher_data()
    return data / "wine" if data else None


def _is_umu(words):
    it = iter(words)
    in_env = False
    for w in it:
        if not in_env and w == "env":
            in_env = True
            continue
        if in_env and w in ("-u", "--unset"):
            next(it, None)
            continue
        if not (in_env and w.startswith("-")) and "=" not in w:
            return Path(w).name == "umu-run"
    return False


def resolve_runner(spec=None):
    """Runner words for xc2_boot.exe on Linux (leading KEY=VALUE assignments plus the command)."""
    if IS_WIN:
        return []
    spec = (os.environ.get("XC2_RUNNER", "") if spec is None else spec).strip()
    if spec and spec != "auto":
        if spec == "proton":
            w = _steam_proton_words()
            if w:
                return w
        elif spec in ("umu", "umu-run"):
            found = shutil.which("umu-run")
            if found:
                prefix = _wine_prefix()
                return ([f"WINEPREFIX={prefix}"] if prefix else []) + [found]
        elif spec == "wine":
            found = shutil.which("wine")
            if found:
                prefix = _wine_prefix()
                return ([f"WINEPREFIX={prefix}"] if prefix else []) + [found]
        else:
            return shlex.split(spec)
    w = _steam_proton_words()
    if w:
        return w
    for name in ("umu-run", "wine"):
        found = shutil.which(name)
        if found:
            prefix = _wine_prefix()
            return ([f"WINEPREFIX={prefix}"] if prefix else []) + [found]
    return []


def _split_runner(words):
    env = {}
    i = 0
    while i < len(words):
        w = words[i]
        if "=" in w:
            k, v = w.split("=", 1)
            if k and "/" not in k:
                env[k] = v
                i += 1
                continue
        break
    return env, words[i:]


def _container_mounts(dirs):
    home = Path(os.environ["HOME"]).resolve() if os.environ.get("HOME") else None
    shared = (Path("/mnt"), Path("/media"), Path("/run/media"))
    kept = []
    for d in dirs:
        try:
            d = d.resolve()
        except OSError:
            pass
        s = str(d)
        if not s.startswith("/") or ":" in s:
            continue
        if any(d == sh or sh in d.parents for sh in shared):
            continue
        if home is not None and (d == home or home in d.parents):
            continue
        if any(d == k or k in d.parents for k in kept):
            continue
        kept = [k for k in kept if not (k == d or d in k.parents)]
        kept.append(d)
    return ":".join(str(p) for p in kept) if kept else None


def read_env(path):
    env = {}
    if os.path.isfile(path):
        for line in Path(path).read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def standalone_inputs():
    """CLI fallback when the launcher has not supplied resolved Play inputs."""
    root = Path(ROOT)
    env = read_env(root / "launch.env")
    ini = root / "nxrt.ini"
    values = {}
    group = ""
    if ini.is_file():
        for line in ini.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
            line = line.strip()
            if line.startswith("[") and "]" in line:
                group = line[1:line.index("]")].strip().lower()
            elif "=" in line and not line.startswith(("#", ";")):
                key, value = line.split("=", 1)
                value = value.strip()
                if value.startswith('"') and '"' in value[1:]:
                    value = value.split('"', 2)[1]
                else:
                    value = re.split(r"\s+[;#]", value, 1)[0]
                values.setdefault((group, key.strip().lower()), value.strip())
    lang = values.get(("system", "language"))
    if lang:
        env["NXRT_SYSTEM_LANGUAGE"] = lang
    fps = values.get(("xc2", "fps"), "")
    if fps in ("0", "30"):
        rate, hz = "0", "30"
    else:
        n = int(fps) if re.fullmatch(r"\+?[0-9]{1,10}", fps) else 60
        rate = hz = str(n if 31 <= n <= 240 else 60)
    env.update(NXRT_XC2_FPS=rate, NXRT_NVN_PRESENT_INTERVAL_HZ=hz,
               NXRT_INI=str(ini), NXRT_LAUNCHER_DIR=str(root),
               NXRT_FS_ROMFS=str(root / "game/romfs-301"), NXRT_FS_SAVE_DIR=str(root / "save"),
               NXRT_NVN_SHADER_CACHE=str(root / "shader_cache/spirv"),
               NXRT_NVN_DUMP_MISSING=str(root / "work/missing"))
    if (root / "game/dlc-301").is_dir():
        env["NXRT_AOC_DIR"] = str(root / "game/dlc-301")
    patched = root / "build/exefs-patched"
    use_patch = all((patched / name).is_file() for name in ("main", "m3_state.json"))
    return str(patched if use_patch else root / "exefs"), env


def signature(path):
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size, st.st_ino
    except OSError:
        return None


def finish_frame_csv(path):
    """A timed stop can interrupt a buffered write mid-row. Only touch this run's CSV."""
    if not path.is_file():
        return ""
    with path.open("r+b") as stream:
        size = stream.seek(0, os.SEEK_END)
        if size:
            stream.seek(max(0, size - 1024))
            tail = stream.read()
            if tail.endswith(b"\n"):
                return ""
            # The runtime writes five bounded numeric fields followed by a newline.
            # A complete row is much shorter than this window.
            end = tail.rfind(b"\n")
            if end >= 0:
                stream.truncate(size - len(tail) + end + 1)
                return "Timing CSV: omitted an unfinished final line after the run stopped."
    path.unlink()
    return "Timing CSV: no complete lines recorded."


def run_game(args, out_dir):
    exe = args.exe or os.path.join(ROOT, "xc2_boot.exe")
    if not os.path.isfile(exe):
        sys.exit("no game executable at %s (run Set up first)" % exe)
    log_dir = Path(ROOT) / "work/logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log = str(log_dir / (Path(out_dir).name + ".log"))
    csv = os.path.join(out_dir, "frame-times.csv")
    env = dict(os.environ)
    spec = env.pop("XC2_REPORT_INPUTS", None)
    exefs, inputs = json.loads(spec) if spec else standalone_inputs()
    env.update(inputs)
    if not args.no_validation:
        env["NXRT_GFX_VALIDATION"] = "1"
    env["NXRT_NVN_DS_DEBUG"] = "1"
    env["NXRT_NVN_FS_DEBUG"] = "1"
    runner = resolve_runner()
    runner_env, runner_cmd = _split_runner(runner)
    env.update(runner_env)
    # Steam's container only sees the home folder, /mnt, /media and Steam libraries
    if runner_cmd and "STEAM_COMPAT_MOUNTS" not in env:
        mount_dirs = [Path(ROOT), Path(exefs).parent, Path(exe).parent]
        for key in GAME_PATH_ENV:
            value = env.get(key)
            if value and str(value).startswith("/"):
                mount_dirs.append(Path(value))
        dll = env.get("LSFGVK_DLL_PATH")
        if dll:
            mount_dirs.append(Path(dll).parent)
        mounts = _container_mounts(mount_dirs)
        if mounts:
            env["STEAM_COMPAT_MOUNTS"] = mounts
    if _is_umu(runner_cmd) and "GAMEID" not in env:
        env["GAMEID"] = "0"
    env["NXRT_LOG"] = to_game_path(log)
    env["NXRT_NVN_FRAME_CSV"] = to_game_path(csv)
    for key in GAME_PATH_ENV:
        if env.get(key):
            env[key] = to_game_path(env[key])
    dumps = {folder / name: signature(folder / name)
             for folder in (Path(ROOT), Path(exe).absolute().parent)
             for name in ("xc2_boot_freeze.txt", "xc2_boot_crash.txt", "xc2_boot_devicelost.txt")}
    started = time.time_ns()
    t0 = time.time()
    argv = (runner_cmd if runner_cmd else []) + [
        exe, "--exefs", to_game_path(exefs), "--link", "host",
        "--gfx", "headless" if args.headless else "window", "--log", to_game_path(log)]
    print("running: %s" % " ".join(argv))
    print("close the game when you have seen enough; this packages the run afterwards.")
    p = subprocess.Popen(argv, cwd=ROOT, env=env)
    # A frozen game never exits, and a report is worth most exactly then: stop when the log has not grown for --stall
    # seconds (a frozen render thread writes nothing), or after --seconds when one is given.
    stall = max(10, args.stall)
    last_size, last_change = -1, time.time()
    try:
        while p.poll() is None:
            if args.seconds and time.time() - t0 >= args.seconds:
                print("stopping after %d s" % args.seconds)
                break
            try:
                size = os.path.getsize(log)
            except OSError:
                size = -1
            if size != last_size:
                last_size, last_change = size, time.time()
            elif time.time() - last_change >= stall:
                print("the log has not grown for %d s: the game looks frozen, stopping it (the report keeps what it wrote)" % stall)
                break
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("interrupted: packaging what the run wrote")
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
    ended = time.time_ns()
    for path, previous in dumps.items():
        now = signature(path)
        if now and now != previous and started <= now[0] <= ended:
            (Path(out_dir) / path.name).write_bytes(path.read_bytes())
    return log, ["ExeFS      " + exefs, "fps / Hz   %s / %s" % (env["NXRT_XC2_FPS"], env["NXRT_NVN_PRESENT_INTERVAL_HZ"])]


def section(out_dir, name, lines):
    path = os.path.join(out_dir, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n" if lines else "(nothing in this run)\n")
    return path


def collect_flags(lines):
    """5-second triage flags: highlight non-default / external conditions at the top of environment.txt."""
    flags = []
    # 1. CPU affinity check on Windows (catches manual core pinning like #82)
    if sys.platform == "win32":
        try:
            proc_mask = ctypes.c_size_t()
            sys_mask = ctypes.c_size_t()
            h = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.kernel32.GetProcessAffinityMask(h, ctypes.byref(proc_mask), ctypes.byref(sys_mask)):
                allowed = bin(proc_mask.value).count("1")
                total = bin(sys_mask.value).count("1")
                if total > 0 and allowed < total:
                    flags.append("FLAG: CPU affinity restricted (%d/%d logical cores)" % (allowed, total))
        except Exception:
            pass
    # 2. Runtime vs link/prefill stamp check (catches mixed builds after upgrade)
    rt_dll = ""
    for cand in (
        os.path.join(ROOT, "xc2_rt.dll"),
        os.path.join(ROOT, "app", "runtime", "xc2_rt.dll"),
        os.path.join(ROOT, "runtime", "xc2_rt.dll"),
    ):
        if os.path.isfile(cand):
            rt_dll = cand
            break
    if rt_dll:
        try:
            st = os.stat(rt_dll)
            cur = {"size": st.st_size, "mtime": int(st.st_mtime)}
            for label, rel in (("link-stamp", "link-stamp.json"), ("prefill-stamp", "prefill-stamp.json")):
                sp = os.path.join(ROOT, "build", rel)
                if os.path.isfile(sp):
                    got = json.loads(open(sp, encoding="utf-8").read())
                    if got.get("size") != cur["size"] or got.get("mtime") != cur["mtime"]:
                        flags.append("FLAG: %s mismatch vs xc2_rt.dll (mixed build?)" % label)
        except Exception:
            pass
    # 3. Mods / ExeFS patches present
    mods_dir = os.path.join(ROOT, "mods")
    if os.path.isdir(mods_dir):
        mods = sorted(d for d in os.listdir(mods_dir)
                      if not d.startswith(".") and os.path.isdir(os.path.join(mods_dir, d)))
        if mods:
            flags.append("FLAG: %d mod folder(s) present: %s" % (len(mods), ", ".join(mods[:8])))
    # 4. Vulkan validation actually active (impacts performance measurements)
    if any("validation on," in l for l in lines):
        flags.append("FLAG: Vulkan validation layer was ACTIVE in this run (perf numbers are lower than normal)")
    return flags


def main():
    ap = argparse.ArgumentParser(description="Collect one diagnostics report into a zip.")
    ap.add_argument("--headless", action="store_true", help="no window")
    ap.add_argument("--seconds", type=int, default=0, help="stop the game this many seconds after it starts")
    ap.add_argument("--stall", type=int, default=60, help="stop when the log has not grown for this many seconds (a frozen game)")
    ap.add_argument("--from-log", default="", help="package this log instead of running the game")
    ap.add_argument("--exe", default="", help="the game executable (default: <install>/xc2_boot.exe)")
    ap.add_argument("--no-validation", action="store_true", help="do not force NXRT_GFX_VALIDATION=1 (better for perf captures)")
    ap.add_argument("--no-zip", action="store_true")
    args = ap.parse_args()

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    reports = Path(ROOT) / "work/reports"
    reports.mkdir(parents=True, exist_ok=True)
    out_dir = tempfile.mkdtemp(prefix="report-%s-" % stamp, dir=reports)
    if args.from_log:
        log = args.from_log
        env_lines = ["Historical log only. Original settings and environment unknown."]
    else:
        log, env_lines = run_game(args, out_dir)
        note = finish_frame_csv(Path(out_dir) / "frame-times.csv")
        if note:
            env_lines.append(note)
    if not os.path.isfile(log):
        sys.exit("no log at %s; refusing to substitute another session" % log)
    with open(log, encoding="utf-8", errors="ignore") as f:
        lines = [l.rstrip("\n") for l in f]
    if any("VK_LAYER_KHRONOS_validation is not installed" in l for l in lines):
        print("note: the Vulkan validation layer is not installed on this machine, so vuids.txt will be empty -")
        print("      nothing in this run checked the API usage. The rest of the report is still useful.")

    # 1. the validation layer, which is the whole point
    vuids = [l for l in lines if "VUID-" in l or "Undefined-Value-" in l]
    counts = {}
    for l in vuids:
        m = VUID_RE.search(l)
        if m:
            counts[m.group(1)] = counts.get(m.group(1), 0) + 1
    summary = ["count  id"] + ["%-6d %s" % (n, k) for k, n in sorted(counts.items(), key=lambda kv: -kv[1])]
    section(out_dir, "vuids.txt",
            summary + ["", "--- first 20 full messages ---"] + vuids[:20])

    # 2. what the driver says it can do
    section(out_dir, "features.txt",
            [l for l in lines if "gfx: features:" in l or "gfx: device ready:" in l or "gfx: swapchain" in l])

    # 3. did the device go away
    section(out_dir, "device-lost.txt",
            [l for l in lines if re.search(r"device lost|DEVICE_LOST|svcBreak|HOST EXCEPTION|vkQueueSubmit2 failed|vkWaitForFences", l)])

    # 4. what was running
    if not args.from_log:
        flags = collect_flags(lines)
        if flags:
            env_lines.append("triage flags:")
            for fl in flags:
                env_lines.append("  " + fl)
        else:
            env_lines.append("triage flags: none")
        exe = args.exe or os.path.join(ROOT, "xc2_boot.exe")
        if os.path.isfile(exe):
            st = os.stat(exe)
            env_lines.append("exe        %s  %.1f MB  %s" % (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                                                            st.st_size / 1048576.0, exe))
        for ini_name in ("nxrt.ini", "controls.ini"):
            ini = os.path.join(ROOT, ini_name)
            if os.path.isfile(ini):
                env_lines.append("%-10s %s" % (ini_name, ini))
                for l in Path(ini).read_text(encoding="utf-8", errors="ignore").splitlines():
                    if l.strip():
                        env_lines.append("  " + l.rstrip())
        env_lines.append("serial     %s" % os.path.join(ROOT, "shader_cache", "spirv"))
        if os.path.isdir(os.path.join(ROOT, "shader_cache", "spirv")):
            env_lines.append("  %d shader(s)" % len([f for f in os.listdir(os.path.join(ROOT, "shader_cache", "spirv")) if f.endswith(".spv")]))
        env_lines.append("python     %s" % sys.version.replace("\n", " "))
        env_lines.append("platform   %s" % sys.platform)
    section(out_dir, "environment.txt", env_lines)

    (Path(out_dir) / "run.log").write_bytes(Path(log).read_bytes())

    readme = """Rendering report, %s

run.log            the whole log of one run
vuids.txt          every VUID by count, then the first 20 in full
features.txt       the capability lines the driver reported
device-lost.txt    anything that says the device went away (empty is good)
environment.txt    live settings when available, omitted for historical logs
frame-times.csv    one line per presented frame (when generated)
xc2_boot_*.txt     freeze / crash / device-lost dumps from the run (when generated)

Attach the zip to the issue as-is. Nothing here is game data: it is the log, the settings and the timing.
""" % stamp
    with open(os.path.join(out_dir, "README.txt"), "w", encoding="utf-8") as f:
        f.write(readme)

    if args.no_zip:
        print("report folder: %s" % out_dir)
        return
    zip_path = out_dir + ".zip"
    with zipfile.ZipFile(zip_path, "x", zipfile.ZIP_DEFLATED) as z:
        for name in os.listdir(out_dir):
            z.write(os.path.join(out_dir, name), name)
    print("report zip: %s" % zip_path)
    print("attach that file to the issue.")


if __name__ == "__main__":
    main()
