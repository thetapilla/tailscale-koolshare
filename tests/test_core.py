"""Core transaction fault injection on isolated files and mock commands.

Cryptographic/ELF/archive validation is tested by the Go helper tests. Here the
helper reports deterministic failures so transaction ordering, lifecycle locks,
state preservation and recovery can be checked without networking or routers.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

import test_backend as backend


CORE_COMMANDS = r'''
    if args[0]=='sha256':
        import hashlib
        if read('fault.json','')=='read-hash':sys.exit(1)
        print(hashlib.sha256(Path(args[1]).read_bytes()).hexdigest())
    elif args[0]=='fetch':
        kind='manifest' if args[1].endswith('manifest.json') else 'archive'
        if read('fault.json','')=='fetch-'+kind:
            # The reasons come on standard error; a crash prints more after its first line.
            sys.stderr.write(read('fetch-failure.json','GitHub 连接超时，镜像连接被重置\n'));sys.exit(1)
        Path(args[2]).write_text(json.dumps(read('feed.json',{})))
        if read('mirror.json','') in (kind,'both'):print('mirror')
    elif args[0]=='verify':
        if read('fault.json','')=='signature':sys.exit(1)
        print(json.dumps(read('feed.json',{})))
    elif args[0]=='extract':
        import hashlib
        if read('fault.json','')=='archive-hash':sys.exit(1)
        desc=json.loads(Path(args[2]).read_text());dest=Path(args[3]);dest.mkdir(parents=True)
        data=('version:'+desc['version']+'\n'+desc['source_commit']+'\n').encode()
        if read('fault.json','')=='binary-hash':data+=b'corruption'
        (dest/'tailscale.combined').write_bytes(data);(dest/'tailscale.combined').chmod(0o755)
        (dest/'descriptor.json').write_text(json.dumps(desc))
        for name in ('tailscale','tailscaled'):(dest/name).symlink_to('tailscale.combined')
    elif args[0]=='atomic-link':
        if read('fault.json','')=='switch-link' and args[1]==read('feed-target.json',''):sys.exit(1)
        path=Path(args[2]);temp=path.with_name('.link-'+str(os.getpid()))
        temp.symlink_to(args[1]);temp.replace(path)
    elif args[0]=='compare':
        a,b=[tuple(map(int,x.split('.'))) for x in args[1:]]
        print((a>b)-(a<b))
    elif args[0]=='quote':
'''

EXTRA_COMMANDS = r'''
elif name=='df':
    value=read('space.json',102400)
    if isinstance(value,list):
        available=value[0]
        if len(value)>1:write('space.json',value[1:])
    else:available=value
    print('Filesystem 1024-blocks Used Available Capacity Mounted on')
    print('mock 200000 10000 '+str(available)+' 5% /isolated')
elif name=='sync':pass
elif name=='cp':
    import subprocess
    if read('fault.json','')=='persistent-copy' and '/.candidate-' in args[-1]:
        dest=Path(args[-1]);dest.mkdir(parents=True,exist_ok=True)
        (dest/'partial-copy').write_text('incomplete');sys.exit(1)
    sys.exit(subprocess.run(['/bin/cp',*args]).returncode)
'''

# What a real core keeps in its state file. A login adds a profile, a logout
# removes it but leaves _current-profile. The core omits HaveNodeKey when it is
# false, so a status without a key reads as null.
IDENTITY = '{"_current-profile":"cHJvZmlsZS1kNDBh","_machinekey":"a2V5","profile-d40a":"original-identity-and-current-preferences"}'
LOGGED_OUT = '{"_current-profile":"cHJvZmlsZS1kNDBh","_machinekey":"a2V5","_profiles":"e30="}'
SNAPSHOT = IDENTITY.replace("original-identity-and-current-preferences", "snapshot-identity-before-update")

LIFECYCLE = r'''
ts_stop() {
    printf 'stop %s\n' "$(readlink "$DATA/current")" >>"$RUN/lifecycle"
    [ ! -f "$MOCK_ROOT/fail-stop" ]
}
ts_start() {
    local target
    target=$(readlink "$DATA/current")
    printf 'start %s\n' "$target" >>"$RUN/lifecycle"
    # Another page saves a retention choice, once, while the update runs.
    if [ -f "$MOCK_ROOT/save-keep-during-start" ]; then
        dbus set "tailscale_core_keep_previous=$(cat "$MOCK_ROOT/save-keep-during-start")"
        rm -f "$MOCK_ROOT/save-keep-during-start"
    fi
    if [ -f "$MOCK_ROOT/fail-start-target" ] && [ "$(cat "$MOCK_ROOT/fail-start-target")" = "$target" ]; then
        printf 'candidate-mutated-identity' >"$STATE"
        return 1
    fi
    return 0
}
'''


class CoreTests(unittest.TestCase):
    write = backend.BackendTests.write
    read = backend.BackendTests.read
    calls = backend.BackendTests.calls
    entry = backend.BackendTests.entry
    tearDown = backend.BackendTests.tearDown

    def setUp(self):
        backend.BackendTests.setUp(self)
        script = backend.MOCK.replace("    if args[0]=='quote':", CORE_COMMANDS.rstrip())
        script = script.replace("elif name=='cru':pass", "elif name=='cru':pass" + EXTRA_COMMANDS)
        # Another page saves a retention choice while a reply is delivered.
        script = script.replace("        body=args[args.index(option)+1]\n", """        body=args[args.index(option)+1]
        if (root/'save-keep-during-reply').exists():
            data=read('config.json',{});data['tailscale_core_keep_previous']=(root/'save-keep-during-reply').read_text()
            write('config.json',data);(root/'save-keep-during-reply').unlink()
""")
        script = script.replace("elif args[0]=='version':print('1.102.4')", "elif args[0]=='version':print(Path(args[1]).read_text().splitlines()[0].split(':',1)[1])")
        script = script.replace("sample=json.dumps(value)", "current=Path(os.environ['TSKS_ROOT'])/'tailscale/current';value.setdefault('version',json.loads((current/'descriptor.json').read_text())['version']);value.update(read('status-by-core.json',{}).get(os.readlink(current),{}));sample=json.dumps(value)")
        self.command.write_text(script.replace("#!/usr/bin/env python3", "#!" + sys.executable + " -S"))
        for name in ("df", "sync", "cp"):
            (self.mock / name).symlink_to(self.command)
        self.data = self.ks / "tailscale"
        shutil.rmtree(self.data / "current")
        self.old = self.make_core("1.102.4", "r2", "a" * 40)
        (self.data / "current").symlink_to(self.old)
        (self.data / "arch").write_text("arm\n")
        (self.data / "release.pub").write_text("test-public-key\n")
        (self.base / "proc").mkdir(exist_ok=True)
        (self.base / "proc/meminfo").write_text("MemAvailable: 100000 kB\nMemFree: 100000 kB\n")
        self.state = self.ks / "configs/tailscale/tailscaled.state"
        self.state.write_text(IDENTITY)
        # Omitted versions default to the active core. Explicit fixture values
        # must reach the self-check unchanged so mismatches can be detected.
        self.status.pop("version")
        self.write("status.json", self.status)
        self.newdesc = self.descriptor("1.104.1", "r1", "9a522a9786c97eb7910c01ccb7bd66557b04c910")
        self.offer(self.newdesc)

    @staticmethod
    def descriptor(version, build, commit):
        binary = f"version:{version}\n{commit}\n".encode()
        return dict(version=version, build=build, arch="arm", source_commit=commit,
                    recipe_sha256="c" * 64, binary_sha256=hashlib.sha256(binary).hexdigest(),
                    unpacked_size=len(binary), size=1024, sha256="d" * 64,
                    url=f"https://github.com/thetapilla/tailscale-koolshare/releases/download/core-v{version}-{build}/tailscale-core_{version}_{build}_arm.tar.gz")

    def make_core(self, version, build, commit):
        descriptor = self.descriptor(version, build, commit)
        target = f"cores/{version}-{build}-arm"
        folder = self.data / target
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "descriptor.json").write_text(json.dumps(descriptor))
        (folder / "tailscale.combined").write_text(f"version:{version}\n{commit}\n")
        (folder / "tailscale.combined").chmod(0o755)
        for name in ("tailscale", "tailscaled"):
            link = folder / name
            if not link.exists():
                link.symlink_to("tailscale.combined")
        return target

    def offer(self, descriptor):
        self.write("feed.json", descriptor)
        self.new = f"cores/{descriptor['version']}-{descriptor['build']}-{descriptor['arch']}"
        self.write("feed-target.json", self.new)

    def shell(self, code, check=True):
        # Backend fixture calls this before core fixtures exist; sourcing has no
        # effects and lets all subsequent calls use the same shared lock.
        return backend.BackendTests.shell(self, '. "$TSKS_ROOT/scripts/tailscale_core_lib.sh"; ' + LIFECYCLE + "\n" + code, check=check)

    def lifecycle(self):
        path = self.run / "lifecycle"
        return path.read_text().splitlines() if path.exists() else []

    def assert_untouched(self):
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        self.assertEqual(self.state.read_text(), IDENTITY)
        self.assertEqual(self.lifecycle(), [])
        self.assertFalse((self.data / "update.txn").exists())

    def journal(self, phase, had_state="1", enabled="1", back=False):
        """An interrupted switch to the new core, or with back from it to the old one."""
        self.make_core(self.newdesc["version"], self.newdesc["build"], self.newdesc["source_commit"])
        old, new = (self.new, self.old) if back else (self.old, self.new)
        journal = dict(phase=phase, old=old, new=new, had_state=had_state, enabled=enabled)
        (self.data / "update.txn").write_text(json.dumps(journal))
        (self.data / "current").unlink()
        (self.data / "current").symlink_to(new if phase in ("switched", "committed") else old)
        if had_state == "1" and phase != "prepared":
            (self.data / "update.state").write_text(SNAPSHOT)
        self.state.write_text("identity-at-interruption")

    def test_verified_update_commits_and_preserves_identity(self):
        self.shell("ts_lock; ts_job_begin 101; ts_core_update")
        self.assertEqual(os.readlink(self.data / "current"), self.new)
        self.assertEqual(os.readlink(self.data / "previous"), self.old)
        self.assertEqual(self.state.read_text(), IDENTITY)
        self.assertEqual(self.lifecycle(), [f"stop {self.old}", f"start {self.new}"])
        self.assertFalse((self.data / "update.txn").exists())
        self.assertFalse((self.data / "update.state").exists())

    def test_normalized_stamped_release_status_commits_with_full_version_preserved(self):
        for version_long in ("1.104.1-t9a522a978", "1.104.1-t9a522a978-g123456abc", "1.104.1"):
            with self.subTest(version_long=version_long):
                self.write("status-by-core.json", {self.new: {
                    "version": "1.104.1", "version_long": version_long}})
                self.shell("ts_lock; ts_job_begin 116; ts_core_update")
                self.assertEqual(os.readlink(self.data / "current"), self.new)
                self.assertEqual(self.state.read_text(), IDENTITY)
                self.assertEqual(json.loads((self.run / "core-health.json").read_text())["version_long"], version_long)
                (self.data / "current").unlink()
                (self.data / "current").symlink_to(self.old)

    def test_same_release_with_different_running_source_rolls_back(self):
        for version_long in ("1.104.1-t123456abc", "1.104.1-t123456abc-g9a522a978"):
            with self.subTest(version_long=version_long):
                self.write("status-by-core.json", {self.new: {
                    "version": "1.104.1", "version_long": version_long}})
                result = self.shell("ts_lock; ts_core_update", check=False)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(os.readlink(self.data / "current"), self.old)
                self.assertEqual(self.state.read_text(), IDENTITY)
                self.assertIn("运行核心的源码版本与发布记录不符", (self.run / "events.log").read_text())

    def test_legacy_target_without_source_metadata_accepts_matching_release(self):
        target = self.make_core("1.94.2", "legacy", "e" * 40)
        descriptor_path = self.data / target / "descriptor.json"
        descriptor = json.loads(descriptor_path.read_text())
        descriptor.pop("source_commit")
        descriptor_path.write_text(json.dumps(descriptor))
        self.write("status-by-core.json", {target: {
            "version": "1.94.2", "version_long": "1.94.2-teeeeeeeee"}})
        self.shell(f"ts_lock; ts_core_switch {target}")
        self.assertEqual(os.readlink(self.data / "current"), target)
        self.assertEqual(self.state.read_text(), IDENTITY)

    def test_actual_version_mismatch_and_nonrelease_versions_roll_back(self):
        for version in ("1.104.10", "1.102.4", "1.104.1evil", "1.104.1-rc1",
                        "1.104.1-dev20261008-t9a522a978", "1.104.1-t9a522a978-dirty"):
            with self.subTest(version=version):
                self.write("status-by-core.json", {self.new: {"version": version}})
                result = self.shell("ts_lock; ts_job_begin 117; ts_core_update", check=False)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(os.readlink(self.data / "current"), self.old)
                self.assertEqual(self.state.read_text(), IDENTITY)
                self.assertIn("版本不匹配", (self.run / "events.log").read_text())

    def test_transient_api_failure_or_loading_identity_is_resampled(self):
        for transient in (None, dict(self.status, ok=False), dict(self.status, node_id="", backend_state="Starting")):
            with self.subTest(transient=transient):
                self.write("status-queue.json", [self.status, transient, self.status])
                self.shell("ts_lock; ts_core_update")
                self.assertEqual(os.readlink(self.data / "current"), self.new)
                self.assertEqual(self.state.read_text(), IDENTITY)
                (self.data / "current").unlink()
                (self.data / "current").symlink_to(self.old)

    def test_missing_identity_and_unknown_key_rolls_back_after_bounded_wait(self):
        self.write("status-by-core.json", {self.new: {"node_id": "", "have_node_key": None}})
        result = self.shell("ts_lock; ts_core_update", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        self.assertEqual(self.state.read_text(), IDENTITY)
        self.assertIn("未能确认原有设备身份", (self.run / "events.log").read_text())

    def test_explicit_node_key_loss_rolls_back(self):
        self.write("status-by-core.json", {self.new: {"node_id": "", "have_node_key": False,
                                                     "backend_state": "Starting"}})
        result = self.shell("ts_lock; ts_core_update", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        self.assertEqual(self.state.read_text(), IDENTITY)
        self.assertIn("原有设备密钥不可用", (self.run / "events.log").read_text())

    def test_a_lost_login_rolls_back_even_when_the_old_status_was_unreadable(self):
        # The old core did not answer before the switch; its saved state still
        # tells whether it was logged in.
        lost = {"node_id": "", "backend_state": "NeedsLogin", "have_node_key": None}
        silent = {"ok": False, "backend_state": "", "node_id": "", "have_node_key": None}
        self.write("status-by-core.json", {self.old: silent, self.new: lost})
        self.assertEqual(self.shell("ts_lock; ts_core_update", check=False).returncode, 2)
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        self.assertEqual(self.state.read_text(), IDENTITY)
        self.assertIn("未能确认原有设备身份", (self.run / "events.log").read_text())
        # A router that never logged in, or logged out, has nothing to lose.
        for state in ("{}", LOGGED_OUT):
            with self.subTest(state=state):
                self.state.write_text(state)
                self.shell("ts_lock; ts_core_update")
                self.assertEqual(os.readlink(self.data / "current"), self.new)
                (self.data / "current").unlink()
                (self.data / "current").symlink_to(self.old)

    def test_a_login_made_during_a_switch_survives_its_interruption(self):
        # The state held no login before, so there is none to put back.
        for state in ("{}", LOGGED_OUT):
            with self.subTest(state=state):
                self.state.write_text(state)
                cut = "ts_start() { printf %s '" + IDENTITY + "' >\"$STATE\"; kill -9 $$; }; "
                self.assertNotEqual(self.shell(cut + "ts_lock; ts_core_update", check=False).returncode, 0)
                self.assertTrue((self.data / "update.txn").exists())
                self.shell("ts_lock; ts_core_recover")
                self.assertEqual(os.readlink(self.data / "current"), self.old)
                self.assertEqual(self.state.read_text(), IDENTITY)

    def test_a_login_finished_as_the_switch_begins_survives_its_failure(self):
        # The old daemon saves it on its way out, after the first look.
        (self.mock / "fail-start-target").write_text(self.new)
        for state in ("{}", LOGGED_OUT):
            with self.subTest(state=state):
                self.state.write_text(state)
                late = "ts_stop() { [ -e \"$RUN/stopped\" ] || printf %s '" + IDENTITY + "' >\"$STATE\"; touch \"$RUN/stopped\"; }; "
                self.assertEqual(self.shell(late.replace("touch", ": >") + "ts_lock; ts_core_update", check=False).returncode, 2)
                self.assertEqual(self.state.read_text(), IDENTITY)
                (self.run / "stopped").unlink()

    def test_an_identity_that_cannot_be_read_stops_the_switch(self):
        # grep is the reader: 2 is its status for a file it cannot read.
        self.assertNotEqual(self.shell("grep() { return 2; }; ts_lock; ts_core_update", check=False).returncode, 0)
        self.assert_untouched()
        self.assertIn("无法读取连接身份", (self.run / "events.log").read_text())

    def test_control_plane_offline_without_self_keeps_healthy_core_and_node_key(self):
        for state in ("Starting", "Running"):
            with self.subTest(state=state):
                self.write("status-by-core.json", {self.new: {"node_id": "", "backend_state": state,
                    "have_node_key": True, "online": False, "health_codes": ["mapresponse-timeout"]}})
                self.shell("ts_lock; ts_core_update")
                self.assertEqual(os.readlink(self.data / "current"), self.new)
                self.assertEqual(self.state.read_text(), IDENTITY)
                self.assertIn("等待控制面同步设备信息", (self.run / "events.log").read_text())
                (self.data / "current").unlink()
                (self.data / "current").symlink_to(self.old)

    def test_persistently_unavailable_api_rolls_back_with_distinct_reason(self):
        self.write("status-by-core.json", {self.new: {"ok": False}})
        result = self.shell("ts_lock; ts_core_update", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        self.assertIn("本机服务接口持续不可用", (self.run / "events.log").read_text())

    def test_offline_nostate_health_checks_even_without_previous_node_id(self):
        self.make_core(self.newdesc["version"], self.newdesc["build"], self.newdesc["source_commit"])
        (self.data / "current").unlink()
        (self.data / "current").symlink_to(self.new)
        healthy = dict(self.status, backend_state="NoState", node_id="", have_node_key=True,
                       want_running=True, logged_out=False, health_available=True,
                       monitoring_available=False, health_codes=[])
        self.write("status.json", healthy)
        self.shell('CORE_NEW="' + self.new + '"; ts_core_health NoState ""')
        for delta in ({"have_node_key": False}, {"want_running": False}, {"logged_out": True},
                      {"health_available": False}, {"health_available": None},
                      {"health_codes": ["state-store-health"]}):
            with self.subTest(delta=delta):
                self.write("status.json", dict(healthy, **delta))
                result = self.shell('CORE_NEW="' + self.new + '"; ts_core_health NoState ""', check=False)
                self.assertNotEqual(result.returncode, 0)

    def test_control_plane_offline_does_not_roll_back_healthy_local_core(self):
        self.write("status-by-core.json", {self.new: {"online": False, "health_codes": ["mapresponse-timeout"]}})
        self.shell("ts_lock; ts_core_update")
        self.assertEqual(os.readlink(self.data / "current"), self.new)

    def test_core_verification_uses_helper_without_firmware_hash_applet(self):
        self.assertNotEqual(self.shell("which sha256sum", check=False).returncode, 0)
        self.shell('ts_core_valid "$DATA/current"')
        self.assertIn(["sha256", str(self.data / "current/tailscale.combined")], self.calls("tsks-helper"))
        self.write("fault.json", "read-hash")
        self.assertNotEqual(self.shell('ts_core_valid "$DATA/current"', check=False).returncode, 0)
        self.assertIn("无法读取核心文件的校验值", (self.run / "events.log").read_text())
        self.assert_untouched()

    def test_download_signature_and_hash_failures_never_stop_current(self):
        for fault in ("fetch-manifest", "signature", "fetch-archive", "archive-hash", "binary-hash"):
            with self.subTest(fault=fault):
                self.write("fault.json", fault)
                result = self.shell("ts_lock; ts_job_begin 102; ts_core_update", check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assert_untouched()

    def test_mirror_downloads_and_total_failures_are_explained_in_the_log(self):
        events = lambda: (self.run / "events.log").read_text() if (self.run / "events.log").exists() else ""
        self.offer(self.descriptor("1.102.5", "r1", "b" * 40))
        self.stub_lifecycle()
        self.entry("tailscale_core", "101", "check")
        self.assertNotIn("镜像", events())
        # The helper names the mirror on its output when GitHub did not deliver.
        for step, (mirrored, count) in enumerate((("manifest", 1), ("archive", 2), ("both", 4)), 2):
            with self.subTest(mirrored=mirrored):
                self.offer(self.descriptor("1.102.5", "r%d" % step, "b" * 40))
                self.write("mirror.json", mirrored)
                self.entry("tailscale_core", str(100 + step), "update")
                self.assertEqual(json.loads((self.web / f"tailscale3_{100 + step}.json").read_text())["state"], "success")
                self.assertEqual(events().count("已改从镜像下载"), count)
        self.write("mirror.json", "")
        for fault in ("fetch-manifest", "fetch-archive"):
            for output, message in (
                    ("GitHub 连接超时，镜像连接被重置\n", "下载失败：GitHub 连接超时，镜像连接被重置。请检查网络后重试"),
                    ("fatal error: runtime: out of memory\n\ngoroutine 1 [running]:\n", "下载失败：fatal error: runtime: out of memory。请检查网络后重试"),
                    ("", "下载失败。请检查网络后重试")):
                with self.subTest(fault=fault, output=output):
                    self.offer(self.descriptor("1.102.6", "r1", "b" * 40))
                    self.write("fault.json", fault)
                    self.write("fetch-failure.json", output)
                    before = events()
                    self.assertNotEqual(self.shell("ts_lock; ts_job_begin 110; ts_core_update", check=False).returncode, 0)
                    # One line, the last of the log.
                    self.assertEqual([line.split(" ", 1)[1] for line in events()[len(before):].splitlines() if "失败" in line], [message])
                    self.assertNotIn("goroutine", events())

    def test_feed_version_and_build_downgrades_are_rejected(self):
        for version, build in (("1.100.0", "r9"), ("1.102.4", "r1")):
            with self.subTest(version=version, build=build):
                self.offer(self.descriptor(version, build, "b" * 40))
                self.assertNotEqual(self.shell("ts_lock; ts_core_update", check=False).returncode, 0)
                self.assert_untouched()
                # Nothing of the refused offer stays in memory.
                self.assertEqual([path.name for path in self.run.glob("feed-*")], [])

    def test_same_target_requires_matching_metadata_and_binary_hash(self):
        offered = self.descriptor("1.102.4", "r2", "b" * 40)
        self.offer(offered)
        self.assertNotEqual(self.shell("ts_lock; ts_core_update", check=False).returncode, 0)
        self.assert_untouched()
        self.offer(self.descriptor("1.102.4", "r2", "a" * 40))
        (self.data / self.old / "tailscale.combined").write_text("version:1.102.4\ncorrupted")
        self.assertNotEqual(self.shell("ts_lock; ts_core_update", check=False).returncode, 0)
        self.assertEqual(self.lifecycle(), [])

    def test_low_memory_or_storage_rejects_before_daemon_stop(self):
        (self.base / "proc/meminfo").write_text("MemAvailable: 1000 kB\n")
        self.assertNotEqual(self.shell("ts_lock; ts_core_update", check=False).returncode, 0)
        self.assert_untouched()
        (self.base / "proc/meminfo").write_text("MemAvailable: 100000 kB\n")
        self.write("space.json", 8192)
        self.assertNotEqual(self.shell("ts_lock; ts_core_update", check=False).returncode, 0)
        self.assert_untouched()
        oversized = dict(self.newdesc, unpacked_size=12582913)
        self.offer(oversized)
        self.write("space.json", 999999)
        self.assertNotEqual(self.shell("ts_lock; ts_core_update", check=False).returncode, 0)
        self.assert_untouched()

    def test_storage_cleanup_only_removes_previous_never_current(self):
        previous = self.make_core("1.100.0", "r1", "e" * 40)
        (self.data / "previous").symlink_to(previous)
        self.write("space.json", [8000, 100000])
        self.shell("ts_lock; ts_core_update")
        self.assertFalse((self.data / previous).exists())
        self.assertTrue((self.data / self.old / "tailscale.combined").exists())
        self.assertEqual(os.readlink(self.data / "previous"), self.old)

    def cores(self):
        return sorted(path.name for path in (self.data / "cores").iterdir())

    def stub_lifecycle(self):
        """Let the public entry script run a whole transaction without a daemon."""
        with (self.ks / "scripts/tailscale_core_lib.sh").open("a") as script:
            script.write(LIFECYCLE)

    def test_update_keeps_the_replaced_core_by_default_and_drops_unreachable_ones(self):
        orphan = self.make_core("1.98.0", "r1", "f" * 40)
        leftover = self.data / "cores/.candidate-77"
        leftover.mkdir()
        (leftover / "partial").write_text("interrupted earlier copy")
        self.stub_lifecycle()
        self.entry("tailscale_core", "301", "update")
        self.assertEqual(os.readlink(self.data / "current"), self.new)
        self.assertEqual(os.readlink(self.data / "previous"), self.old)
        self.assertEqual(self.cores(), sorted((self.old.split("/")[1], self.new.split("/")[1])))
        self.assertFalse((self.data / orphan).exists())
        self.assertNotIn("tailscale_core_keep_previous", self.read("config.json"))
        self.assertIn("已删除 2 个无法再回退到的旧版核心", (self.run / "events.log").read_text())
        status = json.loads(self.entry("tailscale_fettle").stdout)["core"]
        self.assertEqual((status["can_rollback"], status["can_cleanup"], status["keep_previous"]), (True, True, True))

    def test_update_without_retention_deletes_every_other_core_after_commit(self):
        earlier = self.make_core("1.100.0", "r1", "e" * 40)
        (self.data / "previous").symlink_to(earlier)
        self.stub_lifecycle()
        self.entry("tailscale_core", "302", "update", "0")
        self.assertEqual(self.read("config.json")["tailscale_core_keep_previous"], "0")
        self.assertEqual(os.readlink(self.data / "current"), self.new)
        self.assertFalse(os.path.lexists(self.data / "previous"))
        self.assertEqual(self.cores(), [self.new.split("/")[1]])
        self.assertEqual(self.lifecycle(), [f"stop {self.old}", f"start {self.new}"])
        self.assertEqual(self.state.read_text(), IDENTITY)
        self.assertEqual(json.loads((self.web / "tailscale3_302.json").read_text())["state"], "success")
        status = json.loads(self.entry("tailscale_fettle").stdout)["core"]
        self.assertEqual((status["can_rollback"], status["can_cleanup"], status["keep_previous"]), (False, False, False))
        # The saved choice also applies to a request that carries none.
        (self.data / "current").unlink()
        (self.data / "current").symlink_to(self.make_core("1.102.4", "r2", "a" * 40))
        self.entry("tailscale_core", "303", "update")
        self.assertEqual(self.cores(), [self.new.split("/")[1]])
        # Choosing to keep is saved the same way.
        (self.data / "current").unlink()
        (self.data / "current").symlink_to(self.make_core("1.102.4", "r2", "a" * 40))
        self.entry("tailscale_core", "304", "update", "1")
        self.assertEqual(self.read("config.json")["tailscale_core_keep_previous"], "1")
        self.assertEqual(os.readlink(self.data / "previous"), self.old)

    def test_a_choice_saved_during_an_update_applies_to_the_next_one(self):
        self.stub_lifecycle()
        for request, saved_meanwhile, kept in ((("update", "1"), "0", True), (("update",), "0", True), (("update", "0"), "1", False)):
            with self.subTest(request=request, saved_meanwhile=saved_meanwhile):
                if (self.data / "previous").is_symlink():
                    (self.data / "previous").unlink()
                (self.data / "current").unlink()
                (self.data / "current").symlink_to(self.old)
                self.write("config.json", dict(self.read("config.json"), tailscale_core_keep_previous="1"))
                (self.mock / "save-keep-during-start").write_text(saved_meanwhile)
                self.entry("tailscale_core", "320", *request)
                self.assertEqual(os.readlink(self.data / "current"), self.new)
                self.assertEqual((self.data / self.old / "tailscale.combined").exists(), kept)
                self.assertEqual(self.read("config.json")["tailscale_core_keep_previous"], saved_meanwhile)

    def test_an_update_without_a_choice_takes_the_one_saved_when_it_was_accepted(self):
        # Recovering an earlier switch comes first and takes a while.
        self.journal("switched")
        (self.mock / "save-keep-during-start").write_text("0")
        self.stub_lifecycle()
        self.entry("tailscale_core", "313", "update")
        self.assertEqual(os.readlink(self.data / "current"), self.new)
        self.assertTrue((self.data / self.old / "tailscale.combined").exists())
        self.assertEqual(self.read("config.json")["tailscale_core_keep_previous"], "0")

    def test_a_choice_saved_while_the_acceptance_is_sent_is_for_the_next_update(self):
        self.stub_lifecycle()
        (self.mock / "save-keep-during-reply").write_text("0")
        self.entry("tailscale_core", "314", "update")
        self.assertEqual(self.read("config.json")["tailscale_core_keep_previous"], "0")
        self.assertTrue((self.data / self.old / "tailscale.combined").exists())

    def test_a_choice_saved_while_an_update_recovers_stays_the_newer_one(self):
        # Page A's update carries "do not keep". It first recovers an
        # interrupted update, and meanwhile page B saves "keep".
        self.stub_lifecycle()
        self.journal("switched")
        (self.mock / "save-keep-during-start").write_text("1")
        self.entry("tailscale_core", "322", "update", "0")
        self.assertEqual(os.readlink(self.data / "current"), self.new)
        # A's update applies A's choice; B's later save stays saved.
        self.assertFalse((self.data / self.old / "tailscale.combined").exists())
        self.assertEqual(self.read("config.json")["tailscale_core_keep_previous"], "1")

    def test_failed_update_without_retention_keeps_the_working_core(self):
        (self.mock / "fail-start-target").write_text(self.new)
        self.stub_lifecycle()
        result = self.entry("tailscale_core", "305", "update", "0", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        self.assertTrue((self.data / self.old / "tailscale.combined").exists())
        self.assertEqual(json.loads((self.web / "tailscale3_305.json").read_text())["state"], "rolled_back")

    def test_unsaved_retention_choice_stops_the_update(self):
        env = dict(self.env, DBUS_FAIL_ONCE_KEY="tailscale_core_keep_previous")
        result = subprocess.run([backend.SHELL, str(self.ks / "scripts/tailscale_core"), "306", "update", "0"],
                                env=env, text=True, capture_output=True, timeout=40)
        self.assertNotEqual(result.returncode, 0)
        job = json.loads((self.web / "tailscale3_306.json").read_text())
        self.assertEqual((job["state"], job["phase"]), ("failed", "configuration"))
        self.assert_untouched()

    def test_retention_argument_is_validated_before_any_task_or_write(self):
        for args in (("update", "2"), ("update", ""), ("update", "1", "1"), ("update", "yes"), ("purge",)):
            with self.subTest(args=args):
                result = self.entry("tailscale_core", "307", *args, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "invalid_action"})
                self.assertFalse((self.web / "tailscale3_307.json").exists())
                self.assertNotIn("tailscale_core_keep_previous", self.read("config.json"))
        self.assert_untouched()

    def test_retention_choice_is_saved_at_once_without_a_task(self):
        # An unfinished transaction is left for the next core operation to recover.
        self.journal("switching")
        for value, expected in (("0", False), ("1", True)):
            with self.subTest(value=value):
                self.entry("tailscale_core", "309", "keep", value)
                self.assertEqual(self.read("reply.json"), {"accepted": True, "keep_previous": expected})
                self.assertEqual(self.read("config.json")["tailscale_core_keep_previous"], value)
                self.assertFalse((self.web / "tailscale3_309.json").exists())
        self.assertTrue((self.data / "update.txn").exists())
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        self.assertEqual(self.lifecycle(), [])

    def test_retention_choice_is_saved_while_another_operation_runs(self):
        # One dbus write needs no operation lock: a running update keeps the
        # choice it started with, and this one applies to the next update.
        source = '. "$TSKS_ROOT/scripts/tailscale_lib.sh"; ts_init; ts_lock; echo locked; read done'
        proc = subprocess.Popen([backend.SHELL, "-c", source], env=self.env, text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertEqual(proc.stdout.readline().strip(), "locked")
            self.entry("tailscale_core", "310", "keep", "0")
            self.assertEqual(self.read("reply.json"), {"accepted": True, "keep_previous": False})
            self.assertEqual(self.read("config.json")["tailscale_core_keep_previous"], "0")
        finally:
            proc.communicate("done\n", timeout=5)

    def test_unsaved_or_invalid_retention_choice_is_reported(self):
        env = dict(self.env, DBUS_FAIL_ONCE_KEY="tailscale_core_keep_previous")
        result = subprocess.run([backend.SHELL, str(self.ks / "scripts/tailscale_core"), "311", "keep", "0"],
                                env=env, text=True, capture_output=True, timeout=40)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "save_failed"})
        self.assertNotIn("tailscale_core_keep_previous", self.read("config.json"))
        for args in (("keep",), ("keep", "2"), ("keep", ""), ("keep", "yes"), ("keep", "1", "1")):
            with self.subTest(args=args):
                result = self.entry("tailscale_core", "312", *args, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "invalid_action"})
                self.assertNotIn("tailscale_core_keep_previous", self.read("config.json"))
        self.assertFalse((self.web / "tailscale3_311.json").exists())
        self.assert_untouched()

    def test_manual_cleanup_keeps_only_the_active_core(self):
        earlier = self.make_core("1.100.0", "r1", "e" * 40)
        orphan = self.make_core("1.98.0", "r1", "f" * 40)
        (self.data / "previous").symlink_to(earlier)
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "keep").write_text("not part of the core store")
        (self.data / "cores/foreign-link").symlink_to(outside)
        self.entry("tailscale_core", "308", "cleanup")
        self.assertEqual(self.read("reply.json"), {"accepted": True, "job_id": "308"})
        self.assertEqual(self.cores(), [self.old.split("/")[1]])
        self.assertFalse(os.path.lexists(self.data / "previous"))
        self.assertFalse((self.data / orphan).exists())
        # A link is removed, never followed.
        self.assertEqual((outside / "keep").read_text(), "not part of the core store")
        self.assertEqual(json.loads((self.web / "tailscale3_308.json").read_text())["state"], "success")
        self.assertIn("已删除 3 个旧版核心", (self.web / "tailscale3_308.log").read_text())
        self.assert_untouched()
        self.entry("tailscale_core", "309", "cleanup")
        self.assertEqual(json.loads((self.web / "tailscale3_309.json").read_text())["state"], "success")
        self.assertIn("没有可清理的旧版核心", (self.web / "tailscale3_309.log").read_text())

    def test_cleanup_refuses_to_leave_only_a_damaged_core(self):
        earlier = self.make_core("1.100.0", "r1", "e" * 40)
        (self.data / "previous").symlink_to(earlier)
        (self.data / self.old / "tailscale.combined").write_text("version:1.102.4\ncorrupted\n")
        result = self.entry("tailscale_core", "310", "cleanup", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(os.readlink(self.data / "previous"), earlier)
        self.assertTrue((self.data / earlier / "tailscale.combined").exists())
        self.assertEqual(json.loads((self.web / "tailscale3_310.json").read_text())["state"], "failed")
        self.assertIn("已保留旧核心", (self.web / "tailscale3_310.log").read_text())

    def test_pruning_never_runs_inside_a_pending_transaction_or_without_the_lock(self):
        earlier = self.make_core("1.100.0", "r1", "e" * 40)
        self.assertNotEqual(self.shell("ts_core_prune all", check=False).returncode, 0)
        (self.data / "update.txn").write_text("{}")
        for mode in ("unreachable", "all"):
            self.assertNotEqual(self.shell("ts_lock; ts_core_prune " + mode, check=False).returncode, 0)
        (self.data / "update.txn").unlink()
        self.assertNotEqual(self.shell("ts_lock; ts_core_prune everything", check=False).returncode, 0)
        self.assertTrue((self.data / earlier).exists())
        self.shell('ts_lock; ts_core_prune unreachable; [ "$CORE_PRUNED" = 1 ]')
        self.assertFalse((self.data / earlier).exists())

    def test_storage_cleanup_reclaims_unreachable_cores_before_the_rollback_target(self):
        previous = self.make_core("1.100.0", "r1", "e" * 40)
        (self.data / "previous").symlink_to(previous)
        orphan = self.make_core("1.98.0", "r1", "f" * 40)
        self.write("space.json", [8000, 100000])
        self.shell("ts_lock; ts_core_space 4096")
        self.assertFalse((self.data / orphan).exists())
        self.assertEqual(os.readlink(self.data / "previous"), previous)
        self.assertTrue((self.data / previous / "tailscale.combined").exists())
        self.assertNotIn("已删除上一核心", (self.run / "events.log").read_text() if (self.run / "events.log").exists() else "")
        # Without anything unreachable left, the rollback target is given up and reported.
        self.write("space.json", [8000, 100000])
        self.shell("ts_lock; ts_core_space 4096")
        self.assertFalse((self.data / previous).exists())
        self.assertFalse(os.path.lexists(self.data / "previous"))
        self.assertIn("已删除上一核心以腾出空间", (self.run / "events.log").read_text())
        self.assert_untouched()

    def test_stale_candidate_and_copy_failure_are_cleaned(self):
        candidate = self.data / "cores/.candidate-103"
        candidate.mkdir()
        (candidate / "stale-file").write_text("partial earlier update")
        self.write("fault.json", "persistent-copy")
        self.assertNotEqual(self.shell("ts_lock; ts_job_begin 103; ts_core_update", check=False).returncode, 0)
        self.assertFalse(candidate.exists())
        self.assert_untouched()
        self.write("fault.json", "")
        candidate.mkdir()
        (candidate / "stale-file").write_text("partial earlier update")
        self.shell("ts_lock; ts_job_begin 103; ts_core_update")
        self.assertFalse(candidate.exists())
        self.assertFalse((self.data / self.new / "stale-file").exists())
        self.assertFalse((self.data / self.new / "core").exists())

    def test_an_update_clears_what_an_interrupted_one_left_in_memory(self):
        (self.run / "core-555/core").mkdir(parents=True)
        # The helper downloads to a name of its own and renames the file last.
        for name in ("core-555/core.tar.gz", "core-555/core/tailscale.combined", "feed-555.json", "feed-555.descriptor", ".download-123", "core-health.json"):
            (self.run / name).write_text("{}")
        self.shell("ts_lock; ts_job_begin 557; ts_core_update")
        self.assertEqual(sorted(path.name for path in self.run.iterdir() if path.name.startswith(("core-", "feed-", ".download-"))), ["core-health.json"])

    def test_a_failed_core_task_shows_its_reason(self):
        for number, (fault, action, reason) in enumerate((
                ("fetch-manifest", "check", "下载失败：GitHub 连接超时，镜像连接被重置。请检查网络后重试"),
                ("signature", "check", "核心的发布信息没有通过签名校验，已停止"),
                ("archive-hash", "update", "下载的核心没有通过校验或无法解包，已停止更新；请稍后重试"),
                ("persistent-copy", "update", "无法保存新核心，请检查存储空间后重试")), 558):
            with self.subTest(fault=fault):
                self.write("fault.json", fault)
                self.assertNotEqual(self.entry("tailscale_core", str(number), action, check=False).returncode, 0)
                self.assertEqual(json.loads((self.web / f"tailscale3_{number}.json").read_text())["message"], reason)
                self.assertIn(reason, (self.web / f"tailscale3_{number}.log").read_text())
        # So is what is wrong with this router: its settings, or its core.
        self.write("fault.json", "")
        self.write("config.json", dict(self.read("config.json"), tailscale_port="80"))
        self.assertNotEqual(self.entry("tailscale_core", "565", "update", check=False).returncode, 0)
        self.assertEqual(json.loads((self.web / "tailscale3_565.json").read_text())["message"], "已保存的设置无效，未切换核心；请在插件页面重新应用设置后再试")
        self.write("config.json", dict(self.read("config.json"), tailscale_port="22893"))
        core = self.data / self.old / "tailscale.combined"
        intact = core.read_text()
        core.write_text("")
        self.assertNotEqual(self.entry("tailscale_core", "566", "check", check=False).returncode, 0)
        self.assertEqual(json.loads((self.web / "tailscale3_566.json").read_text())["message"], "当前核心无法运行，请先卸载再重新安装插件；设备身份和设置都会保留")
        core.write_text(intact)
        # The reason for a recovery that fails is shown as well.
        (self.data / "update.txn").write_text("invalid JSON")
        for number, script, action in ((570, "tailscale_core", "check"), (571, "tailscale_config", "stop")):
            self.entry(script, str(number), action, check=False)
            self.assertEqual(json.loads((self.web / f"tailscale3_{number}.json").read_text())["message"], "核心恢复记录无效，请保留记录并检查诊断摘要")

    def test_unknown_free_space_deletes_no_core(self):
        self.shell("ts_lock; ts_core_update")
        self.offer(self.descriptor("1.104.2", "r1", "b" * 40))
        self.assertNotEqual(self.shell("df() { return 1; }; ts_lock; ts_core_update", check=False).returncode, 0)
        self.assertTrue((self.data / self.old / "tailscale.combined").exists())
        self.assertEqual(os.readlink(self.data / "previous"), self.old)
        self.assertIn("无法读取可用存储空间", (self.run / "events.log").read_text())

    def test_the_names_a_core_is_started_by_are_put_back(self):
        # They are links to its one program. The other core's program, or
        # nothing, would leave a core that passes and does not start.
        self.make_core(self.newdesc["version"], self.newdesc["build"], self.newdesc["source_commit"])
        for name in ("tailscale", "tailscaled"):
            path = self.data / self.old / name
            for target in (None, "elsewhere", f"../{self.new.split('/')[1]}/tailscale.combined"):
                path.unlink()
                if target:
                    path.symlink_to(target)
                self.shell('ts_core_valid "$DATA/current"')
                self.assertEqual(os.readlink(path), "tailscale.combined")
            # What starts it need not be the link the updater makes, but it is a program.
            path.unlink()
            path.mkdir()
            self.assertNotEqual(self.shell('ts_core_valid "$DATA/current"', check=False).returncode, 0)
            path.rmdir()
            path.write_text("#!/bin/sh\n")
            self.assertNotEqual(self.shell('ts_core_valid "$DATA/current"', check=False).returncode, 0)
            path.chmod(0o755)
            self.shell('ts_core_valid "$DATA/current"')
            path.unlink()

    def test_an_update_replaces_a_core_that_lost_its_names(self):
        for name in ("tailscale", "tailscaled"):
            (self.data / self.old / name).unlink()
        self.shell("ts_lock; ts_core_update")
        self.assertEqual((os.readlink(self.data / "current"), os.readlink(self.data / "previous")), (self.new, self.old))

    def test_every_core_that_is_refused_says_why(self):
        self.make_core(self.newdesc["version"], self.newdesc["build"], self.newdesc["source_commit"])
        folder = self.data / self.new
        descriptor = (folder / "descriptor.json").read_text()
        for number, (damage, reason) in enumerate((
                (lambda: (folder / "tailscale.combined").chmod(0o644), "核心文件不完整，请重新下载核心后重试"),
                (lambda: (folder / "descriptor.json").write_text("{}"), "核心文件不完整，请重新下载核心后重试"),
                (lambda: (folder / "descriptor.json").write_text(descriptor.replace('"1.104.1"', '"1.104.2"')), "核心无法运行，或版本与发布信息不符"),
                (lambda: (folder / "descriptor.json").write_text(descriptor.replace(self.newdesc["binary_sha256"], "e" * 64)), "核心文件校验失败，已停止切换；请重新下载核心后重试")), 580):
            with self.subTest(reason=reason):
                damage()
                (self.run / "events.log").unlink(missing_ok=True)
                self.assertNotEqual(self.shell(f"ts_lock; ts_core_switch {self.new}", check=False).returncode, 0)
                self.assertIn(reason, (self.run / "events.log").read_text())
                (folder / "descriptor.json").write_text(descriptor)
                (folder / "tailscale.combined").chmod(0o755)
        # Downloading again repairs the new core, never the one in use.
        way_out = "请先卸载再重新安装插件；设备身份和设置都会保留"
        current = self.data / self.old / "tailscale.combined"
        intact = current.read_text()
        for number, (damage, reason) in enumerate(((lambda: current.write_text(intact + "bit rot"), "当前核心文件校验失败，已停止切换；" + way_out),
                                                   (lambda: current.chmod(0o644), "当前核心文件不完整，" + way_out)), 591):
            damage()
            self.shell('ts_core_valid "$DATA/current" current', check=False)
            self.assertNotEqual(self.shell(f"ts_lock; ts_job_begin {number}; ts_core_switch {self.new}", check=False).returncode, 0)
            self.assertIn(reason, (self.web / f"tailscale3_{number}.log").read_text())
            current.write_text(intact)
            current.chmod(0o755)
        # The same version installed from other bytes than the feed offers.
        (self.data / "current").unlink()
        (self.data / "current").symlink_to(self.new)
        self.offer(dict(self.newdesc, binary_sha256="f" * 64))
        self.assertNotEqual(self.entry("tailscale_core", "590", "update", check=False).returncode, 0)
        self.assertEqual(json.loads((self.web / "tailscale3_590.json").read_text())["message"], "已安装的同版本核心与发布信息不一致，请先卸载再重新安装插件；设备身份和设置都会保留")

    def test_startup_failure_rolls_back_core_and_state(self):
        (self.mock / "fail-start-target").write_text(self.new)
        result = self.shell("ts_lock; ts_job_begin 104; ts_core_update", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        self.assertEqual(self.state.read_text(), IDENTITY)
        self.assertEqual(self.lifecycle(), [f"stop {self.old}", f"start {self.new}", f"stop {self.new}", f"start {self.old}"])
        job = json.loads((self.web / "tailscale3_104.json").read_text())
        self.assertEqual(job["state"], "rolled_back")
        self.assertIn("新核心启动未完成", (self.run / "events.log").read_text())
        self.assertFalse((self.data / "update.txn").exists())

    def test_changed_node_identity_rolls_back_before_commit(self):
        self.write("status-by-core.json", {self.new: {"node_id": "different-node"}})
        result = self.shell("ts_lock; ts_job_begin 114; ts_core_update", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        self.assertEqual(self.state.read_text(), IDENTITY)
        self.assertEqual(json.loads((self.web / "tailscale3_114.json").read_text())["state"], "rolled_back")
        self.assertIn("设备身份发生变化", (self.run / "events.log").read_text())

    def test_unexpected_reauthentication_rolls_back_before_commit(self):
        for state in ("NeedsLogin", "NeedsMachineAuth"):
            with self.subTest(state=state):
                self.write("status-by-core.json", {self.new: {"backend_state": state, "have_node_key": False}})
                result = self.shell("ts_lock; ts_job_begin 115; ts_core_update", check=False)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(os.readlink(self.data / "current"), self.old)
                self.assertEqual(self.state.read_text(), IDENTITY)
                self.assertEqual(json.loads((self.web / "tailscale3_115.json").read_text())["state"], "rolled_back")
                self.assertIn("已授权设备需要重新登录或批准", (self.run / "events.log").read_text())

    def test_atomic_pointer_failure_recovers_without_state_loss(self):
        self.write("fault.json", "switch-link")
        self.assertNotEqual(self.shell("ts_lock; ts_core_update", check=False).returncode, 0)
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        self.assertEqual(self.state.read_text(), IDENTITY)
        self.assertFalse((self.data / "update.txn").exists())

    def test_disabled_plugin_update_does_not_start_daemon(self):
        self.write("config.json", {"tailscale_enable": "0"})
        self.shell("ts_lock; ts_core_update")
        self.assertEqual(os.readlink(self.data / "current"), self.new)
        self.assertEqual(self.lifecycle(), [f"stop {self.old}"])
        self.assertEqual(self.state.read_text(), IDENTITY)

    def test_manual_rollback_uses_current_state_not_an_old_snapshot(self):
        self.shell("ts_lock; ts_core_update")
        self.state.write_text(IDENTITY.replace("original", "recent"))
        (self.data / "update.state").write_text("unrelated-old-backup")
        self.shell("ts_lock; ts_core_rollback")
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        self.assertEqual(self.state.read_text(), IDENTITY.replace("original", "recent"))
        self.assertFalse((self.data / "update.state").exists())

    def test_a_rollback_undoes_the_update_and_deletes_the_newer_core(self):
        self.stub_lifecycle()
        self.entry("tailscale_core", "330", "update")
        self.entry("tailscale_core", "331", "rollback")
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        self.assertFalse(os.path.lexists(self.data / "previous"))
        self.assertEqual(self.cores(), [self.old.split("/")[1]])
        self.assertEqual(self.lifecycle()[-2:], [f"stop {self.new}", f"start {self.old}"])
        self.assertEqual(self.state.read_text(), IDENTITY)
        self.assertEqual(json.loads((self.web / "tailscale3_331.json").read_text())["state"], "success")
        self.assertIn("已删除回退前的核心", (self.web / "tailscale3_331.log").read_text())
        status = json.loads(self.entry("tailscale_fettle").stdout)["core"]
        self.assertEqual((status["can_rollback"], status["can_cleanup"], status["update_available"]), (False, False, True))
        # Updating brings the newer core back, and with it the way back.
        self.entry("tailscale_core", "332", "update")
        self.assertEqual((os.readlink(self.data / "current"), os.readlink(self.data / "previous")), (self.new, self.old))

    def test_a_rollback_that_fails_deletes_nothing(self):
        self.stub_lifecycle()
        self.entry("tailscale_core", "333", "update")
        (self.mock / "fail-start-target").write_text(self.old)
        self.assertEqual(self.entry("tailscale_core", "334", "rollback", check=False).returncode, 2)
        self.assertEqual((os.readlink(self.data / "current"), os.readlink(self.data / "previous")), (self.new, self.old))
        self.assertEqual(self.cores(), sorted((self.old.split("/")[1], self.new.split("/")[1])))
        self.assertEqual(json.loads((self.web / "tailscale3_334.json").read_text())["state"], "rolled_back")

    def test_a_newer_core_that_cannot_be_deleted_does_not_fail_the_rollback(self):
        self.shell("ts_lock; ts_core_update")
        self.shell('rm() { case "$*" in *cores/*) return 1;; esac; /bin/rm "$@"; }; ts_lock; ts_core_rollback')
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        self.assertIn("回退前的核心未能全部删除，可稍后使用「清理旧版核心」重试", (self.run / "events.log").read_text())
        status = json.loads(self.entry("tailscale_fettle").stdout)["core"]
        self.assertEqual((status["can_rollback"], status["can_cleanup"]), (False, True))

    def test_only_an_older_core_is_one_to_go_back_to(self):
        cases = (("1.104.1 r1", "1.104.1 r2", True), ("1.104.1 r2", "1.104.1 r1", False), ("1.104.1 r2", "1.104.1 r2", False),
                 ("1.104.1 r2", "1.104.1 r10", True), ("1.104.1 r10", "1.104.1 r2", False),
                 ("1.104.9 r3", "1.104.10 r1", True), ("1.104.10 r1", "1.104.9 r3", False),
                 ("1.98.4 r9", "1.102.4 r1", True), ("1.102.4 r1", "1.98.4 r9", False),
                 ("1.102.4 r1", "2.0.0 r1", True), ("2.0.0 r1", "1.102.4 r1", False),
                 ("1.104.1 legacy", "1.104.1 r1", True), ("1.104.1 r1", "1.104.1 legacy", False), ("1.104.1 ''", "1.104.1 r1", True),
                 # Without both versions there is no telling.
                 ("'' ''", "1.104.1 r1", False), ("1.104.1 r1", "'' ''", False), ("'1.*' r1", "1.104.1 r1", False))
        script = "; ".join(f"ts_core_older {core} {than} && echo yes || echo no" for core, than, _ in cases)
        answers = self.shell(script).stdout.split()
        self.assertEqual([(core, than, answer == "yes") for (core, than, _), answer in zip(cases, answers, strict=True)], list(cases))
        # Until 3.7.0 a rollback left the newer core as the previous one.
        newer = self.make_core("1.104.1", "r1", "9" * 40)
        (self.data / "previous").symlink_to(newer)
        status = json.loads(self.entry("tailscale_fettle").stdout)["core"]
        self.assertEqual((status["previous"], status["can_rollback"], status["can_cleanup"]), ("1.104.1", False, True))
        self.assertNotEqual(self.entry("tailscale_core", "340", "rollback", check=False).returncode, 0)
        self.assertEqual(json.loads((self.web / "tailscale3_340.json").read_text())["message"], "没有可回退的上一核心")
        self.assertEqual((os.readlink(self.data / "current"), os.readlink(self.data / "previous")), (self.old, newer))

    def test_interrupted_prepared_phase_does_not_restore_uncommitted_backup(self):
        self.journal("prepared")
        (self.data / "update.state").write_text("stale-backup-must-not-be-used")
        self.shell("ts_lock; ts_core_recover")
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        self.assertEqual(self.state.read_text(), "identity-at-interruption")
        self.assertFalse((self.data / "update.txn").exists())

    def test_interrupted_backed_up_and_switched_restore_snapshot(self):
        for phase in ("backed_up", "switched"):
            with self.subTest(phase=phase):
                self.journal(phase)
                self.shell("ts_lock; ts_core_recover")
                self.assertEqual(os.readlink(self.data / "current"), self.old)
                self.assertEqual(self.state.read_text(), SNAPSHOT)
                self.assertFalse((self.data / "update.txn").exists())

    def test_copies_of_the_identity_are_not_written_through_what_was_left_there(self):
        other = self.base / "another-file"
        for path in (self.data / "update.state", self.state.with_name("tailscaled.state.recovery")):
            path.unlink(missing_ok=True)
            path.symlink_to(other)
        other.write_text("another program's")
        (self.mock / "fail-start-target").write_text(self.new)
        self.assertEqual(self.shell("ts_lock; ts_core_update", check=False).returncode, 2)
        self.assertEqual((self.state.read_text(), self.state.is_symlink(), other.read_text()), (IDENTITY, False, "another program's"))

    def test_interrupted_committed_finishes_without_undoing_new_identity(self):
        self.journal("committed")
        self.shell("ts_lock; ts_core_recover")
        self.assertEqual(os.readlink(self.data / "current"), self.new)
        self.assertEqual(os.readlink(self.data / "previous"), self.old)
        self.assertEqual(self.state.read_text(), "identity-at-interruption")
        self.assertEqual(self.lifecycle(), [])
        self.assertFalse((self.data / "update.txn").exists())

    def test_an_interruption_after_the_commit_still_deletes_what_the_operation_would_have(self):
        for back, keep, cores, previous in ((True, "1", [self.old], None), (False, "0", [self.new], None), (False, "1", [self.old, self.new], self.old)):
            with self.subTest(back=back, keep=keep):
                self.write("config.json", dict(self.read("config.json"), tailscale_core_keep_previous=keep))
                self.make_core("1.102.4", "r2", "a" * 40)
                self.journal("committed", back=back)
                self.shell("ts_lock; ts_core_recover")
                self.assertEqual(self.cores(), sorted(core.split("/")[1] for core in cores))
                self.assertEqual(os.readlink(self.data / "previous") if os.path.lexists(self.data / "previous") else None, previous)
                self.assertEqual(self.state.read_text(), "identity-at-interruption")
                self.assertEqual(self.lifecycle(), [])
                self.assertFalse((self.data / "update.txn").exists())

    def test_a_core_whose_version_is_unknown_is_not_deleted_as_the_newer_one(self):
        self.journal("committed")
        (self.data / self.old / "descriptor.json").unlink()
        self.shell("ts_lock; ts_core_recover")
        self.assertTrue((self.data / self.old / "tailscale.combined").exists())
        self.assertEqual(os.readlink(self.data / "previous"), self.old)
        # Nor is it one to go back to.
        self.assertNotEqual(self.shell("ts_lock; ts_core_rollback", check=False).returncode, 0)
        self.assertEqual(os.readlink(self.data / "current"), self.new)

    def test_rollback_preserves_identity_created_when_no_original_state_existed(self):
        self.journal("switched", had_state="0")
        self.shell("ts_lock; ts_core_recover")
        self.assertEqual(self.state.read_text(), "identity-at-interruption")
        self.assertEqual(os.readlink(self.data / "current"), self.old)

    def test_invalid_journal_and_missing_backup_fail_closed(self):
        self.journal("switched")
        (self.data / "update.state").unlink()
        self.assertNotEqual(self.shell("ts_lock; ts_core_recover", check=False).returncode, 0)
        self.assertTrue((self.data / "update.txn").exists())
        self.assertEqual(self.state.read_text(), "identity-at-interruption")
        (self.data / "update.txn").write_text('{"old":"../../outside","new":"cores/test"}')
        self.assertNotEqual(self.shell("ts_lock; ts_core_recover", check=False).returncode, 0)

    def test_the_identity_backup_outlives_the_record_that_needs_it(self):
        self.journal("switched")
        stuck = 'rm() { case "$*" in *update.txn*) return 1;; esac; /bin/rm "$@"; }; '
        self.assertNotEqual(self.shell(stuck + "ts_lock; ts_core_recover", check=False).returncode, 0)
        self.assertTrue((self.data / "update.state").exists())
        self.shell("ts_lock; ts_core_recover")
        self.assertEqual(self.state.read_text(), SNAPSHOT)
        self.assertFalse((self.data / "update.txn").exists() or (self.data / "update.state").exists())

    def test_a_damaged_backup_never_replaces_the_identity(self):
        for damaged in (SNAPSHOT[:60], SNAPSHOT[:60] + "\0" * 20, ""):
            with self.subTest(damaged=damaged):
                self.journal("backed_up")
                self.state.write_text(IDENTITY)
                (self.data / "update.state").write_text(damaged)
                self.assertNotEqual(self.shell("ts_lock; ts_core_recover", check=False).returncode, 0)
                self.assertEqual(self.state.read_text(), IDENTITY)
                self.assertTrue((self.data / "update.txn").exists())
                self.assertIn("找不到切换核心前保存的连接身份", (self.run / "events.log").read_text())

    def test_a_record_reaches_the_disk_before_its_name_does(self):
        # And with it the backup it speaks of: after a power loss a record
        # must neither be empty nor point at half an identity.
        order = ('sync() { echo sync >>"$RUN/order"; }; cp() { case "$*" in *update.state*) echo backup >>"$RUN/order";; esac; /bin/cp "$@"; }; '
                 'mv() { case "$*" in *.update.txn.*) echo "record $(sed "s/.*phase\\":\\"//; s/\\".*//" "$2")" >>"$RUN/order";; esac; /bin/mv "$@"; }; ')
        self.shell(order + "ts_lock; ts_core_update")
        steps = (self.run / "order").read_text().splitlines()
        for phase in ("prepared", "backed_up", "switched", "committed"):
            at = steps.index("record " + phase)
            self.assertEqual((steps[at - 1], steps[at + 1]), ("sync", "sync"), phase)
        self.assertLess(steps.index("backup"), steps.index("record backed_up") - 1)

    def test_a_backup_that_cannot_be_deleted_keeps_nothing_down(self):
        self.journal("switched")
        stuck = 'rm() { case "$*" in *update.state*) return 1;; esac; /bin/rm "$@"; }; '
        self.shell(stuck + "ts_lock; ts_core_recover")
        self.assertEqual(self.lifecycle(), [f"stop {self.new}", f"start {self.old}"])
        self.assertFalse((self.data / "update.txn").exists())

    def test_a_record_that_was_renamed_counts_whatever_a_flush_reports(self):
        self.shell("sync() { return 1; }; ts_lock; ts_job_begin 125; ts_core_update")
        self.assertEqual(os.readlink(self.data / "current"), self.new)
        self.assertFalse((self.data / "update.txn").exists())

    def test_a_switch_that_cannot_be_committed_is_undone_at_once(self):
        # Left alone, the next recovery would put the old identity over
        # whatever the new core did until then.
        full = 'mv() { case "$*" in *.update.txn.*) ! grep -q committed "$2" || return 1;; esac; /bin/mv "$@"; }; '
        result = self.shell(full + "ts_lock; ts_job_begin 121; ts_core_update", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        self.assertEqual(self.state.read_text(), IDENTITY)
        self.assertEqual(self.lifecycle()[-1], f"start {self.old}")
        self.assertFalse((self.data / "update.txn").exists())
        job = json.loads((self.web / "tailscale3_121.json").read_text())
        self.assertEqual((job["state"], job["message"]), ("rolled_back", "无法写入核心切换记录，请检查存储空间"))

    def test_a_recovered_core_that_does_not_start_blocks_nothing(self):
        # Its settings may be what keeps it from starting: a submission has to
        # get through, and automatic recovery waits while a record exists.
        self.journal("switched")
        (self.mock / "fail-start-target").write_text(self.old)
        self.shell('ID=122; ts_mutation stop')
        self.assertEqual(self.lifecycle(), [f"stop {self.new}", f"start {self.old}", f"stop {self.old}"])
        self.assertEqual(json.loads((self.web / "tailscale3_122.json").read_text())["state"], "success")
        self.assertFalse((self.data / "update.txn").exists() or (self.data / "update.state").exists())

    def test_a_core_operation_goes_no_further_when_the_recovered_service_does_not_start(self):
        # Deleting the other core then would take the last one that worked.
        self.stub_lifecycle()
        for number, action in ((126, "cleanup"), (127, "check"), (128, "update")):
            with self.subTest(action=action):
                self.journal("switched")
                (self.mock / "fail-start-target").write_text(self.old)
                self.assertNotEqual(self.entry("tailscale_core", str(number), action, check=False).returncode, 0)
                job = json.loads((self.web / f"tailscale3_{number}.json").read_text())
                self.assertEqual((job["state"], job["phase"], job["message"]),
                                 ("failed", "recovery", "上次核心操作被中断，已恢复原来的核心，但服务没有启动成功：请查看诊断摘要"))
                self.assertEqual(self.cores(), sorted((self.old.split("/")[1], self.new.split("/")[1])))
                self.assertFalse((self.data / "update.txn").exists())
        # It is said once: the next operation runs.
        (self.mock / "fail-start-target").unlink()
        self.entry("tailscale_core", "129", "cleanup")
        self.assertEqual(self.cores(), [self.old.split("/")[1]])
        # The start's own reason is the one shown.
        self.journal("switched")
        lib = self.ks / "scripts/tailscale_core_lib.sh"
        lib.write_text(lib.read_text() + "\nts_start() { ts_fail 启动失败的原因; return 1; }\n")
        self.assertNotEqual(self.entry("tailscale_core", "130", "cleanup", check=False).returncode, 0)
        self.assertEqual(json.loads((self.web / "tailscale3_130.json").read_text())["message"],
                         "上次核心操作被中断，已恢复原来的核心，但服务没有启动成功：启动失败的原因")

    def test_a_core_switch_keeps_the_minute_task(self):
        # It is what starts the service again when the old core does not.
        real = '. "$TSKS_ROOT/scripts/tailscale_core_lib.sh"; ts_start() { return 1; }; ts_lock; '
        self.assertEqual(backend.BackendTests.shell(self, real + "ts_core_update", check=False).returncode, 2)
        self.assertEqual(self.calls("cru"), [])
        self.journal("switched")
        backend.BackendTests.shell(self, real + "ts_core_recover")
        self.assertEqual(self.calls("cru"), [])
        # A service that is off has none to keep.
        self.write("config.json", dict(self.read("config.json"), tailscale_enable="0"))
        backend.BackendTests.shell(self, real + "ts_core_update")
        self.assertEqual(self.calls("cru"), [["d", "tailscale_watchdog"]])

    def test_a_failed_switch_says_when_the_old_core_does_not_start_either(self):
        both = "ts_start() { ts_fail 启动失败的原因; return 1; }; "
        self.assertEqual(self.shell(both + "ts_lock; ts_job_begin 123; ts_core_update", check=False).returncode, 2)
        self.assertEqual(os.readlink(self.data / "current"), self.old)
        job = json.loads((self.web / "tailscale3_123.json").read_text())
        self.assertEqual((job["state"], job["message"]),
                         ("rolled_back", "启动失败的原因；恢复后服务也没有启动成功，请查看诊断摘要"))

    def test_a_record_of_another_kind_is_never_taken_for_none(self):
        for make in ((self.data / "update.txn").mkdir, lambda: (self.data / "update.txn").symlink_to("nowhere")):
            make()
            self.assertNotEqual(self.shell("ts_lock; ts_core_recover", check=False).returncode, 0)
            self.assertIn("核心恢复记录无效", (self.run / "events.log").read_text())
            path = self.data / "update.txn"
            path.unlink() if path.is_symlink() else path.rmdir()

    def test_config_recovers_before_action_and_watchdog_skips_pending_transaction(self):
        self.journal("switched")
        self.shell('ID=105; ts_mutation stop')
        self.assertEqual(self.lifecycle(), [f"stop {self.new}", f"start {self.old}", f"stop {self.old}"])
        self.assertEqual(self.state.read_text(), SNAPSHOT)
        self.assertEqual(self.read("reply.json"), {"accepted": True, "job_id": "105"})
        self.journal("switched")
        self.shell('ts_lock; ts_watchdog_run')
        self.assertTrue((self.data / "update.txn").exists())
        self.assertFalse((self.run / "watchdog-state").exists())

    def test_a_firewall_event_leaves_an_interrupted_core_switch_alone(self):
        # The firmware may raise it at any moment; it never restarts the service.
        self.journal("switched")
        self.shell('ts_firewall_apply() { echo applied >>"$RUN/lifecycle"; }; ID=107; ts_mutation start_nat')
        self.assertEqual(self.lifecycle(), ["applied"])
        self.assertTrue((self.data / "update.txn").exists())

    def test_bad_journal_is_acknowledged_and_reported_as_failed_job(self):
        (self.data / "update.txn").write_text("invalid JSON")
        result = self.shell('ID=106; ts_mutation stop', check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read("reply.json"), {"accepted": True, "job_id": "106"})
        job = json.loads((self.web / "tailscale3_106.json").read_text())
        self.assertEqual((job["state"], job["phase"]), ("failed", "recovery"))
        self.assertEqual(self.lifecycle(), [])

    def test_shared_lock_excludes_stop_and_updater_in_both_directions(self):
        source = '. "$TSKS_ROOT/scripts/tailscale_lib.sh"; ts_init; ts_lock; echo locked; read done'
        for method, action in (("tailscale_core", "update"), ("tailscale_config", "stop")):
            with self.subTest(method=method):
                proc = subprocess.Popen([backend.SHELL, "-c", source], env=self.env, text=True,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                try:
                    self.assertEqual(proc.stdout.readline().strip(), "locked")
                    result = self.entry(method, "107", action, check=False)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "busy"})
                    self.assert_untouched()
                finally:
                    proc.communicate("done\n", timeout=5)

    def test_public_check_job_lookup_and_unknown_job_shapes(self):
        self.entry("tailscale_core", "108", "check")
        self.assertEqual(self.read("reply.json"), {"accepted": True, "job_id": "108"})
        self.entry("tailscale_job", "109", "108")
        self.assertEqual(self.read("reply.json")["state"], "success")
        self.entry("tailscale_job", "110", "9999999")
        self.assertEqual(self.read("reply.json")["state"], "unknown")
        self.assertNotEqual(self.entry("tailscale_job", "111", "../../outside", check=False).returncode, 0)
        self.assert_untouched()

    def test_public_core_recovery_failure_has_accepted_ack_and_terminal_job(self):
        (self.data / "update.txn").write_text("invalid JSON")
        result = self.entry("tailscale_core", "112", "check", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read("reply.json"), {"accepted": True, "job_id": "112"})
        job = json.loads((self.web / "tailscale3_112.json").read_text())
        self.assertEqual((job["state"], job["phase"]), ("failed", "recovery_required"))

    def test_diagnostic_summary_excludes_identity_and_authorization_url(self):
        self.write("status.json", dict(self.status, auth_url="https://login.tailscale.com/a/private-auth-token"))
        (self.base / "proc/uptime").write_text("12345.01 123.0\n")
        self.entry("tailscale_diagnostics", "113")
        job = json.loads((self.web / "tailscale3_113.json").read_text())
        self.assertEqual(job["state"], "success")
        for path in self.web.iterdir():
            content = path.read_text()
            self.assertNotIn("private-auth-token", content)
            self.assertNotIn("original-identity-and-current-preferences", content)
        self.assertTrue((self.run / "diagnostics.json").exists())

    def test_diagnostic_summary_shows_plugin_events_and_policy_rules(self):
        (self.base / "proc/uptime").write_text("12345.01 123.0\n")
        (self.run / "events.log").write_text("2026-11-18T10:00:00Z 应用连接器：定期学习的查询被访问控制拒绝，30 分钟后重试\n")
        self.write("ip-rules.json", {"-4": [["pref", "5210", "fwmark", "0x80000/0xff0000", "lookup", "main"],
                                            ["pref", "5270", "lookup", "52"], ["pref", "32766", "lookup", "main"]], "-6": []})
        self.entry("tailscale_diagnostics", "114")
        log = (self.web / "tailscale3_114.log").read_text()
        # Notices of the minute task reach no page log of their own.
        self.assertIn("2026-11-18T10:00:00Z 应用连接器：定期学习的查询被访问控制拒绝", log)
        self.assertIn("策略路由规则（IPv4，优先级 5200–5299）", log)
        self.assertIn("5270:\tfrom all lookup 52", log)
        self.assertNotIn("32766", log)
        self.assertIn("策略路由规则（IPv6，优先级 5200–5299）", log)
        # The summary itself is no event.
        self.assertNotIn("诊断摘要", (self.run / "events.log").read_text())
        self.entry("tailscale_diagnostics", "115")
        self.assertEqual((self.web / "tailscale3_115.log").read_text().count("Tailscale 诊断摘要"), 1)


if __name__ == "__main__":
    unittest.main()
