#!/usr/bin/env python3
"""Copy the signed stable feed and the archives it names to the download mirror.

The mirror is a fallback for routers that cannot reach GitHub. It is not
trusted: routers verify the feed signature and archive hashes themselves. This
tool still uploads only what the signed feed describes, archives first, so the
mirrored feed never names a file the mirror does not hold.

Routers read the feed before every download, so only the core it names is ever
asked for. Archives of older cores are removed once that feed is in place; they
stay available from their GitHub releases.

For a while after a release, GitHub's public address may still give the feed
from before. So the job that read or published the feed tells its SHA-256, and
no other feed is mirrored.
"""
import argparse
import datetime
import hashlib
import hmac
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree

from build_core import request
from publish_core import MAX_MANIFEST, REPO, STABLE_URL, verify_manifest

BUCKET = "tailscale-core"
RELEASES = f"https://github.com/{REPO}/releases/download/"
IMMUTABLE = "public, max-age=31536000, immutable"
EMPTY = hashlib.sha256(b"").hexdigest()
# Seconds between two looks at the feed, and how long the right one may take.
PAUSE, PATIENCE = 10, 600
ARCHIVE = re.compile(r"core-v([0-9]+)\.([0-9]*[02468])\.([0-9]+)-r([1-9][0-9]{0,5})/tailscale-core_\1\.\2\.\3_r\4_(?:arm|arm64)\.tar\.gz")


def core_of(key):
    """Return a core archive's (major, minor, patch, build), or None for any
    other object. Only stable versions, with an even minor, are published."""
    match = ARCHIVE.fullmatch(key)
    return match and tuple(map(int, match.groups()))


def encoded(query):
    """Return a query string in the one form that is both sent and signed."""
    return "&".join(sorted("=".join(urllib.request.quote(part, safe="-_.~") for part in pair) for pair in query))


def signature(method, host, path, headers, payload_hash, region, key_id, secret, stamp, query=()):
    """Return the AWS Signature Version 4 Authorization header value."""
    signed = {name.lower(): " ".join(value.split()) for name, value in headers.items()}
    signed.update({"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": stamp})
    names = ";".join(sorted(signed))
    canonical = "\n".join([method, urllib.request.quote(path, safe="/-_.~"), encoded(query),
                           "".join(f"{name}:{signed[name]}\n" for name in sorted(signed)), names, payload_hash])
    scope = f"{stamp[:8]}/{region}/s3/aws4_request"
    text = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = ("AWS4" + secret).encode()
    for part in (stamp[:8], region, "s3", "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    digest = hmac.new(key, text.encode(), hashlib.sha256).hexdigest()
    return f"AWS4-HMAC-SHA256 Credential={key_id}/{scope}, SignedHeaders={names}, Signature={digest}"


class Bucket:
    """The S3 operations the mirror needs, on one R2 bucket."""

    def __init__(self, account, key_id, secret, token=None):
        self.host = f"{account}.r2.cloudflarestorage.com"
        self.key_id, self.secret, self.token = key_id, secret, token

    def call(self, method, key, body=b"", headers=None, query=()):
        headers = dict(headers or {})
        if self.token:
            headers["x-amz-security-token"] = self.token
        path = f"/{BUCKET}/{key}" if key else f"/{BUCKET}"
        payload_hash = hashlib.sha256(body).hexdigest() if body else EMPTY
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        headers["Authorization"] = signature(method, self.host, path, headers, payload_hash, "auto",
                                             self.key_id, self.secret, stamp, query)
        headers.update({"x-amz-content-sha256": payload_hash, "x-amz-date": stamp})
        url = f"https://{self.host}{path}" + ("?" + encoded(query) if query else "")
        call = urllib.request.Request(url, data=body or None, method=method, headers=headers)
        return urllib.request.urlopen(call, timeout=300)

    def get(self, key):
        try:
            with self.call("GET", key) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
            error.close()
            return None

    def put(self, key, data, cache_control, content_type):
        self.call("PUT", key, data, {"Cache-Control": cache_control, "Content-Type": content_type}).close()

    def keys(self):
        """Return the name of every object; a listing arrives in pages."""
        found, token = [], ""
        while True:
            with self.call("GET", "", query=[("list-type", "2")] + ([("continuation-token", token)] if token else [])) as response:
                page = xml.etree.ElementTree.fromstring(response.read())
            found += [name.text for name in page.iterfind("{*}Contents/{*}Key")]
            if page.findtext("{*}IsTruncated") != "true":
                return found
            last, token = token, page.findtext("{*}NextContinuationToken")
            if not token or token == last:
                raise ValueError("the bucket listing does not say where it continues")

    def delete(self, key):
        self.call("DELETE", key).close()


def download(url, limit):
    with request(url) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("download exceeds the signed size: " + url)
    return data


def matches(data, artifact):
    return data is not None and len(data) == artifact["size"] and hashlib.sha256(data).hexdigest() == artifact["sha256"]


def public_feed(expected, fetch, pause):
    """Return the feed with this SHA-256 as soon as GitHub gives it."""
    for waited in range(0, PATIENCE + 1, PAUSE):
        if waited:
            pause(PAUSE)
        try:
            feed = fetch(STABLE_URL, MAX_MANIFEST)
        except urllib.error.HTTPError as error:
            if error.code not in (404, 500, 502, 503, 504):
                raise
            error.close()
            answer = f"status {error.code}"
        else:
            if hashlib.sha256(feed).hexdigest() == expected:
                return feed
            answer = "another feed"
        print(f"after {waited} s GitHub still gives {answer}", flush=True)
    raise RuntimeError("GitHub does not give the feed that this run is about; the mirror was left as it was")


def mirror(bucket, expected, fetch=download, verify=verify_manifest, pause=time.sleep):
    """Bring the bucket to the core alone that the signed stable feed with the
    SHA-256 expected names; return the uploaded and the removed keys."""
    feed = public_feed(expected, fetch, pause)
    uploaded, cores = [], []
    for arch, artifact in sorted(verify(feed).items()):
        if not artifact["url"].startswith(RELEASES):
            raise ValueError("signed feed names a foreign download: " + arch)
        key = artifact["url"][len(RELEASES):]
        cores.append(core_of(key))
        if cores[-1] is None:
            raise ValueError("signed feed names something other than a core archive: " + arch)
        # Two archives are little to read back, before and after an upload, and
        # once the older cores are removed a damaged one would leave routers
        # without a mirror. They check the size as well as the hash.
        if matches(bucket.get(key), artifact):
            continue
        data = fetch(artifact["url"], artifact["size"])
        if not matches(data, artifact):
            raise ValueError("published archive differs from the signed feed: " + arch)
        bucket.put(key, data, IMMUTABLE, "application/gzip")
        if not matches(bucket.get(key), artifact):
            raise ValueError("the mirror does not hold what was uploaded; no archive was removed: " + arch)
        uploaded.append(key)
    key = STABLE_URL[len(RELEASES):]
    if bucket.get(key) != feed:
        # The feed is replaced in place; caches must ask again every time.
        bucket.put(key, feed, "no-cache", "application/json")
        if bucket.get(key) != feed:
            raise ValueError("the mirror still serves another feed; no archive was removed")
        uploaded.append(key)
    # Only names this tool gives, and only of cores older than the feed's.
    removed = [key for key in bucket.keys() if (core_of(key) or min(cores)) < min(cores)]
    for key in removed:
        bucket.delete(key)
    return uploaded, removed


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--feed", required=True, help="SHA-256 of the feed to mirror")
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{64}", args.feed):
        parser.error("--feed is not a SHA-256")
    names = ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    account, key_id, secret = (os.environ.get(name, "") for name in names)
    if not (account and key_id and secret):
        print("::notice::Mirror credentials are not configured; nothing was mirrored.")
        return 0
    uploaded, removed = mirror(Bucket(account, key_id, secret, os.environ.get("R2_SESSION_TOKEN")), args.feed)
    for action, keys in (("uploaded", uploaded), ("removed", removed)):
        if keys:
            print(action + ": " + ", ".join(keys))
    if not uploaded and not removed:
        print("mirror is current")
    return 0


if __name__ == "__main__":
    sys.exit(main())
