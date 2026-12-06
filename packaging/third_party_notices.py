"""Write the licences folder of a build.

    python packaging/third_party_notices.py <build folder>

Creates <build folder>/licenses with:
  THIRD-PARTY-NOTICES.txt  every bundled component, its version, licence and source
  python/<package>/...      the licence files shipped inside each bundled Python package
  ffmpeg/, mpv/, alass/     licence and source notes of the native tools
The package list is the requirements of the two projects (read from their pyproject.toml,
followed through every dependency) plus every installed package whose files are found in the
build's _internal folder. It may list a little too much, never too little.
"""
from __future__ import annotations

import re
import shutil
import sys
import tomllib
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECTS = ("core", "windows-player")  # folders with a pyproject.toml
EXTRAS = {"whisper"}  # optional extras that the installer includes
# Requirements that are installed but deliberately not bundled.
NOT_BUNDLED = {"pytest", "torch", "pyinstaller", "pyinstaller-hooks-contrib", "pip",
               "hebsub-core", "hebsub-player"}

NATIVE = """\
Native programs and libraries
=============================

mpv (libmpv-2.dll)
  Licence: GPL-2.0-or-later; this build also includes GPL-3.0 parts, so it is used under GPL-3.0.
  {mpv}

Vulkan loader (vulkan-1.dll, needed by libmpv)
  Licence: Apache-2.0. Licence text: licenses\\vulkan\\LICENSE.txt
  {vulkan}

FFmpeg (ffmpeg.exe, ffprobe.exe and their DLLs, in vendor\\ffmpeg\\bin)
  Licence: LGPL-3.0 build, run as a separate program. Licence text: licenses\\ffmpeg\\LICENSE.txt
  {ffmpeg}

alass (vendor\\alass\\bin\\alass-cli.exe)
  Licence: GPL-3.0, run as a separate program. Licence text: licenses\\alass\\LICENSE.txt
  {alass}

Qt 6 (through PySide6)
  Licence: LGPL-3.0 (PySide6 and Qt are used as shared libraries that you may replace:
  they are separate DLL files in the _internal\\PySide6 folder).
  Source: https://download.qt.io/official_releases/QtForPython/ and https://code.qt.io

Python {python}
  Licence: Python Software Foundation License. Source: https://www.python.org

Speech models (only if "write subtitles from the audio" is used)
  Downloaded on first use from Hugging Face (Systran/faster-whisper-*), not part of this package.
  OpenAI Whisper weights, MIT licence.
"""


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirement_names(lines: list[str], extras: set[str]) -> list[str]:
    names = []
    for line in lines:
        requirement, _, marker = line.partition(";")
        name = re.match(r"\s*([A-Za-z0-9_.\-]+)", requirement).group(1)
        extra = re.search(r"extra\s*==\s*['\"]([^'\"]+)['\"]", marker)
        if extra and extra.group(1) not in extras:
            continue
        if "sys_platform" in marker and "win32" not in marker:
            continue
        names.append(name)
    return names


def _project_requirements() -> list[str]:
    names = []
    for folder in PROJECTS:
        project = tomllib.loads((ROOT / folder / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        lines = list(project.get("dependencies", []))
        for extra in EXTRAS:
            lines += project.get("optional-dependencies", {}).get(extra, [])
        names += _requirement_names(lines, set())
    return names


def _found_in_build(build: Path) -> list[str]:
    """Installed packages whose import folders or binary modules are in the build."""
    internal = build / "_internal"
    present = {entry.name.split(".")[0].lower() for entry in internal.iterdir()}
    names = set()
    for top_level, dists in metadata.packages_distributions().items():
        if top_level.lower() in present:
            names.update(dists)
    return sorted(names)


def bundled_distributions(build: Path) -> list[metadata.Distribution]:
    seen: dict[str, metadata.Distribution] = {}
    queue = [(name, set()) for name in _project_requirements() + _found_in_build(build)]
    while queue:
        name, extras = queue.pop()
        key = _norm(name)
        if key in seen or key in NOT_BUNDLED:
            continue
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue  # an optional requirement that is not installed, so not bundled either
        seen[key] = dist
        queue += [(child, set()) for child in _requirement_names(dist.requires or [], extras)]
    return sorted(seen.values(), key=lambda d: _norm(d.name))


def licence_of(dist: metadata.Distribution) -> str:
    meta = dist.metadata
    if meta.get("License-Expression"):
        return meta["License-Expression"]
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License")]
    if classifiers:
        return "; ".join(classifiers)
    text = (meta.get("License") or "").strip()
    return text.splitlines()[0][:80] if text else "see the package's licence file"


def homepage_of(dist: metadata.Distribution) -> str:
    meta = dist.metadata
    urls = dict(u.split(",", 1) for u in meta.get_all("Project-URL") or [] if "," in u)
    urls = {k.strip().lower(): v.strip() for k, v in urls.items()}
    for key in ("source", "source code", "repository", "homepage", "home"):
        if key in urls:
            return urls[key]
    return meta.get("Home-page") or next(iter(urls.values()), f"https://pypi.org/project/{dist.name}/")


def copy_licence_files(dist: metadata.Distribution, target: Path) -> int:
    count = 0
    for file in dist.files or []:
        name = file.name.upper()
        in_dist_info = ".dist-info" in str(file)
        if in_dist_info and re.match(r"(LICEN[CS]E|COPYING|NOTICE|AUTHORS)", name):
            source = Path(dist.locate_file(file))
            if source.is_file():
                target.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target / file.name)
                count += 1
    return count


def main(build: Path) -> None:
    out = build / "licenses"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copyfile(ROOT / "LICENSE", out / "HebSubPlayer-GPL-3.0.txt")

    notes = {}
    for tool in ("mpv", "ffmpeg", "alass"):
        source = ROOT / "vendor" / tool / "SOURCE.txt"
        notes[tool] = " ".join(source.read_text(encoding="utf-8-sig").split("\n")).strip() if source.is_file() else ""
        (out / tool).mkdir()
        if source.is_file():
            shutil.copyfile(source, out / tool / "SOURCE.txt")
    shutil.copyfile(ROOT / "vendor" / "ffmpeg" / "LICENSE.txt", out / "ffmpeg" / "LICENSE.txt")
    shutil.copyfile(ROOT / "vendor" / "alass" / "bin" / "LICENSE.txt", out / "alass" / "LICENSE.txt")
    # libmpv is GPL: the same text as HebSub Player's own licence.
    shutil.copyfile(ROOT / "LICENSE", out / "mpv" / "LICENSE-GPL-3.0.txt")
    # The Vulkan loader is fetched into vendor/mpv, next to the libmpv it serves.
    vulkan_source = ROOT / "vendor" / "mpv" / "VULKAN-SOURCE.txt"
    notes["vulkan"] = " ".join(vulkan_source.read_text(encoding="utf-8-sig").split("\n")).strip()
    (out / "vulkan").mkdir()
    shutil.copyfile(vulkan_source, out / "vulkan" / "SOURCE.txt")
    shutil.copyfile(ROOT / "vendor" / "mpv" / "VULKAN-LICENSE.txt", out / "vulkan" / "LICENSE.txt")

    lines = [
        "HebSub Player - third-party notices",
        "===================================",
        "",
        "HebSub Player itself is free software under the GNU General Public License, version 3 or",
        "later (HebSubPlayer-GPL-3.0.txt). It comes with no warranty.",
        "",
        "This product uses the TMDB API but is not endorsed or certified by TMDB.",
        "Subtitles are provided by OpenSubtitles.com.",
        "",
        NATIVE.format(python=sys.version.split()[0], **notes),
        "Python packages",
        "===============",
        "Licence files are in licenses\\python\\<package>.",
        "",
    ]
    missing = []
    bundled = bundled_distributions(build)
    for dist in bundled:
        lines.append(f"{dist.name} {dist.version}")
        lines.append(f"  Licence: {licence_of(dist)}")
        lines.append(f"  Source:  {homepage_of(dist)}")
        target = out / "python" / _norm(dist.name)
        copied = copy_licence_files(dist, target)
        # Some packages ship no licence file; their texts are kept in packaging/extra-licenses.
        extra = ROOT / "packaging" / "extra-licenses" / _norm(dist.name)
        if extra.is_dir():
            shutil.copytree(extra, target, dirs_exist_ok=True)
            copied += 1
        if not copied:
            missing.append(dist.name)
    (out / "THIRD-PARTY-NOTICES.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{len(bundled)} Python packages listed in {out}")
    if missing:
        sys.exit("No licence text for: " + ", ".join(missing) + ". Add it under packaging/extra-licenses/<package>/.")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
