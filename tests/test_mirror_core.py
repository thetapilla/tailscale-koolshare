import hashlib
import io
from pathlib import Path
import sys
import unittest
from unittest import mock
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import mirror_core


class FakeBucket:
    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.puts = []
        self.log = []  # every change, in order

    def get(self, key):
        return self.objects.get(key)

    def put(self, key, data, cache_control, content_type):
        self.objects[key] = data
        self.puts.append((key, cache_control, content_type))
        self.log.append("put " + key)

    def keys(self):
        return sorted(self.objects)

    def delete(self, key):
        del self.objects[key]
        self.log.append("delete " + key)


class MirrorTests(unittest.TestCase):
    def setUp(self):
        self.feed = b'{"payload":"signed","signature":"feed"}'
        self.archives = {arch: (arch + "-archive").encode() * 64 for arch in ("arm", "arm64")}
        self.keys = {arch: f"core-v1.104.6-r2/tailscale-core_1.104.6_r2_{arch}.tar.gz" for arch in self.archives}
        self.descriptors = {arch: {"url": mirror_core.RELEASES + self.keys[arch], "size": len(data),
                                   "sha256": hashlib.sha256(data).hexdigest()}
                            for arch, data in self.archives.items()}
        self.fetched = []
        self.early = []  # what GitHub answers before it gives the feed that is public now

    def fetch(self, url, limit):
        self.fetched.append(url)
        if url == mirror_core.STABLE_URL:
            answer = self.early.pop(0) if self.early else self.feed
            if isinstance(answer, Exception):
                raise answer
            return answer
        return next(data for arch, data in self.archives.items() if url.endswith(self.keys[arch]))

    def run_mirror(self, bucket, pause=None):
        return mirror_core.mirror(bucket, hashlib.sha256(self.feed).hexdigest(), fetch=self.fetch, verify=lambda feed: self.descriptors, pause=pause)

    def test_archives_are_uploaded_before_the_feed_that_names_them(self):
        bucket = FakeBucket()
        uploaded = self.run_mirror(bucket)
        self.assertEqual(uploaded, ([self.keys["arm"], self.keys["arm64"], "core-stable/manifest.json"], []))
        self.assertEqual(bucket.puts, [(self.keys["arm"], mirror_core.IMMUTABLE, "application/gzip"),
                                       (self.keys["arm64"], mirror_core.IMMUTABLE, "application/gzip"),
                                       ("core-stable/manifest.json", "no-cache", "application/json")])
        self.assertEqual(bucket.objects["core-stable/manifest.json"], self.feed)
        self.assertEqual(bucket.objects[self.keys["arm64"]], self.archives["arm64"])

    def test_current_mirror_is_left_untouched_and_downloads_nothing_again(self):
        bucket = FakeBucket()
        self.run_mirror(bucket)
        bucket.puts.clear()
        self.fetched.clear()
        self.assertEqual(self.run_mirror(bucket), ([], []))
        self.assertEqual(bucket.puts, [])
        self.assertEqual(self.fetched, [mirror_core.STABLE_URL])

    def test_the_feed_from_before_the_release_is_waited_out(self):
        bucket = FakeBucket()
        self.run_mirror(bucket)
        before, self.feed = self.feed, b'{"payload":"newer","signature":"feed"}'
        # While it is replaced there may be none at all for a moment.
        self.early, pauses = [before, urllib.error.HTTPError(mirror_core.STABLE_URL, 404, "not found", {}, None), before], []
        self.assertEqual(self.run_mirror(bucket, pauses.append), (["core-stable/manifest.json"], []))
        self.assertEqual(bucket.objects["core-stable/manifest.json"], self.feed)
        self.assertEqual(pauses, [mirror_core.PAUSE] * 3)

    def test_another_feed_never_takes_the_mirror_back(self):
        bucket = FakeBucket()
        self.run_mirror(bucket)
        bucket.log.clear()
        self.early, pauses = [b'{"payload":"older","signature":"feed"}'] * 1000, []
        with self.assertRaisesRegex(RuntimeError, "left as it was"):
            self.run_mirror(bucket, pauses.append)
        self.assertEqual((bucket.log, bucket.objects["core-stable/manifest.json"]), ([], self.feed))
        self.assertEqual(sum(pauses), mirror_core.PATIENCE)

    def test_a_refused_request_is_not_waited_out(self):
        self.early = [urllib.error.HTTPError(mirror_core.STABLE_URL, 403, "forbidden", {}, None)]
        with self.assertRaises(urllib.error.HTTPError):
            self.run_mirror(FakeBucket())

    def test_missing_archive_and_stale_feed_are_repaired(self):
        bucket = FakeBucket()
        self.run_mirror(bucket)
        del bucket.objects[self.keys["arm"]]
        bucket.objects["core-stable/manifest.json"] = b"older feed"
        bucket.puts.clear()
        self.assertEqual(self.run_mirror(bucket), ([self.keys["arm"], "core-stable/manifest.json"], []))

    def test_a_damaged_archive_of_the_right_size_is_replaced(self):
        # Once the older cores are gone nothing else is left to download.
        bucket = FakeBucket()
        self.run_mirror(bucket)
        good = bucket.objects[self.keys["arm"]]
        bucket.objects[self.keys["arm"]] = b"!" + good[1:]
        self.assertEqual(self.run_mirror(bucket), ([self.keys["arm"]], []))
        self.assertEqual(bucket.objects[self.keys["arm"]], good)

    def archive(self, version, build, arch="arm"):
        return f"core-v{version}-{build}/tailscale-core_{version}_{build}_{arch}.tar.gz"

    def test_an_archive_that_did_not_arrive_whole_removes_nothing(self):
        old = self.archive("1.104.5", "r2")
        bucket = FakeBucket({old: b"old", "core-stable/manifest.json": b"older feed"})
        put = bucket.put
        with mock.patch.object(bucket, "put", side_effect=lambda key, data, *rest: put(key, data[:-1], *rest)), \
                self.assertRaisesRegex(ValueError, "does not hold what was uploaded"):
            self.run_mirror(bucket)
        self.assertEqual((bucket.objects[old], bucket.objects["core-stable/manifest.json"]), (b"old", b"older feed"))

    def test_a_feed_that_names_the_wrong_size_changes_nothing(self):
        # Routers check the size as well: they would refuse the archive.
        bucket = FakeBucket()
        self.run_mirror(bucket)
        old = self.archive("1.104.5", "r2")
        bucket.objects.update({old: b"old", "core-stable/manifest.json": b"older feed"})
        self.descriptors["arm"]["size"] += 1
        with self.assertRaisesRegex(ValueError, "differs from the signed feed"):
            self.run_mirror(bucket)
        self.assertEqual((bucket.objects[old], bucket.objects["core-stable/manifest.json"]), (b"old", b"older feed"))

    def test_older_cores_are_removed_only_after_the_new_feed_is_in_place(self):
        old = [self.archive(version, build, arch) for version, build in (("1.104.6", "r1"), ("1.104.5", "r12"), ("1.98.10", "r2"))  # stable versions are even
               for arch in ("arm", "arm64")]
        bucket = FakeBucket({**{key: b"old" for key in old}, "core-stable/manifest.json": b"older feed"})
        uploaded, removed = self.run_mirror(bucket)
        self.assertEqual(uploaded, [self.keys["arm"], self.keys["arm64"], "core-stable/manifest.json"])
        self.assertEqual(sorted(removed), sorted(old))
        self.assertEqual(bucket.log[:3], ["put " + key for key in uploaded])
        self.assertEqual(bucket.log[3:], ["delete " + key for key in removed])
        self.assertEqual(sorted(bucket.objects), sorted([*self.keys.values(), "core-stable/manifest.json"]))

    def test_only_archives_of_an_older_core_are_removed(self):
        keep = [self.archive("1.104.6", "r3"), self.archive("1.104.10", "r1", "arm64"), self.archive("1.106.0", "r1"),
                "core-v1.104.5-r2/build-metadata.json", "core-v1.104.5-r2/tailscale-core_1.104.4_r2_arm.tar.gz",
                "core-v1.104.5-r2/tailscale-core_1.104.5_r2_mips.tar.gz", "core-v1.104.5-r2/tailscale-core_1.104.5_r2_arm.tar.gz.bak",
                "backup/" + self.archive("1.104.5", "r2"), "core-stable/manifest.json.old", "index.html",
                *(self.archive("1.104.5", build) for build in ("r0", "r02", "r1000000")),  # no published build is named so
                self.archive("1.103.1", "r2"), self.archive("1.104.５", "r2")]  # nor a development version, nor other digits
        bucket = FakeBucket({**{key: b"kept" for key in keep}, self.archive("1.104.5", "r2"): b"old"})
        self.assertEqual(self.run_mirror(bucket)[1], [self.archive("1.104.5", "r2")])
        self.assertEqual(sorted(bucket.objects), sorted([*keep, *self.keys.values(), "core-stable/manifest.json"]))

    def test_a_feed_that_did_not_change_over_keeps_every_archive(self):
        old = self.archive("1.104.5", "r2")
        bucket = FakeBucket({old: b"old", "core-stable/manifest.json": b"older feed"})
        get = bucket.get
        with mock.patch.object(bucket, "get", side_effect=lambda key: b"older feed" if key == "core-stable/manifest.json" else get(key)), \
                self.assertRaisesRegex(ValueError, "still serves another feed"):
            self.run_mirror(bucket)
        self.assertIn(old, bucket.objects)

    def test_a_failed_removal_fails_the_run_and_the_next_one_finishes(self):
        old = [self.archive("1.104.5", "r2", arch) for arch in ("arm", "arm64")]
        bucket = FakeBucket({key: b"old" for key in old})
        with mock.patch.object(bucket, "delete", side_effect=OSError("denied")), self.assertRaisesRegex(OSError, "denied"):
            self.run_mirror(bucket)
        self.assertEqual(bucket.objects["core-stable/manifest.json"], self.feed)
        self.assertEqual(self.run_mirror(bucket), ([], old))

    def test_archive_that_differs_from_the_signed_feed_stops_before_any_feed_upload(self):
        for change in ("content", "size"):
            with self.subTest(change=change):
                bucket = FakeBucket()
                good = self.archives["arm64"]
                self.archives["arm64"] = good[:-1] + b"!" if change == "content" else good + b"!"
                with self.assertRaisesRegex(ValueError, "differs from the signed feed"):
                    self.run_mirror(bucket)
                self.archives["arm64"] = good
                self.assertEqual([key for key, _, _ in bucket.puts], [self.keys["arm"]])
                self.assertNotIn("core-stable/manifest.json", bucket.objects)

    def test_signed_feed_cannot_send_the_mirror_elsewhere(self):
        self.descriptors["arm"]["url"] = "https://example.test/core.tar.gz"
        bucket = FakeBucket()
        with self.assertRaisesRegex(ValueError, "foreign download"):
            self.run_mirror(bucket)
        self.assertEqual(bucket.puts, [])

    def test_unverified_feed_is_never_mirrored(self):
        bucket = FakeBucket()

        def reject(feed):
            raise ValueError("bad signature")

        with self.assertRaisesRegex(ValueError, "bad signature"):
            mirror_core.mirror(bucket, hashlib.sha256(self.feed).hexdigest(), fetch=self.fetch, verify=reject)
        self.assertEqual(bucket.puts, [])

    def test_a_feed_lost_between_the_jobs_is_an_error(self):
        # Without its SHA-256 any feed would do, the one from before as well.
        feed = hashlib.sha256(self.feed).hexdigest()
        credentials = {"R2_ACCOUNT_ID": "account", "R2_ACCESS_KEY_ID": "id", "R2_SECRET_ACCESS_KEY": "secret"}
        with mock.patch.dict("os.environ", credentials), mock.patch.object(mirror_core, "mirror", return_value=([], [])) as mirror, \
                mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            for args in ([], ["--feed", ""], ["--feed", feed[1:]]):
                with self.subTest(args=args), mock.patch.object(sys, "argv", ["mirror_core.py", *args]), self.assertRaises(SystemExit):
                    mirror_core.main()
            mirror.assert_not_called()
            with mock.patch.object(sys, "argv", ["mirror_core.py", "--feed", feed]):
                self.assertEqual(mirror_core.main(), 0)
            self.assertEqual(mirror.call_args.args[1], feed)

    def test_missing_credentials_skip_without_failing_the_release(self):
        output = io.StringIO()
        with mock.patch.dict("os.environ", {"R2_ACCOUNT_ID": "account", "R2_ACCESS_KEY_ID": "", "R2_SECRET_ACCESS_KEY": ""}), \
                mock.patch.object(sys, "argv", ["mirror_core.py", "--feed", "0" * 64]), \
                mock.patch.object(mirror_core, "mirror", side_effect=AssertionError("mirrored")), \
                mock.patch("sys.stdout", output):
            self.assertEqual(mirror_core.main(), 0)
        self.assertIn("not configured", output.getvalue())

    def test_request_signature_matches_the_published_reference_value(self):
        # "GET Object" example from the Amazon S3 Signature Version 4 documentation.
        value = mirror_core.signature("GET", "examplebucket.s3.amazonaws.com", "/test.txt", {"Range": "bytes=0-9"},
                                      mirror_core.EMPTY, "us-east-1", "AKIAIOSFODNN7EXAMPLE",
                                      "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "20130524T000000Z")
        self.assertEqual(value, "AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, "
                                "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
                                "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")

    def test_request_signature_covers_the_query(self):
        # "GET Bucket Lifecycle" and "Get Bucket (List Objects)" from the same documentation.
        for query, expected in (((("lifecycle", ""),), "fea454ca298b7da1c68078a5d1bdbfbbe0d65c699e0f91ac7a200a0136783543"),
                                ((("prefix", "J"), ("max-keys", "2")), "34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7")):
            value = mirror_core.signature("GET", "examplebucket.s3.amazonaws.com", "/", {}, mirror_core.EMPTY, "us-east-1", "AKIAIOSFODNN7EXAMPLE",
                                          "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "20130524T000000Z", query)
            self.assertEqual(value.rpartition("Signature=")[2], expected)

    def test_listing_follows_every_page_and_deletes_by_exact_key(self):
        page = '<?xml version="1.0"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">%s<IsTruncated>%s</IsTruncated>%s</ListBucketResult>'
        answers = [page % ("<Contents><Key>a/1</Key></Contents><Contents><Key>b &amp; c</Key></Contents>", "true", "<NextContinuationToken>t/1+=</NextContinuationToken>"),
                   page % ("<Contents><Key>d</Key></Contents>", "false", ""), ""]
        calls = []

        def answer(request, timeout):
            calls.append((request.get_method(), request.full_url))
            return io.BytesIO(answers[len(calls) - 1].encode())

        bucket = mirror_core.Bucket("account", "id", "secret")
        with mock.patch.object(mirror_core.urllib.request, "urlopen", side_effect=answer):
            self.assertEqual(bucket.keys(), ["a/1", "b & c", "d"])
            bucket.delete("a/1")
        base = "https://account.r2.cloudflarestorage.com/tailscale-core"
        self.assertEqual(calls, [("GET", base + "?list-type=2"), ("GET", base + "?continuation-token=t%2F1%2B%3D&list-type=2"), ("DELETE", base + "/a/1")])

    def test_a_listing_that_cannot_continue_is_an_error(self):
        broken = b"<ListBucketResult><Contents><Key>a</Key></Contents><IsTruncated>true</IsTruncated></ListBucketResult>"
        with mock.patch.object(mirror_core.urllib.request, "urlopen", side_effect=lambda *a, **k: io.BytesIO(broken)), \
                self.assertRaisesRegex(ValueError, "listing"):
            mirror_core.Bucket("account", "id", "secret").keys()


if __name__ == "__main__":
    unittest.main()
