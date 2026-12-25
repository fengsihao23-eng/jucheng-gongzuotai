#!/usr/bin/env python3
"""Build a Windows x64 installer with the complete verified browser runtime."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
from urllib.request import urlopen
import zipfile

SOURCE = Path(__file__).resolve().parent
NODE = "24.24.0"
PLAYWRIGHT = "1.62.1"
CHROMIUM = "151.0.7922.34"
CHROMIUM_REVISION = "1234"
DOWNLOADS = {
    "node.exe": (
        f"https://nodejs.org/dist/v{NODE}/win-x64/node.exe",
        "sha256", "48d1892809ac34d21aed7b21b3fbf6d6a4273b34a6637215e02f2d8fcefcb38e",
    ),
    "chromium-shell.zip": (
        f"https://cdn.playwright.dev/builds/cft/{CHROMIUM}/win64/chrome-headless-shell-win64.zip",
        "sha256", "46cc69ef55ba29268ffe32dda4192a9d2165be42c3f4e923241153d519493aea",
    ),
    f"playwright-{PLAYWRIGHT}.tgz": (
        f"https://registry.npmjs.org/playwright/-/playwright-{PLAYWRIGHT}.tgz",
        "sha512", "0M+L3LAD8/nm554LOla9Ayx0j0tmFZ0FBcoQ7F1VuVHpM/XpiC8RcDzBQB8W5+hA8L22THxELzeF+2WcUzvcLg==",
    ),
    f"playwright-core-{PLAYWRIGHT}.tgz": (
        f"https://registry.npmjs.org/playwright-core/-/playwright-core-{PLAYWRIGHT}.tgz",
        "sha512", "wPYSwEBJY9GHraISXqyqtx0na0LpO3XEX7jNDhntbex7tzUS7kLnZsOlFruFJB4Hi/rhDMjXGqHewDZ68nYZVw==",
    ),
}


def checksum(filename, algorithm):
    digest = hashlib.new(algorithm)
    with filename.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest() if algorithm == "sha256" else base64.b64encode(digest.digest()).decode()


def fetch(cache, filename, url, algorithm=None, expected=None):
    destination = cache / filename
    if not destination.is_file() or (algorithm and checksum(destination, algorithm) != expected):
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as file:
            temporary = Path(file.name)
            try:
                with urlopen(url, timeout=120) as response:
                    if not response.url.startswith("https://"):
                        raise ValueError("Runtime downloads must use HTTPS")
                    shutil.copyfileobj(response, file, length=1024 * 1024)
                file.close()
                if algorithm and checksum(temporary, algorithm) != expected:
                    raise ValueError(f"Runtime checksum mismatch: {filename}")
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
    return destination


def archive_runtime(cache, path):
    files = {filename: fetch(cache, filename, *params) for filename, params in DOWNLOADS.items()}
    license_file = fetch(cache, "node-LICENSE", f"https://raw.githubusercontent.com/nodejs/node/v{NODE}/LICENSE")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=5) as bundle:
        bundle.write(files["node.exe"], "node.exe")
        bundle.write(license_file, "licenses/Node.js.txt")
        bundle.write(SOURCE.parent / "collector.mjs", "collector.mjs")
        browser_root = f"browsers/chromium_headless_shell-{CHROMIUM_REVISION}/"
        with zipfile.ZipFile(files["chromium-shell.zip"]) as browser:
            for member in browser.infolist():
                if member.is_dir():
                    continue
                with browser.open(member) as inp, bundle.open(browser_root + member.filename, "w") as out:
                    shutil.copyfileobj(inp, out)
        bundle.writestr(browser_root + "INSTALLATION_COMPLETE", "")
        for package in ("playwright", "playwright-core"):
            with tarfile.open(files[f"{package}-{PLAYWRIGHT}.tgz"]) as npm:
                for member in npm:
                    if not member.isfile() or not member.name.startswith("package/"):
                        continue
                    relative = member.name.removeprefix("package/")
                    with npm.extractfile(member) as inp, bundle.open(f"node_modules/{package}/{relative}", "w") as out:
                        shutil.copyfileobj(inp, out)
        # Include the licenses of the Go UI/runtime libraries linked into the installer.
        subprocess.run(["go", "mod", "download"], cwd=SOURCE, check=True)
        for module in ("github.com/go-ole/go-ole", "github.com/lxn/walk", "github.com/lxn/win",
                       "golang.org/x/sys", "gopkg.in/Knetic/govaluate.v3"):
            module_dir = Path(subprocess.check_output(["go", "list", "-m", "-f", "{{.Dir}}", module],
                                                      cwd=SOURCE, text=True).strip())
            for license in sorted(module_dir.glob("LICENSE*")):
                if license.is_file():
                    bundle.write(license, "licenses/" + module.replace("/", "_") + "-" + license.name)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--enrollment", type=Path, help="Optional private pairing code and portal settings JSON")
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    args.output = args.output.resolve()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    enrollment = json.loads(args.enrollment.read_text()) if args.enrollment else {}
    allowed = {"portal_url", "pairing_code", "web_headers"}
    if not isinstance(enrollment, dict) or not set(enrollment) <= allowed:
        raise ValueError("The installer may carry pairing and site routing settings only")
    with tempfile.TemporaryDirectory(prefix="hikvision-windows-build-", dir=args.cache) as directory:
        stage = Path(directory)
        for name in ("go.mod", "go.sum", "app.manifest"):
            shutil.copy2(SOURCE / name, stage / name)
        for file in SOURCE.glob("*.go"):
            if not file.name.endswith("_test.go"):
                shutil.copy2(file, stage / file.name)
        archive_runtime(args.cache, stage / "runtime.zip")
        (stage / "enrollment.json").write_text(json.dumps(enrollment, ensure_ascii=False), encoding="utf-8")
        subprocess.run(["go", "run", "github.com/akavel/rsrc@v0.10.2", "-arch", "amd64",
                        "-manifest", "app.manifest", "-o", "app_windows_amd64.syso"], cwd=stage, check=True)
        env = {**os.environ, "CGO_ENABLED": "0", "GOOS": "windows", "GOARCH": "amd64"}
        subprocess.run(["go", "build", "-trimpath", "-ldflags", "-s -w -H=windowsgui", "-o", str(args.output), "."],
                       cwd=stage, env=env, check=True)
        print(f"Built Windows x64 installer ({args.output.stat().st_size / 1024**2:.1f} MiB).")


if __name__ == "__main__":
    main()
