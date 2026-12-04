"""The release workflow's per-architecture core builds and their combination."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("combine_core_builds", ROOT / "tools/combine_core_builds.py")
combine_core_builds = importlib.util.module_from_spec(spec)
spec.loader.exec_module(combine_core_builds)


class CombineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.parts, self.build = self.root / "parts", self.root / "build"
        for arch in ("arm", "arm64"):
            self.part(arch)

    def tearDown(self):
        self.temp.cleanup()

    def part(self, arch, name=None, metadata=b'{"version":"1.106.3"}\n', lock=b'{"build":"r3"}\n'):
        part = self.parts / (name or "core-build-" + arch)
        for tree, file in (("cores", "tailscale.combined"), ("core-fixtures", "mkstate")):
            (part / tree / arch).mkdir(parents=True)
            (part / tree / arch / file).write_text(arch + " " + file)
        (part / "core-build.json").write_bytes(metadata)
        (part / "core-lock.json").write_bytes(lock)
        return part

    def combine(self):
        return combine_core_builds.combine(self.parts, self.build)

    def test_both_architectures_are_combined_with_their_shared_metadata(self):
        # The helper's artifact is already in place, and stays.
        self.build.mkdir()
        (self.build / "tsks-helper").write_text("helper")
        self.assertEqual(self.combine(), ["arm", "arm64"])
        for arch in ("arm", "arm64"):
            self.assertEqual((self.build / "cores" / arch / "tailscale.combined").read_text(), arch + " tailscale.combined")
            self.assertEqual((self.build / "core-fixtures" / arch / "mkstate").read_text(), arch + " mkstate")
        self.assertEqual((self.build / "core-build.json").read_bytes(), b'{"version":"1.106.3"}\n')
        self.assertEqual((self.build / "tsks-helper").read_text(), "helper")

    def test_builds_that_do_not_match_are_refused(self):
        cases = {
            "metadata": lambda: (self.parts / "core-build-arm64/core-build.json").write_bytes(b'{"version":"1.106.2"}\n'),
            "lock": lambda: (self.parts / "core-build-arm/core-lock.json").write_bytes(b"{}\n"),
            "missing metadata": lambda: (self.parts / "core-build-arm/core-build.json").unlink(),
            "missing architecture": lambda: __import__("shutil").rmtree(self.parts / "core-build-arm"),
            "same architecture twice": lambda: self.part("arm", "core-build-again"),
            "two cores in one part": lambda: (self.parts / "core-build-arm/cores/arm64").mkdir(),
            "no fixture": lambda: __import__("shutil").rmtree(self.parts / "core-build-arm64/core-fixtures/arm64"),
            "other lock in build": lambda: (self.build.mkdir(), (self.build / "core-lock.json").write_bytes(b"{}\n")),
        }
        for name, spoil in cases.items():
            with self.subTest(name):
                self.tearDown(); self.setUp()
                spoil()
                with self.assertRaises(SystemExit):
                    self.combine()
                # Nothing is written before every check passed.
                self.assertFalse((self.build / "cores").exists())
                self.assertFalse((self.build / "core-build.json").exists())


if __name__ == "__main__":
    unittest.main()
