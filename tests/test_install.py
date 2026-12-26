"""Transactional installer simulations; all commands and roots are local fixtures.

The helper is a fixture here to isolate installation/rollback behavior. Actual
signature, archive and timeout security is tested by cmd/tsks-helper Go tests.
The installer gets an explicit command inventory, never the host's full PATH.
The BusyBox runner supplies the same-version applets for that inventory.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHELL = os.environ.get('TSKS_TEST_SHELL', '/bin/sh')
PLUGIN_VERSION = (ROOT / 'VERSION').read_text().strip()
FIRMWARE_TOOLS = ('awk', 'cat', 'chmod', 'cp', 'dirname', 'find', 'grep', 'ln',
                  'mkdir', 'readlink', 'rm', 'rmdir', 'sed', 'sleep',
                  'tr', 'wc', 'which')
MOCK = r'''#!/usr/bin/env python3
import fcntl,hashlib,json,os,sys
from pathlib import Path
root=Path(os.environ['MOCK_ROOT']); name=Path(sys.argv[0]).name; args=sys.argv[1:]
def read(name,default):
    try:return json.loads((root/name).read_text())
    except FileNotFoundError:return default
def write(name,data):(root/name).write_text(json.dumps(data))
def json_vars(argv):
    # Same values as json-get, as shell assignments.
    import re
    out=[];doc=None;selected=False
    for arg in argv:
        if arg.startswith('@'):
            selected=True
            try:doc=json.loads(Path(arg[1:]).read_text())
            except (OSError,ValueError):doc=None
            continue
        name,sep,field=arg.partition('=')
        if not selected or not sep or not field or re.fullmatch('[a-z][a-z0-9_]{0,31}',name) is None:sys.exit(2)
        if doc is None:continue
        try:
            data=doc
            for key in field.split('.'):data=data[key]
        except (KeyError,TypeError):continue
        text=(data if isinstance(data,str) else json.dumps(data)).rstrip('\n')
        out.append(name+"='"+text.replace("'","'\\''")+"'\n")
    return ''.join(out)
with (root/'calls.jsonl').open('a') as f:f.write(json.dumps([name,args])+'\n')
if name=='nvram':print(read('nvram.json',{}).get(args[1],''))
elif name=='uname':print(read('machine.json','armv7l') if args==['-m'] else read('kernel.json','4.19.183'))
elif name=='df':print('Filesystem 1024-blocks Used Available Capacity Mounted\nfixture 1048576 0 '+str(read('space.json',1048576))+' 0% /')
elif name=='sync':pass
elif name=='mv':
    import subprocess
    if (root/'fail-move').exists() and args[-1].endswith('/res/tailscale3.js'):
        (root/'fail-move').unlink();sys.exit(1)
    if (root/'fail-identity-move').exists() and args[-1].endswith('/tailscaled.state'):sys.exit(1)
    sys.exit(subprocess.run(['/bin/mv',*args]).returncode)
elif name=='dbus':
    data=read('config.json',{})
    if args[0]=='get':
        if (root/'fail-dbus-get').exists() and (root/'fail-dbus-get').read_text()==args[1]:sys.exit(1)
        if (root/'fail-dbus-get-late').exists() and (root/'fail-dbus-get-late').read_text()==args[1]:
            if any(Path(os.environ['TSKS_ROOT']).glob('.tailscale-install.*/state.*')):sys.exit(1)
        print(data.get(args[1],''))
    elif args[0]=='set':
        key,value=args[1].split('=',1)
        if (root/'fail-dbus-set').exists() and (root/'fail-dbus-set').read_text()==key:sys.exit(1)
        data[key]=value;write('config.json',data)
    elif args[0]=='remove':
        if (root/'fail-dbus-remove').exists() and (root/'fail-dbus-remove').read_text()==args[1]:
            (root/'fail-dbus-remove').unlink();sys.exit(1)
        data.pop(args[1],None);write('config.json',data)
elif name=='flock':
    try:fcntl.flock(int(args[-1]),fcntl.LOCK_UN if '-u' in args else fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:sys.exit(1)
elif name=='openssl':
    if args[:2]!=['dgst','-sha256'] or len(args)!=3:sys.exit(1)
    print('SHA256('+args[2]+')= '+hashlib.sha256(Path(args[2]).read_bytes()).hexdigest())
elif name=='sha256sum':print(hashlib.sha256(Path(args[0]).read_bytes()).hexdigest()+'  '+args[0])
elif name=='tsks-helper':
    if args[0]=='sha256':print(hashlib.sha256(Path(args[1]).read_bytes()).hexdigest())
    elif args[0]=='check-tree':
        base=Path(args[1]);seen=set()
        try:
            for line in (base/'manifest.sha256').read_text().splitlines():
                digest,name=line.split('  ',1)
                if name in seen:sys.exit(1)
                seen.add(name)
                file=base/name
                if file.is_symlink() or not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest()!=digest:sys.exit(1)
            if {p.relative_to(base).as_posix() for p in base.rglob('*') if p.is_file() and p.name!='manifest.sha256'}!=seen:sys.exit(1)
        except (OSError,ValueError):sys.exit(1)
    elif args[0]=='elf':
        data=Path(args[1]).read_bytes()
        expected={'arm':(1,40),'arm64':(2,183)}.get(args[2])
        if not expected or len(data)<20:sys.exit(1)
        if data[:6]!=b'\x7fELF'+bytes((expected[0],1)) or int.from_bytes(data[18:20],'little')!=expected[1]:sys.exit(1)
    elif args[0]=='verify':
        data=json.loads(Path(args[1]).read_text())
        if not data.get('valid'):sys.exit(1)
        print(json.dumps(data[args[3]]))
    elif args[0]=='json-get':
        try:
            data=json.loads(Path(args[1]).read_text())
            for key in args[2].split('.'):data=data[key]
            print(data if isinstance(data,str) else json.dumps(data))
        except (FileNotFoundError,KeyError,ValueError):sys.exit(1)
    elif args[0]=='json-vars':
        sys.stdout.write(json_vars(args[1:]))
    elif args[0]=='status':
        if '--vars' in args:
            sample=Path(args[args.index('--vars')+1]);sample.write_text(json.dumps({'ok':True})+'\n')
            sys.stdout.write(json_vars(['@'+str(sample)]+args[args.index('--vars')+2:]))
        else:print(json.dumps({'ok':True}))
    elif args[0]=='version':
        digest=hashlib.sha256(Path(args[1]).read_bytes()).hexdigest()
        value=read('versions.json',{}).get(digest)
        if not value:sys.exit(1)
        print(value)
    elif args[0]=='timeout':
        # The wrapped command is usually another fixture: run it in this
        # process rather than paying for a second interpreter on every call.
        # Only a path that the kernel would execute as this very file
        # qualifies; anything else still runs as a real child process.
        target=args[2] if '/' in args[2] else next((os.path.join(d,args[2]) for d in os.environ['PATH'].split(os.pathsep) if os.access(os.path.join(d,args[2]),os.X_OK)),None)
        try:same=target is not None and os.access(target,os.X_OK) and os.path.samefile(target,__file__)
        except OSError:same=False
        if same:
            sys.argv=[target,*args[3:]]
            exec(compile(Path(target).read_text(),target,'exec'),{'__name__':'__main__','__file__':target})
            sys.exit(0)
        import subprocess
        sys.exit(subprocess.run(args[2:]).returncode)
    elif args[0]=='atomic-link':
        target=Path(args[2]); temporary=target.with_name(target.name+'.new')
        temporary.symlink_to(args[1]);temporary.replace(target)
    else:raise RuntimeError(args)
else:raise RuntimeError(name)
'''
LIBRARY = r'''#!/bin/sh
ts_init() {
 KSROOT=$TSKS_ROOT; DATA=$KSROOT/tailscale; RUN=$TSKS_RUN
 STATE=$KSROOT/configs/tailscale/tailscaled.state
 mkdir -p "$RUN" "${STATE%/*}"
 TS_LOCKED=0
}
ts_lock() { exec 9>"$RUN/operation.lock"; flock -n 9 || return; TS_LOCKED=1; }
ts_unlock() { flock -u 9; exec 9>&-; }
ts_stop() { printf '%s\n' stop >>"$MOCK_ROOT/lifecycle"; }
ts_lan_rules_clear() { :; }
ts_start() {
 printf 'start version=%s\n' "$(dbus get tailscale_version)" >>"$MOCK_ROOT/lifecycle"
 if [ -f "$MOCK_ROOT/fail-start" ]; then
   rm -f "$MOCK_ROOT/fail-start"
   printf damaged >"$STATE"
   return 1
 fi
 return 0
}
ts_pid_alive() { [ -f "$MOCK_ROOT/daemon-alive" ]; }
'''


# The boot entry an existing installation leaves behind. After a failed install
# the restored release starts itself through it; it records whether the
# installer still held the lifecycle lock.
OLD_INIT = r'''#!/bin/sh
if ( exec 9>"$TSKS_RUN/operation.lock"; flock -n 9 ); then lock=free; else lock=held; fi
printf 'restored %s %s lock=%s\n' "${0##*/}" "$*" "$lock" >>"$MOCK_ROOT/lifecycle"
[ ! -f "$MOCK_ROOT/fail-restored-start" ]
'''


def binary(arch, marker=b'new'):
    data = bytearray(128)
    data[:6] = b'\x7fELF' + bytes([1 if arch == 'arm' else 2, 1])
    data[18:20] = (40 if arch == 'arm' else 183).to_bytes(2, 'little')
    data[64:64+len(marker)] = marker
    return bytes(data)


def descriptor(content, arch, version='1.102.4', build='r1'):
    return dict(schema=1, arch=arch, version=version, build=build, unpacked_size=len(content),
                binary_sha256=hashlib.sha256(content).hexdigest())


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='tsks-install-')
        self.base = Path(self.temp.name)
        self.pkg = self.base / 'package/tailscaleks'
        self.ks = self.base / 'koolshare'
        self.mock = self.base / 'mock'
        self.utilities = self.base / 'utilities'
        self.run = self.base / 'run'
        self.ks.mkdir(); self.mock.mkdir(); self.utilities.mkdir(); self.run.mkdir()
        busybox = os.environ.get('TSKS_TEST_BUSYBOX')
        for name in FIRMWARE_TOOLS:
            target = busybox or shutil.which(name)
            if not target:
                raise RuntimeError('Test host lacks fixture utility: ' + name)
            (self.utilities / name).symlink_to(target)
        shutil.copytree(ROOT / 'plugin', self.pkg)
        (self.pkg / 'version').write_text(PLUGIN_VERSION + '\n')
        (self.pkg / '.valid').write_text('hnd\nqca\nipq32\nipq64\nmtk\n')
        (self.pkg / 'scripts/tailscale_lib.sh').write_text(LIBRARY)
        command = self.mock / 'mock-command'
        command.write_text(MOCK.replace('#!/usr/bin/env python3', '#!' + sys.executable + ' -S'))
        command.chmod(0o755)
        for name in ('dbus', 'nvram', 'uname', 'flock', 'df', 'mv', 'sync'):
            (self.mock / name).symlink_to(command)
        (self.mock / 'openssl').symlink_to(os.environ.get('TSKS_TEST_OPENSSL') or command)
        manifest = {'valid': True}; versions = {}
        for arch in ('arm', 'arm64'):
            target = self.pkg / 'payload' / arch
            target.mkdir(parents=True)
            core = binary(arch)
            (target / 'tailscale.combined').write_bytes(core)
            (target / 'tailscale.combined').chmod(0o755)
            shutil.copyfile(command, target / 'tsks-helper')
            (target / 'tsks-helper').chmod(0o755)
            desc = descriptor(core, arch)
            (target / 'descriptor.json').write_text(json.dumps(desc))
            manifest[arch] = desc
            versions[desc['binary_sha256']] = desc['version']
        (self.pkg / 'release.json').write_text(json.dumps(manifest))
        self.write('versions.json', versions)
        self.write('config.json', {})
        self.write('nvram.json', {'productid': 'RT-AX88U'})
        self.env = dict(os.environ, TSKS_ROOT=str(self.ks), TSKS_RUN=str(self.run), TSKS_WEB=str(self.base / 'web'),
                        TSKS_PROC=str(self.base / 'proc'), MOCK_ROOT=str(self.mock), PATH=os.pathsep.join((str(self.mock), str(self.utilities))))
        (self.base / 'proc').mkdir()
        (self.base / 'proc/meminfo').write_text('MemAvailable: 131072 kB\n')
        self.checksums()

    def tearDown(self):
        self.temp.cleanup()

    def write(self, name, value):
        (self.mock / name).write_text(json.dumps(value))

    def read(self, name):
        return json.loads((self.mock / name).read_text())

    def checksums(self):
        lines = []
        for path in sorted(self.pkg.rglob('*')):
            if path.is_file() and path.name != 'manifest.sha256':
                lines.append(hashlib.sha256(path.read_bytes()).hexdigest() + '  ' + path.relative_to(self.pkg).as_posix() + '\n')
        (self.pkg / 'manifest.sha256').write_text(''.join(lines))

    # Runs the installer with the process ID of a run that a power loss cut
    # short while it copied files, and with what that run left in its stage.
    AFTER_POWER_LOSS = '''d=$1/.tailscale-install.$$; mkdir -p "$d/core" "$d/dbus" "$d/backup/webs"
for f in core/tailscale.combined core/descriptor.json dbus/tailscale_port backup/webs/Module_tailscaleks.asp files; do echo stale >"$d/$f"; done
exec "$2" "$3"'''

    def install(self, success=True, after_power_loss=False):
        # The real host scans the entire installer before executing it. Keep
        # the literal grep semantics so comments are covered as on the router.
        gate = 'a=$(grep "detect_package" "$1"); b=$(grep "ks_tar_install" "$1"); [ -z "$a" ] && [ -z "$b" ]'
        result = subprocess.run([SHELL, '-c', gate, 'host-preflight', str(self.pkg / 'install.sh')], env=self.env, text=True, capture_output=True, timeout=5)
        if result.returncode == 0:
            command = [SHELL, str(self.pkg / 'install.sh')]
            if after_power_loss:
                command = [SHELL, '-c', self.AFTER_POWER_LOSS, 'earlier-run', str(self.ks), *command]
            result = subprocess.run(command, env=self.env, text=True, capture_output=True, timeout=30)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def test_host_preflight_stops_a_comment_match_before_plugin_execution(self):
        original = (self.pkg / 'install.sh').read_text()
        for token in ('detect_package', 'ks_tar_install'):
            (self.pkg / 'install.sh').write_text(original + '\n# Reference: ' + token + '.sh\n')
            self.checksums()
            self.install(False)
            self.assertEqual(self.calls('tsks-helper'), [])
            self.assertFalse((self.mock / 'lifecycle').exists())

    def calls(self, name):
        file = self.mock / 'calls.jsonl'
        values = [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []
        return [args for tool, args in values if tool == name]

    def installed(self, name='1.90.2-r1-arm', **fields):
        """A stopped installation as 3.6.0 leaves it, with one core as both pointers' target."""
        arch = name.rsplit('-', 1)[1]
        core = self.installed_core(name, arch)
        if fields:
            file = self.ks / 'tailscale/cores' / name / 'descriptor.json'
            file.write_text(json.dumps(dict(json.loads(file.read_text()), **fields)))
        for pointer in ('current', 'previous'):
            (self.ks / 'tailscale' / pointer).symlink_to('cores/' + name)
        for folder in ('bin', 'scripts', 'init.d', 'webs', 'configs/tailscale'):
            (self.ks / folder).mkdir(parents=True)
        for entry in ('tailscale', 'tailscaled'):
            (self.ks / 'bin' / entry).symlink_to('../tailscale/current/' + entry)
        (self.ks / 'bin/tsks-helper').write_text('old helper')
        for script in ('tailscale_config', 'tailscale_tsnets', 'uninstall_tailscaleks.sh'):
            (self.ks / 'scripts' / script).write_text('old ' + script)
        (self.ks / 'webs/Module_tailscaleks.asp').write_text('old page')
        (self.ks / 'init.d/S96tailscale.sh').write_text(OLD_INIT)
        (self.ks / 'init.d/S96tailscale.sh').chmod(0o755)
        (self.ks / 'configs/tailscale/tailscaled.state').write_text('preserved-identity')
        self.write('config.json', {'tailscale_version': '3.6.0', 'tailscale_enable': '0', 'tailscale_accept_routes': '0'})
        return core

    def tree(self):
        """Every path under the software center, with its bytes, mode or link target."""
        return {path.relative_to(self.ks).as_posix(): os.readlink(path) if path.is_symlink() else
                (path.stat().st_mode & 0o777, path.read_bytes() if path.is_file() else None)
                for path in self.ks.rglob('*')}

    MARKETPLACE = {'softcenter_module_tailscale_' + key: value for key, value in (
        ('version', '2.0.21'), ('install', '1'), ('name', 'tailscale'), ('title', 'Tailscale'), ('md5', 'a' * 32))}

    def marketplace(self, enabled):
        """The marketplace plugin, as versions up to 3.3.0 of this one also registered."""
        for rel in ('bin', 'scripts', 'init.d', 'webs', 'configs/tailscale'):
            (self.ks / rel).mkdir(parents=True)
        (self.ks / 'bin/tailscale.combined').write_bytes(binary('arm', b'marketplace'))
        for name in ('tailscale', 'tailscaled'):
            (self.ks / 'bin' / name).symlink_to('tailscale.combined')
        for rel in ('scripts/tailscale_config', 'scripts/uninstall_tailscale.sh', 'webs/Module_tailscale.asp', 'init.d/S96tailscale.sh'):
            (self.ks / rel).write_text('marketplace ' + rel)
        (self.ks / 'configs/tailscale/tailscaled.state').write_text('marketplace-identity')
        self.write('config.json', dict(self.MARKETPLACE, tailscale_version='2.0.21', tailscale_enable=enabled, tailscale_custom_routes='1'))

    def test_the_marketplace_plugin_must_be_uninstalled_first_and_is_not_touched(self):
        for enabled in ('0', '1'):
            with self.subTest(enabled=enabled):
                shutil.rmtree(self.ks); self.ks.mkdir()
                self.marketplace(enabled)
                config, tree = self.read('config.json'), self.tree()
                daemon = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
                try:
                    folder = self.base / 'proc' / str(daemon.pid); folder.mkdir()
                    argv = [str(self.ks / 'bin/tailscaled'), '--state=' + str(self.ks / 'configs/tailscale/tailscaled.state')]
                    (folder / 'cmdline').write_bytes(b'\0'.join(part.encode() for part in argv) + b'\0')
                    result = self.install(False)
                    self.assertIsNone(daemon.poll())
                finally:
                    daemon.terminate(); daemon.wait(timeout=5)
                self.assertEqual(result.returncode, 1)
                for part in ('检测到插件市场的 Tailscale 插件，或本插件 3.3.0 及更早的版本', '再到软件中心卸载', '设备身份会保留', '没有做任何改动'):
                    self.assertIn(part, result.stderr)
                self.assertEqual(self.read('config.json'), config)
                self.assertEqual(self.tree(), tree)
                # Nothing from the package ran, and nothing was stopped.
                self.assertEqual(self.calls('tsks-helper'), [])
                self.assertFalse((self.mock / 'lifecycle').exists())

    def test_the_marketplace_plugin_installed_over_this_one_is_refused_and_keeps_both_registrations(self):
        self.installed(); self.registered()
        self.write('config.json', dict(self.read('config.json'), **self.MARKETPLACE))
        before, tree = self.read('config.json'), self.tree()
        result = self.install(False)
        self.assertEqual(result.returncode, 2)
        self.assertIn('检测到插件市场的 Tailscale 插件', result.stderr)
        self.assertEqual(self.read('config.json'), dict(before, softcenter_module_tailscaleks_version='3.6.0'))
        self.assertEqual(self.tree(), tree)

    def test_an_unreadable_registration_stops_the_installation(self):
        (self.mock / 'fail-dbus-get').write_text('softcenter_module_tailscale_install')
        result = self.install(False)
        self.assertIn('无法读取软件中心的登记，没有做任何改动', result.stderr)
        self.assertEqual(self.calls('tsks-helper'), [])

    def test_an_unreadable_registration_of_this_plugin_counts_as_registered(self):
        # Taken for a fresh installation, a failure would let the software
        # center drop the plugin from its list.
        self.installed(); self.registered()
        (self.mock / 'fail-dbus-get').write_text('softcenter_module_tailscaleks_install')
        (self.mock / 'fail-dbus-set').write_text('softcenter_module_tailscaleks_link')
        self.assertEqual(self.install(False).returncode, 2)
        self.assertEqual(self.read('config.json')['softcenter_module_tailscaleks_version'], '3.6.0')

    def test_a_setting_that_turns_unreadable_is_not_replaced_by_its_default(self):
        self.installed(); self.registered()
        for key, value in (('tailscale_app_connector', '1'), ('tailscale_enable', '1'), ('tailscale_port', '30000')):
            with self.subTest(key=key):
                self.write('config.json', dict(self.read('config.json'), **{key: value}))
                (self.mock / 'fail-dbus-get-late').write_text(key)
                self.install()
                self.assertEqual(self.read('config.json')[key], value)

    def test_a_stage_from_an_interrupted_run_is_neither_reused_nor_left_behind(self):
        self.installed(); self.registered()
        files = lambda: {name: value for name, value in self.tree().items() if isinstance(value, str) or value[1] is not None}
        config, before = self.read('config.json'), files()
        # The last registration fails: everything is put back, and only that.
        (self.mock / 'fail-dbus-set').write_text('softcenter_module_tailscaleks_link')
        self.assertIn('无法注册插件', self.install(False, after_power_loss=True).stderr)
        self.assertEqual(files(), before)
        self.assertEqual({key: value for key, value in self.read('config.json').items() if key != 'softcenter_module_tailscaleks_version'}, config)
        (self.mock / 'fail-dbus-set').unlink()
        self.install(after_power_loss=True)
        core = self.ks / 'tailscale/cores/1.90.2-r1-arm'
        self.assertEqual(sorted(path.name for path in core.iterdir()), ['descriptor.json', 'tailscale', 'tailscale.combined', 'tailscaled'])
        self.assertFalse(list(self.ks.glob('.tailscale-install.*')))

    def test_the_identity_is_put_back_whole_or_stays_in_the_backup(self):
        self.installed(); (self.mock / 'fail-start').touch(); (self.mock / 'fail-identity-move').touch()
        self.assertIn('安装备份保留于', self.install(False).stderr)
        folder = self.ks / 'configs/tailscale'
        # What the failed version left is untouched, not half overwritten.
        self.assertEqual({path.name: path.read_text() for path in folder.iterdir()}, {'tailscaled.state': 'damaged'})
        self.assertEqual([path.read_text() for path in self.ks.glob('.tailscale-install.*/state')], ['preserved-identity'])

    def test_the_identity_is_not_put_back_through_a_link(self):
        self.installed(); (self.mock / 'fail-start').touch()
        folder = self.ks / 'configs/tailscale'
        other = self.base / 'another-file'; other.write_text('mine')
        (folder / 'tailscaled.state.restored').symlink_to(other)
        self.install(False)
        self.assertEqual(((folder / 'tailscaled.state').read_text(), (folder / 'tailscaled.state').is_symlink(), other.read_text()), ('preserved-identity', False, 'mine'))

    def test_the_identity_is_on_the_disk_before_it_replaces_the_old_one(self):
        # A rename can reach the disk before the content it names: after a
        # power loss the identity would be empty.
        self.installed(); (self.mock / 'fail-start').touch()
        self.install(False)
        calls = [json.loads(line) for line in (self.mock / 'calls.jsonl').read_text().splitlines()]
        steps = [name for name, args in calls if name == 'sync' or (name == 'mv' and args[-1].endswith('/tailscaled.state'))]
        self.assertEqual(steps, ['sync', 'mv', 'sync'])

    def test_the_core_pointer_is_never_missing_while_a_failure_is_undone(self):
        # Without it the next installation takes the cores for abandoned ones
        # and deletes them.
        core = self.installed(); (self.mock / 'fail-start').touch()
        self.install(False)
        pointer = self.ks / 'tailscale/current'
        self.assertEqual(pointer.readlink().as_posix(), 'cores/1.90.2-r1-arm')
        links = [args for args in self.calls('tsks-helper') if args[0] == 'atomic-link' and args[2] == str(pointer)]
        self.assertEqual([args[1] for args in links], ['cores/1.90.2-r1-arm'] * 2)

    def test_a_backup_kept_after_a_failed_restore_is_never_deleted(self):
        self.installed(); self.registered()
        kept = self.ks / '.tailscale-install.77'; kept.mkdir()
        (kept / 'state.present').touch(); (kept / 'state').write_text('the only copy')
        # Cut short between the copy of the identity and its mark, or not the
        # installer's at all.
        early = self.ks / '.tailscale-install.78'; early.mkdir()
        (early / 'state').write_text('a copy')
        # Only a process ID, and that with '.1' added once or more, is a name the installer gives.
        own = [self.ks / ('.tailscale-install.' + name) for name in ('backup', '2026-12-old', '77.2026', '88..', '99.0', '.1', '1.1x')]
        for path in own:
            path.mkdir()
            (path / 'notes').write_text('mine')
        gone = [self.ks / name for name in ('.tailscale-install.79', '.tailscale-install.79.1', '.tailscale-install.79.1.1')]
        for path in gone:
            path.mkdir()
        self.install()
        self.assertEqual((kept / 'state').read_text(), 'the only copy')
        self.assertEqual((early / 'state').read_text(), 'a copy')
        self.assertEqual([(path / 'notes').read_text() for path in own], ['mine'] * len(own))
        self.assertFalse([path for path in gone if path.exists()])

    def test_fresh_install_selects_only_local_arch_and_registers_after_start(self):
        self.install()
        self.assertEqual((self.ks / 'tailscale/current').readlink().as_posix(), 'cores/1.102.4-r1-arm')
        self.assertEqual((self.ks / 'bin/tailscale').readlink().as_posix(), '../tailscale/current/tailscale')
        self.assertTrue((self.ks / 'res/tailscale3.js').is_file())
        self.assertFalse(any('arm64' in p.name for p in self.ks.rglob('*')))
        self.assertEqual(self.read('config.json')['tailscale_version'], PLUGIN_VERSION)
        self.assertEqual(self.read('config.json')['tailscale_enable'], '0')
        self.assertEqual(self.read('config.json')['tailscale_accept_dns'], '0')
        self.assertEqual(self.read('config.json')['tailscale_custom_routes_enable'], '0')
        self.assertEqual(self.read('config.json')['tailscale_accept_routes_lan'], '1')
        self.assertEqual(self.read('config.json')['tailscale_app_connector_periodic'], '0')
        self.assertEqual(self.read('config.json')['tailscale_app_connector'], '0')
        self.assertNotIn('tailscale_custom_routes', self.read('config.json'))
        self.assertIn('start version=\n', (self.mock / 'lifecycle').read_text())
        self.assertFalse(list(self.ks.glob('.tailscale-install.*')))

    NEW_FILES = ('webs/Module_tailscaleks.asp', 'res/icon-tailscaleks.png', 'scripts/uninstall_tailscaleks.sh')

    def registration(self):
        return {key: value for key, value in self.read('config.json').items() if key.startswith('softcenter_module_')}

    def test_install_registers_a_module_name_the_marketplace_does_not_use(self):
        self.install()
        # The software center pairs installed plugins with its catalogue by this
        # name and splits the key on "_", so the name itself contains none.
        self.assertEqual(self.registration(), {
            'softcenter_module_tailscaleks_version': PLUGIN_VERSION,
            'softcenter_module_tailscaleks_install': '1',
            'softcenter_module_tailscaleks_name': 'tailscaleks',
            'softcenter_module_tailscaleks_title': 'Tailscale',
            'softcenter_module_tailscaleks_description': '连接 Tailscale 网络，共享局域网和互联网出口',
            'softcenter_module_tailscaleks_author': 'ThetaPilla, sadog',
            # The software center's "官网 / GitHub" button opens this address.
            'softcenter_module_tailscaleks_link': 'https://github.com/thetapilla/tailscale-koolshare'})
        for rel in self.NEW_FILES:
            self.assertTrue((self.ks / rel).is_file(), rel)
        self.assertIn("'Module_tailscaleks.asp'", (self.ks / 'webs/Module_tailscaleks.asp').read_text())

    def test_universal_and_hnd_install_without_optional_firmware_commands(self):
        for name in ('od', 'timeout', 'command', 'sha256sum'):
            self.assertIsNone(shutil.which(name, path=self.env['PATH']))
        for package in ('universal', 'hnd'):
            with self.subTest(package=package):
                if package == 'hnd':
                    shutil.rmtree(self.ks)
                    self.ks.mkdir()
                    self.write('config.json', {})
                    (self.pkg / '.valid').write_text('hnd\n')
                    shutil.rmtree(self.pkg / 'payload/arm64')
                    self.checksums()
                result = self.install()
                self.assertNotIn('not found', result.stderr)
                self.assertIn(['elf', str(self.pkg / 'payload/arm/tailscale.combined'), 'arm'], self.calls('tsks-helper'))
                self.assertEqual(self.read('config.json')['tailscale_version'], PLUGIN_VERSION)

    def test_odmpid_platform_mapping_selects_arm64_and_matching_valid(self):
        self.write('nvram.json', {'productid': 'RT-AX88U', 'odmpid': 'TX-AX6000'})
        (self.pkg / '.valid').write_text('mtk\n'); self.checksums(); self.install()
        self.assertEqual((self.ks / 'tailscale/current').readlink().as_posix(), 'cores/1.102.4-r1-arm64')
        self.assertFalse(any(p.name.endswith('-arm') for p in (self.ks / 'tailscale/cores').iterdir()))

    def test_platform_mismatch_and_old_kernel_fail_before_helper_execution(self):
        (self.pkg / '.valid').write_text('mtk\n'); self.checksums(); self.install(False)
        self.assertEqual(self.calls('tsks-helper'), [])
        (self.pkg / '.valid').write_text('hnd\n'); self.write('kernel.json', '2.6.36'); self.checksums(); self.install(False)
        self.assertEqual(self.calls('tsks-helper'), [])

    def test_bootstrap_rejects_tampered_helper_and_verifier_rejects_unlisted_files(self):
        with (self.pkg / 'payload/arm/tsks-helper').open('a') as f: f.write('\n# tampered\n')
        self.install(False); self.assertEqual(self.calls('tsks-helper'), [])
        self.checksums(); (self.pkg / 'scripts/tailscale_unlisted').write_text('bad')
        self.install(False)
        self.assertEqual(self.calls('tsks-helper'), [['check-tree', str(self.pkg)]])
        self.assertFalse((self.mock / 'lifecycle').exists())

    def test_missing_bootstrap_crypto_stops_before_helper_execution(self):
        (self.mock / 'openssl').unlink()
        result = self.install(False)
        self.assertIn('固件缺少 SHA-256 校验工具', result.stderr)
        self.assertEqual(self.calls('tsks-helper'), [])
        self.assertFalse((self.mock / 'lifecycle').exists())

    def test_native_sha256_bootstrap_works_without_openssl(self):
        (self.mock / 'openssl').unlink()
        (self.mock / 'sha256sum').symlink_to(self.mock / 'mock-command')
        self.install()
        self.assertEqual(self.calls('sha256sum'), [[str(self.pkg / 'payload/arm/tsks-helper')]])
        self.assertEqual(self.calls('openssl'), [])

    def test_traversal_manifest_and_package_symlink_are_rejected(self):
        with (self.pkg / 'manifest.sha256').open('a') as f: f.write('0' * 64 + '  ../../outside\n')
        self.install(False); self.assertEqual(self.calls('tsks-helper'), [])
        self.checksums(); (self.pkg / 'bad-link').symlink_to('/etc/passwd')
        self.install(False); self.assertEqual(self.calls('tsks-helper'), [])

    def test_signed_core_hash_and_arch_are_validated_before_stop(self):
        core = self.pkg / 'payload/arm/tailscale.combined'
        core.write_bytes(binary('arm', b'tampered')); self.checksums()
        result = self.install(False)
        self.assertIn('核心 SHA-256 校验失败', result.stderr)
        self.assertNotIn('签名', result.stderr)
        self.assertFalse((self.mock / 'lifecycle').exists())
        data = json.loads((self.pkg / 'release.json').read_text())
        data['arm'] = descriptor(binary('arm64'), 'arm')
        core.write_bytes(binary('arm64')); (self.pkg / 'release.json').write_text(json.dumps(data)); self.checksums()
        result = self.install(False)
        self.assertIn('核心 ELF 格式或架构不匹配', result.stderr)
        self.assertNotIn('签名', result.stderr)
        self.assertFalse((self.mock / 'lifecycle').exists())

    def test_unexecutable_and_unexpected_core_versions_have_distinct_errors(self):
        self.write('versions.json', {})
        result = self.install(False)
        self.assertIn('核心无法执行或读取版本超时', result.stderr)
        self.assertNotIn('签名', result.stderr)
        self.assertFalse((self.mock / 'lifecycle').exists())
        digest = hashlib.sha256(binary('arm')).hexdigest()
        self.write('versions.json', {digest: '1.100.0'})
        result = self.install(False)
        self.assertIn('核心实际版本与描述不一致', result.stderr)
        self.assertNotIn('签名', result.stderr)
        self.assertFalse((self.mock / 'lifecycle').exists())

    def test_bad_signature_fails_without_mutating_existing_install(self):
        self.installed(); before, tree = self.read('config.json'), self.tree()
        signed = json.loads((self.pkg / 'release.json').read_text()); signed['valid'] = False
        (self.pkg / 'release.json').write_text(json.dumps(signed)); self.checksums()
        result = self.install(False)
        self.assertIn('核心签名校验失败', result.stderr)
        self.assertEqual(self.read('config.json'), before)
        self.assertEqual(self.tree(), tree)
        self.assertFalse((self.mock / 'lifecycle').exists())

    def test_a_core_taken_over_from_the_marketplace_plugin_earlier_is_kept(self):
        # Versions before 3.7.0 took it over; its build is "legacy".
        old = self.installed('1.90.2-legacy-arm', origin='legacy', build='legacy'); self.install()
        target = self.ks / 'tailscale/current'
        self.assertEqual(target.readlink().as_posix(), 'cores/1.90.2-legacy-arm')
        self.assertEqual((target / 'tailscale.combined').read_bytes(), old)
        self.assertEqual(json.loads((target / 'descriptor.json').read_text())['build'], 'legacy')

    def test_upgrade_replaces_the_plugin_and_removes_the_script_it_no_longer_has(self):
        self.installed(); self.install()
        shipped = {path.name for path in (ROOT / 'plugin/scripts').iterdir()}
        self.assertEqual({path.name for path in (self.ks / 'scripts').iterdir()}, shipped | {'uninstall_tailscaleks.sh'})
        self.assertNotIn('tailscale_tsnets', shipped)
        self.assertNotEqual((self.ks / 'webs/Module_tailscaleks.asp').read_text(), 'old page')
        self.assertEqual((self.ks / 'configs/tailscale/tailscaled.state').read_text(), 'preserved-identity')
        self.assertEqual(self.read('config.json')['tailscale_accept_routes'], '0')
        self.assertIn('start version=3.6.0', (self.mock / 'lifecycle').read_text())

    def test_upgrade_initializes_dns_and_custom_route_defaults(self):
        self.installed(); self.install()
        config = self.read('config.json')
        self.assertEqual(config['tailscale_accept_dns'], '0')
        self.assertEqual(config['tailscale_custom_routes_enable'], '0')
        self.assertEqual(config['tailscale_accept_routes_lan'], '1')
        self.assertEqual(config['tailscale_app_connector_periodic'], '0')
        self.assertEqual(config['tailscale_app_connector'], '0')
        self.assertNotIn('tailscale_custom_routes', config)

    def test_upgrade_retains_existing_dns_and_custom_routes(self):
        self.installed()
        custom = {'tailscale_app_connector': '1', 'tailscale_accept_dns': '1', 'tailscale_custom_routes_enable': '1',
                  'tailscale_custom_routes': '119.188.240.179/32,2001:db8::/64',
                  'tailscale_accept_routes_lan': '0', 'tailscale_app_connector_periodic': '1'}
        self.write('config.json', dict(self.read('config.json'), **custom))
        self.install()
        config = self.read('config.json')
        self.assertEqual({key: config[key] for key in custom}, custom)

    def test_failed_upgrade_preserves_new_keys_and_untrusted_route_bytes(self):
        self.installed()
        original = dict(self.read('config.json'), tailscale_app_connector='1', tailscale_accept_dns='1', tailscale_custom_routes_enable='1',
                        tailscale_custom_routes='bad\ntailscale_enable=1\n$(touch /tmp/never-run)\n')
        self.write('config.json', original)
        (self.mock / 'fail-start').touch()
        self.install(False)
        self.assertEqual(self.read('config.json'), original)

    def test_current_core_and_previous_link_are_retained_on_plugin_upgrade(self):
        old = self.installed(); self.install()
        self.assertEqual((self.ks / 'tailscale/current').readlink().as_posix(), 'cores/1.90.2-r1-arm')
        self.assertEqual((self.ks / 'tailscale/previous').readlink().as_posix(), 'cores/1.90.2-r1-arm')
        self.assertEqual((self.ks / 'tailscale/current/tailscale.combined').read_bytes(), old)
        self.assertFalse((self.ks / 'tailscale/cores/1.102.4-r1-arm').exists())

    def test_the_names_of_the_installed_core_are_put_back(self):
        self.installed()
        core = self.ks / 'tailscale/cores/1.90.2-r1-arm'
        (core / 'tailscaled').unlink()
        (core / 'tailscale').unlink(); (core / 'tailscale').symlink_to('../1.88.1-r1-arm/tailscale.combined')
        self.install()
        self.assertEqual([os.readlink(core / name) for name in ('tailscale', 'tailscaled')], ['tailscale.combined'] * 2)

    def test_a_damaged_installed_core_is_refused_with_the_way_out(self):
        self.installed()
        core = self.ks / 'tailscale/cores/1.90.2-r1-arm'
        intact = {name: (core / name).read_bytes() for name in ('tailscale.combined', 'descriptor.json')}
        for name, damage, reason in (('tailscale.combined', binary('arm', b'bit rot'), '核心 SHA-256 校验失败'), ('descriptor.json', b'{}', '核心描述缺少必要字段')):
            with self.subTest(name=name):
                (core / name).write_bytes(damage); before = self.tree()
                # Installing over it cannot repair it; uninstalling first does, and keeps what matters.
                self.assertIn(f'已安装核心校验失败：{reason}。请先在软件中心卸载本插件，再重新安装；设备身份和设置都会保留', self.install(False).stderr)
                self.assertEqual(self.tree(), before)
                self.assertFalse((self.mock / 'lifecycle').exists())
                (core / name).write_bytes(intact[name])

    def test_start_failure_rolls_back_files_dbus_state_and_core_links(self):
        self.installed(); before, tree = self.read('config.json'), self.tree()
        (self.mock / 'fail-start').touch(); self.install(False)
        # The retired script, the defaults and the identity included.
        self.assertEqual({path: value for path, value in self.tree().items() if path != 'res'}, tree)
        self.assertEqual(self.read('config.json'), before)

    def test_enabled_upgrade_failure_starts_the_restored_release_through_its_boot_entry(self):
        self.installed()
        original = dict(self.read('config.json'), tailscale_enable='1')
        self.write('config.json', original)
        state = self.ks / 'configs/tailscale/tailscaled.state'
        identity = b'{"CorpDNS":true,"WantRunning":false,"PrivateNodeKey":"fixture-identity"}'
        state.write_bytes(identity)
        (self.mock / 'fail-start').touch()
        self.install(False)
        self.assertEqual(self.read('config.json'), original)
        self.assertEqual(state.read_bytes(), identity)
        calls = (self.mock / 'lifecycle').read_text().splitlines()
        self.assertEqual(len([value for value in calls if value.startswith('start version=')]), 1)
        # The restored release takes the lifecycle lock itself.
        self.assertEqual(calls[-1], 'restored S96tailscale.sh start lock=free')
        self.assertEqual((self.ks / 'init.d/S96tailscale.sh').read_text(), OLD_INIT)
        self.assertEqual((self.ks / 'scripts/tailscale_config').read_text(), 'old tailscale_config')
        self.assertFalse(list(self.ks.glob('.tailscale-install.*')))

    def test_a_disabled_restored_release_is_not_started(self):
        self.installed(); (self.mock / 'fail-start').touch(); self.install(False)
        self.assertNotIn('restored', (self.mock / 'lifecycle').read_text())

    def test_a_restored_release_that_fails_to_start_is_reported(self):
        self.installed()
        self.write('config.json', dict(self.read('config.json'), tailscale_enable='1'))
        (self.mock / 'fail-start').touch(); (self.mock / 'fail-restored-start').touch()
        result = self.install(False)
        self.assertIn('已恢复安装前的插件，但服务没有启动成功', result.stderr)
        self.assertNotIn('自动恢复未全部完成', result.stderr)
        self.assertFalse(list(self.ks.glob('.tailscale-install.*')))

    def test_shared_lifecycle_lock_blocks_install_without_stopping_service(self):
        with (self.run / 'operation.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.install(False)
        self.assertFalse((self.mock / 'lifecycle').exists())
        self.assertEqual(self.calls('tsks-helper'), [['check-tree', str(self.pkg)]])

    def test_pending_core_transaction_blocks_install_before_copies(self):
        self.installed(); before = self.read('config.json')
        journal = self.ks / 'tailscale/update.txn'
        journal.write_text('{"phase":"switching","old":"cores/old"}')
        result = self.install(False)
        self.assertIn('recovery_required', result.stderr)
        self.assertEqual(journal.read_text(), '{"phase":"switching","old":"cores/old"}')
        self.assertEqual(self.read('config.json'), before)
        self.assertEqual(self.calls('tsks-helper'), [['check-tree', str(self.pkg)]])
        self.assertEqual(self.calls('mv'), [])
        self.assertFalse((self.mock / 'lifecycle').exists())
        self.assertFalse(list(self.ks.glob('.tailscale-install.*')))

    def test_flash_and_ram_preflight_fail_before_copy_or_stop(self):
        self.write('space.json', 4096); self.install(False)
        self.assertEqual(self.calls('tsks-helper'), [['check-tree', str(self.pkg)]])
        self.assertFalse((self.mock / 'lifecycle').exists())
        self.write('space.json', 1048576)
        (self.base / 'proc/meminfo').write_text('MemAvailable: 8192 kB\n')
        self.install(False)
        self.assertEqual(self.calls('tsks-helper'), [['check-tree', str(self.pkg)]] * 2)
        self.assertFalse((self.mock / 'lifecycle').exists())

    def test_partial_file_replacement_failure_restores_original_install(self):
        self.installed(); before, tree = self.read('config.json'), self.tree()
        (self.mock / 'fail-move').touch(); self.install(False)
        self.assertEqual({path: value for path, value in self.tree().items() if path != 'res'}, tree)
        self.assertEqual(self.read('config.json'), before)

    def test_failed_fresh_start_preserves_newly_generated_identity(self):
        (self.mock / 'fail-start').touch(); self.install(False)
        self.assertEqual((self.ks / 'configs/tailscale/tailscaled.state').read_text(), 'damaged')
        self.assertFalse((self.ks / 'tailscale/current').exists())
        self.assertNotIn('tailscale_version', self.read('config.json'))

    def hnd64_package(self):
        # Its mark is the software center's name for the platform, as in the
        # 32-bit package; only what it holds tells the two apart.
        (self.pkg / '.valid').write_text('hnd\n')
        shutil.rmtree(self.pkg / 'payload/arm')
        self.checksums()

    def hnd_package(self):
        (self.pkg / '.valid').write_text('hnd\n')
        shutil.rmtree(self.pkg / 'payload/arm64')
        self.checksums()

    def installed_core(self, name, arch, marker=b'installed'):
        core = binary(arch, marker)
        target = self.ks / 'tailscale/cores' / name
        target.mkdir(parents=True)
        (target / 'tailscale.combined').write_bytes(core)
        (target / 'tailscale.combined').chmod(0o755)
        version, build = name.split('-')[:2]
        (target / 'descriptor.json').write_text(json.dumps(descriptor(core, arch, version, build)))
        for entry in ('tailscale', 'tailscaled'):
            (target / entry).symlink_to('tailscale.combined')
        versions = self.read('versions.json'); versions[hashlib.sha256(core).hexdigest()] = version; self.write('versions.json', versions)
        return core

    def registered(self):
        # An installed plugin. The software center deleted the version
        # registration before it ran the installer.
        keys = {'softcenter_module_tailscaleks_install': '1', 'softcenter_module_tailscaleks_name': 'tailscaleks', 'tailscale_version': '3.6.0'}
        self.write('config.json', dict(self.read('config.json'), **keys))

    def test_hnd64_package_installs_the_64_bit_core_on_a_64_bit_kernel(self):
        self.write('machine.json', 'aarch64'); self.hnd64_package()
        result = self.install()
        self.assertEqual((self.ks / 'tailscale/current').readlink().as_posix(), 'cores/1.102.4-r1-arm64')
        self.assertIn(['elf', str(self.pkg / 'payload/arm64/tailscale.combined'), 'arm64'], self.calls('tsks-helper'))
        self.assertIn('（hnd / arm64）', result.stdout)
        self.assertNotIn('_hnd64', result.stdout)

    def test_hnd64_package_is_refused_on_a_32_bit_kernel_before_any_program_runs(self):
        self.hnd64_package()
        result = self.install(False)
        self.assertEqual(result.returncode, 1)
        self.assertIn('本机的 Linux 内核是 32 位，不能运行；请改用 _hnd 安装包', result.stderr)
        self.assertEqual(self.calls('tsks-helper'), [])
        self.assertFalse((self.mock / 'lifecycle').exists())
        self.assertFalse((self.ks / 'tailscale').exists())

    def test_hnd64_package_is_refused_on_other_platforms(self):
        self.write('machine.json', 'aarch64'); self.hnd64_package()
        self.write('nvram.json', {'productid': 'TX-AX6000'})
        result = self.install(False)
        self.assertIn('安装包与固件平台不匹配', result.stderr)
        self.assertEqual(self.calls('tsks-helper'), [])

    def test_universal_package_keeps_an_installed_64_bit_core_on_hnd(self):
        self.write('machine.json', 'aarch64')
        old = self.installed_core('1.90.2-r1-arm64', 'arm64')
        (self.ks / 'tailscale/current').symlink_to('cores/1.90.2-r1-arm64')
        result = self.install()
        self.assertEqual((self.ks / 'tailscale/current').readlink().as_posix(), 'cores/1.90.2-r1-arm64')
        self.assertEqual((self.ks / 'tailscale/current/tailscale.combined').read_bytes(), old)
        self.assertIn(['elf', str(self.pkg / 'payload/arm64/tailscale.combined'), 'arm64'], self.calls('tsks-helper'))
        self.assertNotIn('已删除', result.stdout)

    def test_a_32_bit_install_on_a_64_bit_hnd_kernel_mentions_the_64_bit_package(self):
        for machine, mentioned in (('aarch64', True), ('armv7l', False)):
            with self.subTest(machine=machine):
                shutil.rmtree(self.ks); self.ks.mkdir(); self.write('config.json', {})
                self.write('machine.json', machine)
                result = self.install()
                self.assertEqual((self.ks / 'tailscale/current').readlink().as_posix(), 'cores/1.102.4-r1-arm')
                self.assertEqual('也可以改用 _hnd64 安装包' in result.stdout, mentioned)

    def switch_fixture(self):
        """A stopped 32-bit installation with a rollback core and an update offer."""
        self.installed()
        self.installed_core('1.80.0-r1-arm', 'arm', b'older')
        (self.ks / 'tailscale/previous').unlink(); (self.ks / 'tailscale/previous').symlink_to('cores/1.80.0-r1-arm')
        (self.ks / 'tailscale/cores/.candidate-77').mkdir()
        (self.ks / 'tailscale/available.json').write_text('{}')
        (self.ks / 'tailscale/available.signed.json').write_text('{}')
        self.write('machine.json', 'aarch64'); self.hnd64_package()

    def test_switching_is_refused_while_the_plugin_runs(self):
        for condition in ('enabled', 'daemon'):
            with self.subTest(condition=condition):
                shutil.rmtree(self.ks); self.ks.mkdir(); shutil.rmtree(self.base / 'proc'); (self.base / 'proc').mkdir()
                (self.base / 'proc/meminfo').write_text('MemAvailable: 131072 kB\n')
                (self.mock / 'daemon-alive').unlink(missing_ok=True)
                self.write('versions.json', {}); self.pkg_restore()
                self.switch_fixture(); self.registered()
                if condition == 'enabled':
                    self.write('config.json', dict(self.read('config.json'), tailscale_enable='1'))
                else:
                    (self.mock / 'daemon-alive').touch()
                before = self.read('config.json')
                result = self.install(False)
                self.assertEqual(result.returncode, 2)
                self.assertIn('这个安装包使用 64 位核心，路由器上装的是 32 位核心', result.stderr)
                self.assertIn('取消勾选「启用 Tailscale」并点「应用设置」', result.stderr)
                self.assertEqual((self.ks / 'tailscale/current').readlink().as_posix(), 'cores/1.90.2-r1-arm')
                self.assertEqual((self.ks / 'tailscale/previous').readlink().as_posix(), 'cores/1.80.0-r1-arm')
                self.assertEqual(sorted(p.name for p in (self.ks / 'tailscale/cores').iterdir()), ['.candidate-77', '1.80.0-r1-arm', '1.90.2-r1-arm'])
                self.assertTrue((self.ks / 'tailscale/available.json').exists())
                self.assertFalse((self.mock / 'lifecycle').exists())
                # The registration stays, with the version put back.
                self.assertEqual(self.read('config.json'), dict(before, softcenter_module_tailscaleks_version='3.6.0'))

    def pkg_restore(self):
        """Put the universal package back for a new subtest."""
        shutil.rmtree(self.pkg.parent); self.pkg.parent.mkdir()
        shutil.copytree(ROOT / 'plugin', self.pkg)
        (self.pkg / 'version').write_text(PLUGIN_VERSION + '\n')
        (self.pkg / '.valid').write_text('hnd\nqca\nipq32\nipq64\nmtk\n')
        (self.pkg / 'scripts/tailscale_lib.sh').write_text(LIBRARY)
        manifest = {'valid': True}; versions = self.read('versions.json')
        for arch in ('arm', 'arm64'):
            target = self.pkg / 'payload' / arch
            target.mkdir(parents=True)
            core = binary(arch)
            (target / 'tailscale.combined').write_bytes(core); (target / 'tailscale.combined').chmod(0o755)
            shutil.copyfile(self.mock / 'mock-command', target / 'tsks-helper'); (target / 'tsks-helper').chmod(0o755)
            desc = descriptor(core, arch)
            (target / 'descriptor.json').write_text(json.dumps(desc))
            manifest[arch] = desc; versions[desc['binary_sha256']] = desc['version']
        (self.pkg / 'release.json').write_text(json.dumps(manifest))
        self.write('versions.json', versions)
        self.checksums()

    def test_switching_a_stopped_plugin_replaces_every_core_without_starting_it(self):
        self.switch_fixture()
        state = (self.ks / 'configs/tailscale/tailscaled.state').read_text()
        result = self.install()
        # Only the firmware tools the installer has always used.
        self.assertNotIn('not found', result.stderr)
        cores = self.ks / 'tailscale/cores'
        self.assertEqual([p.name for p in cores.iterdir()], ['1.102.4-r1-arm64'])
        self.assertEqual((self.ks / 'tailscale/current').readlink().as_posix(), 'cores/1.102.4-r1-arm64')
        for name in ('previous', 'available.json', 'available.signed.json'):
            self.assertFalse(os.path.lexists(self.ks / 'tailscale' / name), name)
        self.assertIn('已删除 2 个 32 位核心，改用安装包附带的 64 位核心 1.102.4（r1）；启用插件后生效。', result.stdout)
        self.assertEqual((self.ks / 'configs/tailscale/tailscaled.state').read_text(), state)
        self.assertEqual(self.read('config.json')['tailscale_accept_routes'], '0')
        # The bundled core ran before anything was deleted.
        calls = self.calls('tsks-helper')
        self.assertLess(calls.index(['version', str(self.pkg / 'payload/arm64/tailscale.combined')]),
                        calls.index(['atomic-link', 'cores/1.102.4-r1-arm64', str(self.ks / 'tailscale/current')]))

    def test_switching_back_to_the_32_bit_package(self):
        self.write('machine.json', 'aarch64')
        self.installed_core('1.90.2-r1-arm64', 'arm64')
        (self.ks / 'tailscale/current').symlink_to('cores/1.90.2-r1-arm64')
        self.hnd_package()
        result = self.install()
        self.assertEqual([p.name for p in (self.ks / 'tailscale/cores').iterdir()], ['1.102.4-r1-arm'])
        self.assertIn('已删除 1 个 64 位核心，改用安装包附带的 32 位核心', result.stdout)

    def test_an_unrunnable_bundled_core_stops_a_switch_before_deleting(self):
        self.switch_fixture()
        self.write('versions.json', {})
        result = self.install(False)
        self.assertIn('核心无法执行或读取版本超时', result.stderr)
        self.assertEqual((self.ks / 'tailscale/current').readlink().as_posix(), 'cores/1.90.2-r1-arm')
        self.assertTrue((self.ks / 'tailscale/cores/1.80.0-r1-arm').is_dir())

    def test_a_failure_after_switching_leaves_no_core_and_keeps_the_registration(self):
        self.switch_fixture(); self.registered()
        (self.mock / 'fail-move').touch()
        result = self.install(False)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(os.path.lexists(self.ks / 'tailscale/current'))
        self.assertEqual(list((self.ks / 'tailscale/cores').iterdir()), [])
        self.assertEqual((self.ks / 'scripts/tailscale_config').read_text(), 'old tailscale_config')
        config = self.read('config.json')
        self.assertEqual(config['softcenter_module_tailscaleks_install'], '1')
        self.assertEqual(config['softcenter_module_tailscaleks_version'], '3.6.0')

    @unittest.skipIf(os.geteuid() == 0, 'root deletes from a read-only directory')
    def test_an_interrupted_deletion_leaves_no_pointer_and_a_new_install_succeeds(self):
        self.switch_fixture()
        locked = self.ks / 'tailscale/cores/1.80.0-r1-arm/locked'
        locked.mkdir(); (locked / 'file').write_text('x'); locked.chmod(0o500)
        try:
            result = self.install(False)
            self.assertIn('无法删除已安装的核心', result.stderr)
            # The pointers went first, so nothing points at a deleted core.
            for name in ('current', 'previous'):
                self.assertFalse(os.path.lexists(self.ks / 'tailscale' / name), name)
        finally:
            locked.chmod(0o700)
        # The retry finds cores nothing points at and removes them too.
        result = self.install()
        self.assertEqual((self.ks / 'tailscale/current').readlink().as_posix(), 'cores/1.102.4-r1-arm64')
        self.assertEqual([p.name for p in (self.ks / 'tailscale/cores').iterdir()], ['1.102.4-r1-arm64'])
        self.assertIn('已删除 2 个没有使用的旧核心。', result.stdout)

    def test_a_core_whose_metadata_disagrees_is_never_switched(self):
        # The directory says 64-bit, the descriptor 32-bit.
        self.write('machine.json', 'aarch64')
        self.installed_core('1.90.2-r1-arm64', 'arm64')
        target = self.ks / 'tailscale/cores/1.90.2-r1-arm64'
        mislabelled = json.loads((target / 'descriptor.json').read_text()); mislabelled['arch'] = 'arm'
        (target / 'descriptor.json').write_text(json.dumps(mislabelled))
        (self.ks / 'tailscale/current').symlink_to('cores/1.90.2-r1-arm64')
        result = self.install(False)
        self.assertIn('核心目录与描述中的架构不一致', result.stderr)
        self.assertTrue((target / 'tailscale.combined').is_file())
        # The descriptor and directory say 32-bit, the program is 64-bit.
        shutil.rmtree(self.ks); self.ks.mkdir(); self.write('config.json', {})
        core = binary('arm64', b'mislabelled')
        target = self.ks / 'tailscale/cores/1.90.2-r1-arm'
        target.mkdir(parents=True)
        (target / 'tailscale.combined').write_bytes(core)
        (target / 'descriptor.json').write_text(json.dumps(descriptor(core, 'arm', '1.90.2', 'r1')))
        (self.ks / 'tailscale/current').symlink_to('cores/1.90.2-r1-arm')
        self.hnd64_package()
        result = self.install(False)
        self.assertIn('核心 ELF 格式或架构不匹配', result.stderr)
        self.assertTrue((target / 'tailscale.combined').is_file())

    def test_a_registration_that_cannot_be_put_back_is_reported(self):
        self.installed(); self.registered()
        self.write('space.json', 4096)
        (self.mock / 'fail-dbus-set').write_text('softcenter_module_tailscaleks_version')
        result = self.install(False)
        self.assertEqual(result.returncode, 2)
        self.assertIn('软件中心的版本登记未能补回', result.stderr)
        # Without a recorded version there is nothing to put back.
        (self.mock / 'fail-dbus-set').unlink()
        config = self.read('config.json'); del config['tailscale_version']; self.write('config.json', config)
        result = self.install(False)
        self.assertEqual(result.returncode, 2)
        self.assertIn('软件中心的版本登记未能补回', result.stderr)

    def test_a_switch_stops_when_the_enable_setting_cannot_be_read(self):
        self.switch_fixture()
        (self.mock / 'fail-dbus-get').write_text('tailscale_enable')
        result = self.install(False)
        self.assertIn('无法读取插件设置，没有做任何改动', result.stderr)
        self.assertEqual((self.ks / 'tailscale/current').readlink().as_posix(), 'cores/1.90.2-r1-arm')
        self.assertTrue((self.ks / 'tailscale/cores/1.80.0-r1-arm').is_dir())
        self.assertFalse((self.mock / 'lifecycle').exists())

    def test_failed_upgrades_keep_the_software_center_registration(self):
        # Refused before any change.
        self.installed(); self.registered(); before = self.read('config.json')
        self.write('space.json', 4096)
        result = self.install(False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.read('config.json'), dict(before, softcenter_module_tailscaleks_version='3.6.0'))
        # Restored after a late failure.
        self.write('space.json', 1048576)
        self.write('config.json', before)
        (self.mock / 'fail-start').touch()
        result = self.install(False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.read('config.json'), dict(before, softcenter_module_tailscaleks_version='3.6.0'))

    def test_a_failed_fresh_install_leaves_no_registration(self):
        self.write('space.json', 4096)
        result = self.install(False)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.registration(), {})

    def test_port_default_is_written_for_fresh_installs_and_upgrades_and_kept_when_set(self):
        defaults = {'tailscale_port': '22893', 'tailscale_proxy_compat': '1', 'tailscale_relay_enable': '0', 'tailscale_relay_port': '22913'}
        self.install()
        self.assertEqual({key: self.read('config.json')[key] for key in defaults}, defaults)
        shutil.rmtree(self.ks); self.ks.mkdir(); self.write('config.json', {})
        self.installed(); self.install()
        self.assertEqual({key: self.read('config.json')[key] for key in defaults}, defaults)
        chosen = {'tailscale_port': '41641', 'tailscale_proxy_compat': '0', 'tailscale_relay_enable': '1', 'tailscale_relay_port': '30001'}
        self.write('config.json', dict(self.read('config.json'), **chosen))
        self.install()
        self.assertEqual({key: self.read('config.json')[key] for key in chosen}, chosen)

    def test_license_is_installed_and_scripts_need_no_command_builtin(self):
        (self.pkg / 'res/LICENSE-tailscale.txt').write_text('license notice')
        self.checksums(); self.install()
        self.assertEqual((self.ks / 'res/LICENSE-tailscale.txt').read_text(), 'license notice')
        self.assertNotIn('command -v', (self.pkg / 'install.sh').read_text())
        self.assertNotIn('command -v', (self.pkg / 'uninstall.sh').read_text())

    def test_variables_before_non_ascii_text_are_braced(self):
        # In a UTF-8 locale some shells take the first byte of a following
        # multibyte character as part of the name and drop it.
        import re
        scripts = [ROOT / 'plugin/install.sh', ROOT / 'plugin/uninstall.sh', *sorted((ROOT / 'plugin/scripts').iterdir()), *sorted((ROOT / 'plugin/init.d').iterdir())]
        for path in scripts:
            for number, line in enumerate(path.read_bytes().splitlines(), 1):
                self.assertIsNone(re.search(rb'\$[A-Za-z_][A-Za-z0-9_]*[\x80-\xff]', line), f'{path.name}:{number}')

    def test_uninstall_preserves_identity_preferences_and_unrelated_files(self):
        self.installed(); self.install()
        unrelated = self.ks / 'scripts/tailscale_custom_user_note'; unrelated.write_text('keep')
        self.write('config.json', dict(self.read('config.json'), tailscale_app_connector='1'))
        result = subprocess.run([SHELL, str(self.ks / 'scripts/uninstall_tailscaleks.sh')], env=self.env, text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.ks / 'configs/tailscale/tailscaled.state').read_text(), 'preserved-identity')
        self.assertEqual(self.read('config.json')['tailscale_accept_routes'], '0')
        self.assertNotIn('tailscale_version', self.read('config.json'))
        # Installed again, the connector works as before.
        self.assertEqual(self.read('config.json')['tailscale_app_connector'], '1')
        self.assertTrue(unrelated.exists())
        self.assertFalse((self.ks / 'bin/tsks-helper').exists())
        self.assertFalse((self.ks / 'tailscale/cores').exists())
        self.assertEqual(self.registration(), {})
        for rel in self.NEW_FILES:
            self.assertFalse((self.ks / rel).exists(), rel)
        # Every script the package ships is gone; only the user's own remains.
        self.assertEqual([path.name for path in (self.ks / 'scripts').iterdir()], ['tailscale_custom_user_note'])

    def test_uninstall_preserves_pending_recovery_and_installed_files(self):
        self.installed(); self.install()
        journal = self.ks / 'tailscale/update.txn'
        journal.write_text('{"phase":"switched"}')
        result = subprocess.run([SHELL, str(self.ks / 'scripts/uninstall_tailscaleks.sh')], env=self.env, text=True, capture_output=True, timeout=20)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(journal.exists())
        self.assertTrue((self.ks / 'bin/tsks-helper').exists())
        self.assertEqual((self.ks / 'configs/tailscale/tailscaled.state').read_text(), 'preserved-identity')


if __name__ == '__main__':
    unittest.main()
