#!/usr/bin/env python3
"""Combine the release workflow's per-architecture core builds into build/.

Each build job uploads one architecture's core and offline state generator
with the build's metadata and dependency lock. The jobs build one recipe from
one source, so their metadata and locks must be identical; the smoke tests
and the release use the combined tree.

    python3 tools/combine_core_builds.py PARTS [BUILD]

PARTS holds one directory per downloaded artifact; BUILD defaults to build/.
"""
import argparse
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
ARCHES = ("arm", "arm64")
SHARED = ("core-build.json", "core-lock.json")
TREES = ("cores", "core-fixtures")


def combine(parts, build):
    found = {}
    for part in sorted(path for path in parts.iterdir() if path.is_dir()):
        cores = part / "cores"
        arches = sorted(path.name for path in cores.iterdir()) if cores.is_dir() else []
        if len(arches) != 1 or arches[0] not in ARCHES:
            raise SystemExit(f"{part.name}: expected the core of one architecture, found {arches or 'none'}")
        if arches[0] in found:
            raise SystemExit(f"{part.name}: a second build of {arches[0]}")
        found[arches[0]] = part
    if sorted(found) != sorted(ARCHES):
        raise SystemExit("missing the builds of: " + ", ".join(sorted(set(ARCHES) - set(found))))
    for name in SHARED:
        contents = {(part / name).read_bytes() for part in found.values() if (part / name).is_file()}
        if len(contents) != 1 or not all((part / name).is_file() for part in found.values()):
            raise SystemExit(f"{name} is missing from a build or differs between the architectures' builds")
    for arch, part in found.items():
        for tree in TREES:
            if not (part / tree / arch).is_dir():
                raise SystemExit(f"{part.name}: no {tree}/{arch}")
            if (build / tree / arch).exists():
                raise SystemExit(f"{build / tree / arch} already exists")
    for name in SHARED:
        target = build / name
        if target.exists() and target.read_bytes() != (found[ARCHES[0]] / name).read_bytes():
            raise SystemExit(f"{target} differs from the one the cores were built with")
    build.mkdir(parents=True, exist_ok=True)
    for name in SHARED:
        (build / name).write_bytes((found[ARCHES[0]] / name).read_bytes())
    for arch, part in found.items():
        for tree in TREES:
            shutil.copytree(part / tree / arch, build / tree / arch)
    return sorted(found)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("parts", type=Path)
    parser.add_argument("build", type=Path, nargs="?", default=ROOT / "build")
    args = parser.parse_args()
    print("Combined the core builds of: " + ", ".join(combine(args.parts, args.build)))


if __name__ == "__main__":
    main()
