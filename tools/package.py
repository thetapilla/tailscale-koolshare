#!/usr/bin/env python3
"""Build the seven installation archives from one verified set of inputs."""
import argparse
import concurrent.futures
import json
from pathlib import Path
import re
import shutil
import subprocess

from artifact_utils import MAX_BINARY, MODULE, archive_tree, check_elf, sha256
from prepare_bundle import bundle_identity

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = {"hnd": "arm", "hnd64": "arm64", "qca": "arm", "ipq32": "arm", "ipq64": "arm64", "mtk": "arm64"}
# .valid holds the software center's own names of the platforms a package is
# for. hnd64 is none of them: it compares whole words, as of 1.9.67, and
# refused a package that said so. The installer tells the 64-bit HND package
# by the programs it holds.
UNIVERSAL_VALID = ("hnd", "qca", "ipq32", "ipq64", "mtk")
HOST_INSTALLER_BLOCKED_TEXT = (b"detect_package", b"ks_tar_install")


def check_host_installer(path):
    """Match the host's raw installer-text gate, including shell comments."""
    text = Path(path).read_bytes()
    for token in HOST_INSTALLER_BLOCKED_TEXT:
        if token in text:
            raise ValueError("software-center installer guard rejects text: " + token.decode())


def check_tracked(root):
    """Package what Git tracks and nothing else: what Finder or an editor left
    in the plugin's folders would be installed on every router."""
    if not (root / ".git").exists():
        return
    listed = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z", "--", "plugin"]).decode()
    files = {path.relative_to(root).as_posix() for path in (root / "plugin").rglob("*") if not path.is_dir()}
    stray = sorted(files - set(listed.split("\0")))
    if stray:
        raise ValueError("Git does not track: " + ", ".join(stray))


def stamp_ui(stage, version):
    """Refresh browser caches when a same-version package changes its script."""
    page = stage / f"webs/Module_{MODULE}.asp"
    digest = sha256(stage / "res/tailscale3.js")[:16]
    source = f"/res/tailscale3.js?v={version}-{digest}"
    text, count = re.subn(r'(?<=src=")/res/tailscale3\.js(?:\?[^"\s]*)?(?=")',
                          source, page.read_text())
    if count != 1:
        raise ValueError("page must reference the UI script exactly once")
    page.write_text(text)


def build_packages(root, out, public_key=None, helper=None):
    root, out = Path(root), Path(out)
    version = (root / "VERSION").read_text().strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("invalid plugin version")
    check_host_installer(root / "plugin/install.sh")
    check_tracked(root)
    if any(path.is_symlink() for path in (root / "plugin").rglob("*")):
        raise ValueError("plugin package symlinks are not accepted by the installer")
    public_key = Path(public_key or root / "plugin/release.pub")
    if not re.fullmatch(r"[0-9a-fA-F]{64}\s*", public_key.read_text()):
        raise ValueError("release.pub must contain an Ed25519 public key in hex")
    manifest = root / "build/core-release/manifest.json"
    if not manifest.is_file():
        raise ValueError("signed core manifest is required")
    descriptors = {}
    bundled = bundle_identity(root)
    for arch in ("arm", "arm64"):
        binary = root / "build/cores" / arch / "tailscale.combined"
        size, digest = check_elf(binary, arch, MAX_BINARY)
        descriptor = json.loads((binary.parent / "descriptor.json").read_text())
        if any(descriptor.get(key) != bundled[key] for key in bundled):
            raise ValueError("core differs from the bundled core pin: " + arch)
        if descriptor["arch"] != arch or descriptor["unpacked_size"] != size or descriptor["binary_sha256"] != digest:
            raise ValueError("binary does not match verified descriptor: " + arch)
        if helper:
            verified = json.loads(subprocess.check_output([str(helper), "verify", str(manifest), str(public_key), arch]))
            if verified != descriptor:
                raise ValueError("descriptor is not signed: " + arch)
        check_elf(root / "build/helpers" / arch / "tsks-helper", arch)
        descriptors[arch] = descriptor
    if any(descriptors["arm"][key] != descriptors["arm64"][key]
           for key in ("version", "build", "source_commit", "recipe_sha256")):
        raise ValueError("architecture payloads use different source recipes")
    def package(platform):
        stage = root / "build/packages" / platform / MODULE
        if stage.exists():
            shutil.rmtree(stage)
        shutil.copytree(root / "plugin", stage, symlinks=True)
        check_host_installer(stage / "install.sh")
        stamp_ui(stage, version)
        (stage / "version").write_text(version + "\n")
        valid = UNIVERSAL_VALID if platform == "universal" else ("hnd",) if platform == "hnd64" else (platform,)
        (stage / ".valid").write_text("\n".join(valid) + "\n")
        shutil.copyfile(public_key, stage / "release.pub")
        shutil.copyfile(manifest, stage / "release.json")
        arches = ("arm", "arm64") if platform == "universal" else (PLATFORMS[platform],)
        for arch in arches:
            payload = stage / "payload" / arch
            payload.mkdir(parents=True)
            for name, source in (("tailscale.combined", root / "build/cores" / arch),
                                 ("tsks-helper", root / "build/helpers" / arch),
                                 ("descriptor.json", root / "build/cores" / arch)):
                shutil.copyfile(source / name, payload / name)
                (payload / name).chmod(0o644 if name.endswith(".json") else 0o755)
        for file in stage.rglob("*"):
            if file.is_symlink():
                continue
            executable = (file.parent.name in ("scripts", "init.d") or file.name in ("install.sh", "uninstall.sh", "tailscale.combined", "tsks-helper"))
            file.chmod(0o755 if file.is_dir() or executable else 0o644)
        checksums = []
        for file in sorted(stage.rglob("*")):
            if file.is_file() and not file.is_symlink() and file.name != "manifest.sha256":
                checksums.append(f"{sha256(file)}  {file.relative_to(stage).as_posix()}\n")
        (stage / "manifest.sha256").write_text("".join(checksums))
        (stage / "manifest.sha256").chmod(0o644)
        archive = out / f"{MODULE}_{version}_{platform}.tar.gz"
        archive_tree(stage, archive)
        return archive

    # Each package has its own staging directory and archive. Compression
    # releases the GIL, so threads keep every CPU busy.
    with concurrent.futures.ThreadPoolExecutor() as pool:
        result = list(pool.map(package, ("universal", *PLATFORMS)))
    (out / "SHA256SUMS").write_text("".join(f"{sha256(path)}  {path.name}\n" for path in result))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT.parent / "dist")
    parser.add_argument("--public-key", type=Path, default=ROOT / "plugin/release.pub")
    parser.add_argument("--helper", type=Path, default=ROOT / "build/tsks-helper")
    args = parser.parse_args()
    for path in build_packages(ROOT, args.output, args.public_key, args.helper):
        print(path)


if __name__ == "__main__":
    main()
