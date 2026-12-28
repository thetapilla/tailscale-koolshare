import copy
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import check_stable
import publish_core


def not_found():
    return urllib.error.HTTPError("https://api.github.com/", 404, "not found", {}, None)


class ReleasePublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.out = self.root / "build/core-release"
        self.out.mkdir(parents=True)
        (self.out / "manifest.json").write_bytes(b"local envelope")
        self.tag = "core-v1.102.4-r1"
        self.archives = {arch: (arch + " archive").encode() for arch in publish_core.ARCHES}
        self.descriptors = {
            arch: {"version": "1.102.4", "build": "r1", "arch": arch, "source_commit": "a" * 40,
                   "recipe_sha256": "b" * 64, "unpacked_size": 1234, "binary_sha256": "c" * 64,
                   "url": f"https://github.com/{publish_core.REPO}/releases/download/{self.tag}/tailscale-core_1.102.4_r1_{arch}.tar.gz",
                   "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for arch, data in self.archives.items()}
        self.companions = {
            "SHA256SUMS": "".join(f'{desc["sha256"]}  {desc["url"].rsplit("/", 1)[1]}\n' for desc in self.descriptors.values()),
            "build-metadata.json": json.dumps({"schema": 2, "version": "1.102.4", "build": "r1", "source_commit": "a" * 40, "recipe_sha256": "b" * 64})}
        for name, text in self.companions.items():
            (self.out / name).write_text(text)
        self.envelopes = {name: copy.deepcopy(self.descriptors)
                          for name in (b"local envelope", b"remote envelope", b"stable envelope")}
        self.releases = {}
        self.stable_bytes = None
        self.remote_bytes = b"remote envelope"
        self.fail_upload = False
        self.uploads = []
        self.events = []
        self.validation = mock.patch.object(publish_core, "validate_archives", return_value=self.descriptors)
        self.validation.start()
        self.addCleanup(self.validation.stop)
        patches = {
            "ROOT": mock.patch.object(publish_core, "ROOT", self.root),
            "verified": mock.patch.object(publish_core, "verified", side_effect=self.verify),
            "json_url": mock.patch.object(publish_core, "json_url", side_effect=self.api),
            "request": mock.patch.object(publish_core, "request", side_effect=self.download),
            "gh": mock.patch.object(publish_core, "gh", side_effect=self.github),
            "env": mock.patch.dict("os.environ", {"GITHUB_SHA": "a" * 40, "GITHUB_OUTPUT": str(self.root / "output")}),
            "recipe": mock.patch.dict(publish_core.RECIPE, build="r1"),
        }
        for name, patch in patches.items():
            setattr(self, name + "_mock", patch.start())
            self.addCleanup(patch.stop)

    def verify(self, path, arch="arm", helper=None):
        data = Path(path).read_bytes()
        self.events.append(("verify", data, arch))
        if data not in self.envelopes:
            raise ValueError("invalid signature")
        return copy.deepcopy(self.envelopes[data][arch])

    def api(self, url):
        tag = url.rsplit("/", 1)[1]
        if tag not in self.releases:
            raise not_found()
        return self.releases[tag]

    def download(self, url):
        self.events.append(("download", url))
        if url == publish_core.STABLE_URL:
            if self.stable_bytes is None:
                raise not_found()
            return io.BytesIO(self.stable_bytes)
        if url.endswith("/manifest.json"):
            return io.BytesIO(self.remote_bytes)
        for arch, desc in self.descriptors.items():
            if url == desc["url"]:
                return io.BytesIO(self.archives[arch])
        raise AssertionError("unexpected network request: " + url)

    def github(self, *args):
        self.events.append(("gh", *args))
        action, tag = args[1:3]
        if action == "create":
            self.releases[tag] = {"draft": "--draft" in args}
        elif action == "edit":
            self.releases[tag]["draft"] = False
        elif action == "download":
            directory = Path(args[args.index("--dir") + 1])
            # What was asked for by name, as gh does.
            asked = {args[i + 1] for i, arg in enumerate(args) if arg == "--pattern"}
            for name in asked & set(self.companions):
                (directory / name).write_text(self.companions[name])
            (directory / "manifest.json").write_bytes(self.remote_bytes)
            for arch, desc in self.descriptors.items():
                (directory / desc["url"].rsplit("/", 1)[1]).write_bytes(self.archives[arch])
        elif action == "upload":
            if self.fail_upload:
                raise subprocess.CalledProcessError(1, ["gh", *args])
            body = Path(args[3]).read_bytes()
            self.uploads.append((tag, body))
            self.stable_bytes = body

    def complete_draft(self):
        names = {"manifest.json", "SHA256SUMS", "build-metadata.json"}
        names.update(desc["url"].rsplit("/", 1)[1] for desc in self.descriptors.values())
        return {"draft": True, "assets": [{"name": name, "state": "uploaded"} for name in names]}

    def test_assets_are_public_and_read_back_before_feed_changes(self):
        publish_core.main()
        calls = [call.args for call in self.gh_mock.call_args_list]
        self.assertEqual([call[1] for call in calls], ["create", "edit", "create", "upload"])
        self.assertEqual(calls[0][:3], ("release", "create", self.tag))
        self.assertIn("--draft", calls[0])
        self.assertEqual(calls[0][calls[0].index("--title") + 1], "core-1.102.4-r1")
        self.assertEqual(calls[1], ("release", "edit", self.tag, "--draft=false", "--latest=false"))
        self.assertEqual(calls[2][:3], ("release", "create", "core-stable"))
        self.assertEqual(calls[2][calls[2].index("--title") + 1], "Core feed")
        self.assertEqual(calls[3][:3], ("release", "upload", "core-stable"))
        self.assertTrue(all("--clobber" not in call for call in calls[:3]))
        upload_index = next(i for i, event in enumerate(self.events) if event[:3] == ("gh", "release", "upload"))
        for desc in self.descriptors.values():
            self.assertLess(self.events.index(("download", desc["url"])), upload_index)
        self.assertEqual(self.uploads, [("core-stable", b"local envelope")])

    def test_release_only_publishes_verified_assets_without_creating_feed(self):
        publish_core.main(release_only=True)
        self.assertEqual([call.args[1] for call in self.gh_mock.call_args_list], ["create", "edit"])
        self.assertNotIn("core-stable", self.releases)
        self.assertEqual(self.uploads, [])
        for desc in self.descriptors.values():
            self.assertIn(("download", desc["url"]), self.events)

    def test_release_only_leaves_existing_feed_unchanged(self):
        self.releases["core-stable"] = {}
        self.stable_bytes = b"stable envelope"
        for desc in self.envelopes[self.stable_bytes].values():
            desc["version"] = "1.102.3"
        publish_core.main(release_only=True)
        self.assertEqual(self.stable_bytes, b"stable envelope")
        self.assertEqual(self.uploads, [])

    def test_existing_release_resumes_with_remote_envelope_without_immutable_writes(self):
        self.releases[self.tag] = {}
        publish_core.main()
        self.assertEqual(self.uploads, [("core-stable", b"remote envelope")])
        self.assertEqual([call.args[:3] for call in self.gh_mock.call_args_list],
                         [("release", "create", "core-stable"), ("release", "upload", "core-stable")])
        for arch, desc in self.descriptors.items():
            self.assertIn(("verify", b"remote envelope", arch), self.events)
            self.assertIn(("download", desc["url"]), self.events)

    def test_resume_after_stable_upload_failure_repairs_empty_feed_release(self):
        self.fail_upload = True
        with self.assertRaises(subprocess.CalledProcessError):
            publish_core.main()
        self.assertIn(self.tag, self.releases)
        self.assertIn("core-stable", self.releases)
        self.fail_upload = False
        self.gh_mock.reset_mock()
        publish_core.main()
        self.assertEqual(self.gh_mock.call_count, 1)
        self.assertEqual(self.gh_mock.call_args.args[:3], ("release", "upload", "core-stable"))
        self.assertEqual(self.uploads, [("core-stable", b"remote envelope")])

    def test_matching_stable_feed_is_idempotent(self):
        self.releases.update({self.tag: {}, "core-stable": {}})
        self.stable_bytes = b"stable envelope"
        publish_core.main()
        self.gh_mock.assert_not_called()
        for desc in self.descriptors.values():
            self.assertIn(("download", desc["url"]), self.events)

    def test_the_mirror_learns_which_feed_is_public(self):
        output = self.root / "output"
        output.touch()

        def announced(**options):
            before = output.read_text()
            publish_core.main(**options)
            return output.read_text()[len(before):]

        self.assertEqual(announced(release_only=True), "")
        self.releases.clear()
        for uploads, envelope in ((1, b"local envelope"), (1, b"local envelope"), (2, b"remote envelope")):
            # Published just now, in order already, and resumed from the public release.
            if uploads == 2:
                self.stable_bytes = None
            self.assertEqual(announced(), f"feed={hashlib.sha256(envelope).hexdigest()}\n")
            self.assertEqual((len(self.uploads), self.stable_bytes), (uploads, envelope))

    def test_stable_feed_never_moves_backwards(self):
        self.releases["core-stable"] = {}
        self.stable_bytes = b"stable envelope"
        for desc in self.envelopes[self.stable_bytes].values():
            desc["version"] = "1.104.0"
        with self.assertRaisesRegex(RuntimeError, "downgrade"):
            publish_core.main()
        self.gh_mock.assert_not_called()

    def test_same_identity_conflicting_stable_payload_is_rejected(self):
        self.releases.update({self.tag: {}, "core-stable": {}})
        self.stable_bytes = b"stable envelope"
        self.envelopes[self.stable_bytes]["arm64"]["sha256"] = "d" * 64
        with self.assertRaisesRegex(ValueError, "differs"):
            publish_core.main()
        self.gh_mock.assert_not_called()

    def test_existing_immutable_provenance_and_hash_mismatches_are_rejected(self):
        self.releases[self.tag] = {}
        changes = {"version": "1.104.0", "build": "r2", "arch": "arm", "source_commit": "e" * 40,
                   "recipe_sha256": "e" * 64, "sha256": "e" * 64, "binary_sha256": "e" * 64,
                   "size": 10, "unpacked_size": 10, "url": "https://example.test/other"}
        for field, value in changes.items():
            with self.subTest(field=field):
                self.envelopes[self.remote_bytes] = copy.deepcopy(self.descriptors)
                self.envelopes[self.remote_bytes]["arm64"][field] = value
                with self.assertRaisesRegex(ValueError, "differs"):
                    publish_core.main()
                self.gh_mock.assert_not_called()

    def test_unverified_remote_manifest_is_rejected(self):
        self.releases[self.tag] = {}
        self.remote_bytes = b"unsigned payload"
        with self.assertRaisesRegex(ValueError, "invalid signature"):
            publish_core.main()
        self.gh_mock.assert_not_called()

    def test_unverified_stable_feed_is_not_overwritten(self):
        self.releases["core-stable"] = {}
        self.stable_bytes = b"unsigned payload"
        with self.assertRaisesRegex(ValueError, "invalid signature"):
            publish_core.main()
        self.gh_mock.assert_not_called()

    def test_failed_remote_hash_readback_never_advances_feed(self):
        for existing in (False, True):
            with self.subTest(existing=existing):
                self.releases = {self.tag: {}} if existing else {}
                self.gh_mock.reset_mock()
                self.archives["arm64"] = b"bad archive"
                with self.assertRaisesRegex(ValueError, "published archive"):
                    publish_core.main()
                self.assertFalse(any("core-stable" in call.args for call in self.gh_mock.call_args_list))

    def test_complete_draft_is_verified_before_undrafting(self):
        self.releases[self.tag] = self.complete_draft()
        publish_core.main()
        calls = [call.args for call in self.gh_mock.call_args_list]
        self.assertEqual([call[1] for call in calls], ["download", "edit", "create", "upload"])
        undraft_index = next(i for i, event in enumerate(self.events) if event[:3] == ("gh", "release", "edit"))
        for arch in publish_core.ARCHES:
            self.assertLess(self.events.index(("verify", b"remote envelope", arch)), undraft_index)
        self.assertEqual(self.uploads, [("core-stable", b"remote envelope")])

    def test_incomplete_draft_requires_cleanup_without_mutation(self):
        self.releases[self.tag] = {"draft": True, "assets": []}
        with self.assertRaisesRegex(RuntimeError, "manually remove"):
            publish_core.main()
        self.gh_mock.assert_not_called()

    def test_a_draft_with_any_other_file_is_not_published(self):
        # Whatever is in the draft becomes public with it.
        for state in ("uploaded", "starter"):
            self.releases[self.tag] = self.complete_draft()
            self.releases[self.tag]["assets"].append({"name": "debug-build.tar.gz", "state": state})
            with self.assertRaisesRegex(RuntimeError, "debug-build.tar.gz"):
                publish_core.main()
            self.gh_mock.assert_not_called()

    def test_companions_of_another_build_are_not_published(self):
        other = {"SHA256SUMS": self.companions["SHA256SUMS"].replace(self.descriptors["arm"]["sha256"], "0" * 64),
                 "build-metadata.json": self.companions["build-metadata.json"].replace("b" * 64, "e" * 64)}
        for name, text in other.items():
            for draft in (True, False):
                with self.subTest(name=name, draft=draft):
                    self.gh_mock.reset_mock()
                    self.releases = {self.tag: self.complete_draft()} if draft else {}
                    good = self.companions[name]
                    if draft:
                        self.companions[name] = text
                    else:
                        (self.out / name).write_text(text)
                    with self.assertRaisesRegex(ValueError, name):
                        publish_core.main()
                    self.assertEqual([call.args[1] for call in self.gh_mock.call_args_list], ["download"] if draft else [])
                    self.companions[name] = good
                    (self.out / name).write_text(good)

    def test_corrupt_complete_draft_is_not_published(self):
        self.releases[self.tag] = self.complete_draft()
        self.archives["arm64"] = b"bad archive"
        with self.assertRaisesRegex(ValueError, "draft archive"):
            publish_core.main()
        self.assertEqual([call.args[1] for call in self.gh_mock.call_args_list], ["download"])

    def test_local_archive_hash_checked_before_publish(self):
        archive = self.out / self.descriptors["arm"]["url"].rsplit("/", 1)[1]
        archive.write_bytes(b"changed")
        self.validation.stop()
        with self.assertRaisesRegex(ValueError, "archive size/hash differs"):
            publish_core.main()
        self.gh_mock.assert_not_called()

    def test_manifest_size_limit_checked_before_verification(self):
        with self.assertRaisesRegex(ValueError, "maximum size"):
            publish_core.verify_manifest(b"x" * 65537)
        self.verified_mock.assert_not_called()

    def test_a_core_of_another_build_is_not_published_with_this_recipe_s_notes(self):
        with mock.patch.dict(publish_core.RECIPE, build="r2"), self.assertRaisesRegex(ValueError, "built as r1, but the recipe is r2"):
            publish_core.main()
        self.gh_mock.assert_not_called()

    def test_published_notes_describe_each_recipe_source_edit(self):
        publish_core.main()
        create = self.gh_mock.call_args_list[0].args
        notes = Path(create[create.index("--notes-file") + 1]).read_text()
        self.assertTrue(publish_core.RECIPE["source_edits"])
        for note in publish_core.RECIPE["notes"] + [edit["note"] for edit in publish_core.RECIPE["source_edits"]]:
            self.assertIn("- " + note + "\n", notes)


class CoreReleaseNotesTests(unittest.TestCase):
    desc = {"version": "1.104.7", "build": "r3", "source_commit": "a" * 40}
    build_line = "- 基于 Tailscale 1.104.7 构建 ARM32 和 ARM64 精简合并核心，构建编号为 `r3`。\n"

    def notes(self, edits, notes=()):
        with mock.patch.dict(publish_core.RECIPE, source_edits=edits, notes=list(notes)):
            return publish_core.core_release_notes(self.desc)

    def test_recipe_notes_follow_the_build_line_and_precede_source_edits(self):
        edits = [{"path": "a.go", "old": "a\n", "new": "b\n", "note": "源码改动。"}]
        self.assertIn(self.build_line + "- 去掉了用不到的功能。\n- 源码改动。\n", self.notes(edits, ["去掉了用不到的功能。"]))

    def test_each_source_edit_is_listed_after_the_build_line(self):
        edits = [{"path": "a.go", "old": "a\n", "new": "b\n", "note": "第一处改动。"},
                 {"path": "b.go", "old": "a\n", "new": "b\n", "note": "第二处改动。"}]
        notes = self.notes(edits)
        self.assertIn(self.build_line + "- 第一处改动。\n- 第二处改动。\n", notes)
        self.assertIn("签名清单、SHA-256 校验值和构建信息见附件，构建信息里记录了对源码的改动。\n", notes)

    def test_notes_without_source_edits_keep_the_plain_source_line(self):
        notes = self.notes([])
        self.assertIn(self.build_line + "- 核心更新统一通过插件的签名通道进行", notes)
        self.assertIn("签名清单、SHA-256 校验值和构建信息见附件。\n", notes)
        self.assertNotIn("对源码的改动", notes)


class StableCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.helper = Path(self.temp.name) / "helper"
        self.helper.write_text("fixture")

    def test_missing_verifier_never_skips_build(self):
        with mock.patch.object(check_stable, "remote_manifest") as remote:
            self.assertEqual(check_stable.update_needed("1.102.4", self.helper.with_name("missing")), (True, None))
            remote.assert_not_called()

    def test_skip_only_when_verified_feed_is_same_or_newer(self):
        for version, build, needed in (("1.100.0", "r9", True), ("1.102.4", "r1", True),
                                       ("1.102.4", "r2", False), ("1.102.4", "r3", False), ("1.104.0", "r1", False)):
            with self.subTest(version=version, build=build), \
                 mock.patch.object(check_stable, "RECIPE", dict(check_stable.RECIPE, build="r2")), \
                 mock.patch.object(check_stable, "remote_manifest", return_value=(b"signed", {"arm": {"version": version, "build": build}})) as remote:
                self.assertEqual(check_stable.update_needed("1.102.4", self.helper), (needed, hashlib.sha256(b"signed").hexdigest()))
                remote.assert_called_once_with(publish_core.STABLE_URL, missing_ok=True, helper=self.helper)

    def test_missing_or_invalid_signed_feed_requests_build(self):
        with mock.patch.object(check_stable, "remote_manifest", return_value=(None, None)):
            self.assertEqual(check_stable.update_needed("1.102.4", self.helper), (True, None))
        for error in (ValueError("bad signature"), subprocess.CalledProcessError(1, "verify"), not_found()):
            with self.subTest(error=type(error)), mock.patch.object(check_stable, "remote_manifest", side_effect=error):
                self.assertEqual(check_stable.update_needed("1.102.4", self.helper), (True, None))

    def test_the_mirror_learns_which_feed_the_check_found(self):
        output = self.helper.with_name("output")
        for found in ((False, "f" * 64), (True, None)):
            output.write_text("")
            with self.subTest(found=found), mock.patch.object(sys, "argv", ["check_stable.py", "--version", "1.102.4"]), \
                 mock.patch.dict("os.environ", {"GITHUB_OUTPUT": str(output)}), \
                 mock.patch.object(check_stable, "source_commit", return_value="a" * 40), \
                 mock.patch.object(check_stable, "update_needed", return_value=found):
                check_stable.main()
                lines = output.read_text().splitlines()
                self.assertIn("feed=" + (found[1] or ""), lines)
                self.assertIn("needed=" + str(found[0]).lower(), lines)


if __name__ == "__main__":
    unittest.main()
