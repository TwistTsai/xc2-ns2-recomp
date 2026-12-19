"""Verify an embedded Python tree or compare a final archive with the verified tree."""
import argparse
import base64
import csv
import hashlib
import importlib.metadata
import json
from pathlib import Path
import re
import sys
import tarfile
import zipfile


def platform_lock():
    lock = json.loads(Path(__file__).with_name("python-lock.json").read_text())
    if sys.platform.startswith("linux") and "linux" in lock:
        return lock["linux"]
    return lock


def check_environment():
    import capstone
    import lz4.block
    import numpy
    import PIL
    import PIL.Image
    import zstandard
    import nxrecomp  # noqa: F401

    lock = platform_lock()
    pyver = lock["python"]["version"]
    current = "%d.%d.%d" % sys.version_info[:3]
    if current != pyver or sys.maxsize <= 2**32:
        raise ValueError(f"expected 64-bit Python {pyver}, got {current}")
    if sys.platform == "win32":
        site = Path(sys.executable).parent / "Lib/site-packages"
    else:
        major, minor = sys.version_info[:2]
        site = Path(sys.executable).resolve().parent.parent / "lib" / f"python{major}.{minor}" / "site-packages"
    for name, module in (
        ("capstone", capstone),
        ("lz4", lz4),
        ("zstandard", zstandard),
        ("pillow", PIL),
        ("numpy", numpy),
    ):
        version = lock[name]["version"]
        runtime = lock[name].get("runtime", version)
        records = list(site.glob(name + "-*.dist-info"))
        if records != [site / f"{name}-{version}.dist-info"] or module.__version__ != runtime:
            raise ValueError(f"{name}: expected one distribution at {version} and runtime version {runtime}, got {records} / {module.__version__}")
        if importlib.metadata.version(name) != version:
            raise ValueError(f"{name}: wrong metadata version")
        with (records[0] / "RECORD").open(encoding="utf-8", newline="") as f:
            checked = set()
            for rel, digest, size in csv.reader(f):
                path = site / rel
                if path == records[0] / "RECORD" and not digest:
                    continue
                data = path.read_bytes()
                actual = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
                if digest != "sha256=" + actual or int(size) != len(data):
                    raise ValueError("RECORD mismatch: " + rel)
                checked.add(path)
            if Path(module.__file__) not in checked:
                raise ValueError(f"{name}: incomplete RECORD")
    sample = b"package smoke test"
    for codec in (lz4.block, zstandard):
        if codec.decompress(codec.compress(sample)) != sample:
            raise ValueError(f"{codec.__name__}: round trip failed")
    arr = numpy.zeros((4, 4, 4), dtype=numpy.uint8)
    if PIL.Image.fromarray(arr).size != (4, 4):
        raise ValueError("pillow/numpy smoke test failed")


def package_platform(root, platform=None):
    if platform:
        return platform
    return "linux" if (root / "xc2-launcher.AppImage").is_file() else "windows"


def check_tree(root, version, platform=None):
    platform = package_platform(root, platform)
    launcher = "xc2-launcher.AppImage" if platform == "linux" else "xc2-launcher.exe"
    for rel in ("tools/report.py", "tools/pbr/workbench_server.py", "engine/xc2_setup.py", launcher, "runtime/xc2_rt.dll"):
        if not (root / rel).is_file():
            raise ValueError("missing: " + rel)
    actual = (root / "PAYLOAD-VERSION").read_text().strip()
    if actual != version:
        raise ValueError(f"PAYLOAD-VERSION {actual}, expected {version}")
    for name in ("RELEASE-NOTES.md", "WHATSNEW.txt", "README.txt"):
        text = (root / name).read_text(encoding="utf-8-sig")
        header = text.splitlines()[0] if name != "README.txt" else next(
            (line for line in text.splitlines() if line.startswith("Release ")), "")
        if not re.search(r"(?<![\w.])v?" + re.escape(version) + r"(?=\s|$)", header):
            raise ValueError(f"{name}: expected {version}")
    patterns = ("XC2-package-dist-{}-linux-x64.tar.gz", "xc2-launcher-{}-src.zip") if platform == "linux" else (
        "XC2-package-dist-{}.zip", "xc2-launcher-{}-src.zip")
    for pattern in patterns:
        if pattern.format(version) not in text:
            raise ValueError("README.txt: missing " + pattern.format(version))
    for path in root.rglob("*"):
        parts = path.relative_to(root).as_posix().lower().split("/")
        if (parts[0] in {"app", "work", "save", "nup_dump", "shader_cache", "game", "exefs", "romfs"}
                or parts[:2] in (["docs", "internal"], ["xc2", "game"])
                or path.suffix.lower() in {".pyc", ".nso", ".nro", ".nca", ".spv", ".xci", ".nsp", ".nup",
                                           ".nsz", ".xcz", ".keys", ".sav"}):
            raise ValueError("unexpected payload entry: " + str(path))


def _clean_member(name):
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise ValueError("unsafe archive entry: " + name)
    return parts


def _strip_prefix(names, root):
    files = [p for p, is_dir in names if not is_dir]
    if not files:
        raise ValueError("archive has no files")
    firsts = {p[0] for p in files}
    if len(firsts) == 1:
        prefix = next(iter(firsts))
        if prefix not in ("xc2-launcher.exe", "xc2-launcher.AppImage") and all(p[0] == prefix for p in files):
            return [prefix]
    return []


def check_archive(root, archive):
    pending = {p.relative_to(root).as_posix(): p for p in root.rglob("*") if p.is_file()}
    is_zip = archive.suffix.lower() == ".zip"
    entries = []
    if is_zip:
        z = zipfile.ZipFile(archive)
        for info in z.infolist():
            parts = _clean_member(info.filename)
            entries.append((parts, info.is_dir(), info))
    else:
        z = tarfile.open(archive, "r:*")
        for member in z.getmembers():
            if member.issym() or member.islnk():
                raise ValueError("symbolic link in archive: " + member.name)
            parts = _clean_member(member.name)
            entries.append((parts, member.isdir() or member.name.endswith("/"), member))
    with z:
        prefix = _strip_prefix([(parts, is_dir) for parts, is_dir, _ in entries], root)
        for parts, is_dir, entry in entries:
            if prefix:
                if parts[:len(prefix)] != prefix:
                    raise ValueError("unexpected archive entry: " + "/".join(parts))
                parts = parts[len(prefix):]
            rel = "/".join(parts)
            if is_dir:
                if rel and not (root / rel).is_dir():
                    raise ValueError("unexpected archive directory: " + rel)
                continue
            path = pending.pop(rel, None)
            if path is None:
                raise ValueError("unexpected or duplicate archive entry: " + rel)
            if is_zip:
                packed = z.open(entry)
            else:
                packed = z.extractfile(entry)
                if packed is None:
                    raise ValueError("unreadable archive entry: " + rel)
            with path.open("rb") as src, packed:
                if hashlib.file_digest(src, "sha256").digest() != hashlib.file_digest(packed, "sha256").digest():
                    raise ValueError(("ZIP mismatch: " if is_zip else "archive mismatch: ") + rel)
    if pending:
        raise ValueError("missing archive entry: " + next(iter(pending)))
    with archive.open("rb") as f:
        print("SHA256", hashlib.file_digest(f, "sha256").hexdigest(), archive.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path)
    parser.add_argument("--version")
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--platform", choices=("windows", "linux"))
    args = parser.parse_args()
    check_environment()
    if args.root:
        check_tree(args.root, args.version, args.platform)
        if args.archive:
            check_archive(args.root, args.archive)
