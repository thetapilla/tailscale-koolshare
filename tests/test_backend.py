"""Isolated backend regression tests. No router or host service access.

Every command with a router side effect is replaced in PATH; all writable roots
are TemporaryDirectory children. Set TSKS_TEST_SHELL to an ash-compatible shell
to run the identical suite on Linux/BusyBox in CI.
"""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHELL = os.environ.get("TSKS_TEST_SHELL", "/bin/sh")
FIRMWARE_TOOLS = ("awk", "cat", "chmod", "cp", "date", "df", "grep", "ln", "ls", "mkdir",
                  "mv", "readlink", "rm", "sleep", "tail", "tr", "uname", "wc", "which")

def routes_wire(value):
    return "b64." + base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


MOCK = r'''#!/usr/bin/env python3
import fcntl,json,os,shlex,sys
from pathlib import Path
root=Path(os.environ['MOCK_ROOT']); name=Path(sys.argv[0]).name; args=sys.argv[1:]
def read(n, default):
    try:return json.loads((root/n).read_text())
    except FileNotFoundError:return default
def write(n,data):(root/n).write_text(json.dumps(data))
with (root/'calls.jsonl').open('a') as f:f.write(json.dumps([name,args])+'\n')
if name=='dbus':
    data=read('config.json',{})
    if args[0]=='get':print(data.get(args[1],''))
    elif args[0]=='set':
        key,value=args[1].split('=',1)
        if os.environ.get('REQUIRE_CONFIG_LOCK')=='1':
            with open(Path(os.environ['TSKS_RUN'])/'operation.lock','a') as lock:
                try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:pass
                else:sys.exit(90)
        if os.environ.get('DBUS_FAIL_ONCE_KEY')==key and not (root/'dbus-failed').exists():
            (root/'dbus-failed').touch();sys.exit(1)
        data[key]=value;write('config.json',data)
    elif args[0]=='remove':
        if os.environ.get('REQUIRE_CONFIG_LOCK')=='1':
            with open(Path(os.environ['TSKS_RUN'])/'operation.lock','a') as lock:
                try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:pass
                else:sys.exit(90)
        data.pop(args[1],None);write('config.json',data)
elif name=='nvram':print(read('nvram.json',{}).get(args[1],''))
elif name=='flock':
    try:fcntl.flock(int(args[-1]),fcntl.LOCK_UN if '-u' in args else fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:sys.exit(1)
    if '-u' not in args and os.environ.get('PUBLISH_JOB_ON_LOCK'):
        dest=Path(os.environ['TSKS_WEB']);dest.mkdir(exist_ok=True)
        (dest/'tailscale3_999.json').write_text(os.environ['PUBLISH_JOB_ON_LOCK'])
elif name=='curl':
    if '--data-binary' in args or '-d' in args:
        option='--data-binary' if '--data-binary' in args else '-d'
        body=args[args.index(option)+1]
        # The real software-center daemon inserts the callback bytes verbatim
        # between quotes. Parsing twice is the browser's actual wire contract.
        envelope='{"result": "'+body+'"}'
        (root/'reply-envelope.json').write_text(envelope)
        (root/'reply.json').write_text(json.loads(envelope)['result'])
    else:
        code=read('https.json',0)
        if code==0:print('200')
        sys.exit(code)
elif name=='tsks-helper':
    if args[0]=='quote':print(json.dumps(args[1],ensure_ascii=False))
    elif args[0] in ('routes','routes-wire'):
        if args[0]=='routes-wire':
            import base64,re
            wire=args[1]
            try:
                if not wire.startswith('b64.') or re.fullmatch('[A-Za-z0-9_-]*',wire[4:]) is None:raise ValueError()
                decoded=base64.b64decode(wire[4:]+'='*(-len(wire[4:])%4),altchars=b'-_',validate=True)
                if base64.urlsafe_b64encode(decoded).decode().rstrip('=')!=wire[4:]:raise ValueError()
                args[1]=decoded.decode()
            except (ValueError,UnicodeError):
                print('1\t(encoded)\t无效的网段传输编码',file=sys.stderr);sys.exit(1)
        # The Go suite owns CIDR parsing. These explicit fixtures exercise the
        # shell's protocol, ordering, rollback and error escaping only.
        fixtures={'':'', '192.168.50.0/24':'192.168.50.0/24',
                  '192.168.60.0/24':'192.168.60.0/24', '119.188.240.179/32':'119.188.240.179/32',
                  '2001:db8::/64':'2001:db8::/64', '2001:0DB8:0:0::/64':'2001:db8::/64'}
        fixtures.update(read('route-fixtures.json',{}))
        values=args[1].split(',')
        if all(value in fixtures for value in values):
            print(','.join(dict.fromkeys(fixtures[value] for value in values)))
        else:
            errors=read('route-errors.json',{})
            error=errors.get(args[1])
            if error is None:
                index=next(i for i,value in enumerate(values,1) if value not in fixtures)
                entry=json.dumps(values[index-1],ensure_ascii=False)[1:-1] or '(empty)'
                error=str(index)+'\t'+entry+'\t无效的 CIDR 网段'
            print(error,file=sys.stderr);sys.exit(1)
    elif args[0]=='routes-plan':
        if read('routes-plan-exit.json',0):sys.exit(1)
        print(read('routes-plan.json','set\t'+args[2]))
    elif args[0]=='appc-prime':
        if read('appc-prime-exit.json',0):sys.exit(1)
        print(json.dumps(read('appc-prime.json',{'assigned':2,'primed':2,'learned':1,'wildcards':0,'denied':False})))
    elif args[0]=='fifo':os.mkfifo(args[1],0o600)
    elif args[0]=='temp':
        import tempfile
        path=Path(args[1])
        if not path.name.endswith('XXXXXX'):sys.exit(1)
        fd,name=tempfile.mkstemp(prefix=path.name[:-6],dir=path.parent)
        os.close(fd);print(name)
    elif args[0]=='json-get':
        try:
            val=json.loads(Path(args[1]).read_text())
            for part in args[2].split('.'):val=val[int(part)] if isinstance(val,list) else val[part]
            print(val if isinstance(val,str) else json.dumps(val,separators=(',',':')))
        except (FileNotFoundError,KeyError,IndexError,ValueError,TypeError):sys.exit(1)
    elif args[0]=='status':
        queue=read('status-queue.json',[])
        if queue:value=queue.pop(0);write('status-queue.json',queue)
        else:value=read('status.json',{})
        if value is None:sys.exit(1)
        print(json.dumps(value))
    elif args[0]=='connect':
        result=read('connect_exit.json',0)
        if result==0:
            value=read('status.json',{});value['want_running']=True;write('status.json',value)
            print(json.dumps({'ok':True,'want_running_set':True,'login_requested':value.get('backend_state')=='NeedsLogin'}))
        sys.exit(result)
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
    elif args[0]=='version':print('1.102.4')
    elif args[0]=='udp-free':
        if args[1] in read('udp-error.json',[]):sys.exit(1)
        # A list holds ports taken in both families; a map names the families.
        busy=read('udp-busy.json',{})
        if isinstance(busy,list):busy={port:'ipv4 ipv6' for port in busy}
        print('busy '+busy[args[1]] if args[1] in busy else 'free')
    elif args[0]=='log':
        if read('log_exit.json',0):sys.exit(1)
        with open(args[1],'a') as dest:
            for line in sys.stdin:dest.write(line);dest.flush()
elif name in ('tailscale','tailscaled'):
    if name=='tailscale' and (any(arg in ('up','login','update') for arg in args) or any(arg.startswith('--reset') for arg in args)):
        (root/'forbidden-cli').write_text(json.dumps(args));sys.exit(99)
    if name=='tailscaled' and os.environ.get('MOCK_DAEMON')=='1':
        import time
        proc=Path(os.environ['TSKS_PROC'])/str(os.getpid());proc.mkdir(parents=True)
        (proc/'cmdline').write_bytes((sys.argv[0]+'\0'+'\0'.join(args)).encode())
        print('mock daemon started',flush=True)
        while True:time.sleep(1)
    if name=='tailscale':
        print(read('cli_output.json',''),end='')
        if read('cli_exit.json',0)==0 and 'set' in args:
            for arg in args:
                if arg.startswith('--advertise-connector='):
                    value=read('status.json',{})
                    value.setdefault('app_connector',{})['advertise']=arg.endswith('=true')
                    write('status.json',value)
    sys.exit(read('cli_exit.json',0))
elif name=='cru':pass
elif name=='logger':pass
elif name in ('iptables','ip6tables','iptables-save','ip6tables-save'):
    table='filter'
    mode=read('iptables-wait.json','legacy')
    if args==['--help']:
        if mode=='help-failed':sys.exit(1)
        print('iptables: -C, --check chain rule')
        if mode=='wait':print('  -w, --wait  Wait for the xtables lock')
        elif mode=='seconds':print('  --wait -w [seconds]  Wait for the xtables lock')
        sys.exit(0)
    if any(arg.startswith('-w') or arg.startswith('--wait') for arg in args):
        if mode=='legacy':sys.exit(2)
        if args[0]!='-w':sys.exit(2)
        del args[0]
        if args and args[0].isdigit():
            if mode!='seconds':sys.exit(2)
            del args[0]
    if '-t' in args:i=args.index('-t');table=args[i+1];del args[i:i+2]
    if name=='ip6tables' and table=='nat' and read('nat6-missing.json',False):
        print("ip6tables: can't initialize ip6tables table `nat'",file=sys.stderr);sys.exit(3)
    if name=='ip6tables' and table=='nat' and read('nat6-busy.json',0)>0:
        write('nat6-busy.json',read('nat6-busy.json',0)-1)
        print('Another app is currently holding the xtables lock.',file=sys.stderr);sys.exit(4)
    db=read('firewall.json',{})
    family=name.split('-')[0]; key=family+':'+table
    chains=db.setdefault(key,{c:[] for c in ['INPUT','OUTPUT','FORWARD','PREROUTING','POSTROUTING']})
    if name.endswith('-save'):
        print('*'+table)
        for chain,rules in chains.items():
            for rule in rules:print('-A '+chain+' '+' '.join(rule))
        print('COMMIT');sys.exit(0)
    if args[:1]==['-S'] and len(args)<=2:
        if read('iptables-list-exit.json',0):sys.exit(4)
        if len(args)==2 and args[1] not in chains:sys.exit(1)
        for chain,rules in chains.items():
            if len(args)==2 and chain!=args[1]:continue
            for rule in rules:print('-A '+chain+' '+' '.join(rule))
        # The daemon's rules are not created through this fixture. They exist
        # unless a test clears them the way a firmware rebuild would.
        if name=='iptables' and table in read('daemon-hooks.json',['filter','nat']):
            for chain,target in {'filter':[('INPUT','ts-input'),('FORWARD','ts-forward')],'nat':[('POSTROUTING','ts-postrouting')]}[table]:
                print('-A '+chain+' -j '+target)
        sys.exit(0)
    op,chain=args[:2];rule=args[2:]
    if read('iptables-fail-once.json','')=='DNAT' and '-j' in rule and rule[rule.index('-j')+1]=='DNAT' and not (root/'iptables-failed').exists():
        (root/'iptables-failed').touch();sys.exit(1)
    if op=='-N':
        if chain in chains:sys.exit(1)
        chains[chain]=[]
    elif chain not in chains:sys.exit(1)
    elif op=='-F':chains[chain]=[]
    elif op=='-X':del chains[chain]
    elif op=='-C':sys.exit(0 if rule in chains[chain] else 1)
    elif op=='-A':chains[chain].append(rule)
    elif op=='-I':chains[chain].insert(int(rule[0])-1,rule[1:])
    elif op=='-D':
        if rule not in chains[chain]:sys.exit(1)
        # Another program may restore a deleted rule at once.
        if read('ipt-restored.json','')!=key+':'+chain:chains[chain].remove(rule)
    else:raise RuntimeError(args)
    write('firewall.json',db)
elif name=='ip':
    family='-4'
    while args and args[0] in ('-4','-6'):family=args.pop(0)
    if args[:2]==['-o','addr']:
        if len(args)!=7 or args[2:4]!=['show','dev'] or args[5:]!=['scope','global']:raise RuntimeError(args)
        if read('lan6-fail.json',False):sys.exit(1)
        for i,entry in enumerate(read('lan6.json',{}).get(args[4],[])):
            print(str(i+2)+': '+args[4]+'    inet6 '+entry+' scope global dynamic \\       valid_lft 86400sec preferred_lft 14400sec')
    elif args[:1]==['rule']:
        # Rules are kept as the words given to "ip rule add".
        rules=read('ip-rules.json',{'-4':[],'-6':[]});rest=args[2:]
        def fields(words):
            out={};i=0
            while i<len(words):
                if words[i]=='nop':out['action']='nop';i+=1
                elif words[i] in ('pref','from','to','fwmark','iif','oif','lookup','goto'):out[words[i]]=words[i+1];i+=2
                else:raise RuntimeError(words)
            if 'goto' in out:out['action']='goto'
            out.setdefault('action','lookup')
            return out
        if family in read('ip-rule-unsupported.json',[]):
            # A kernel without policy routing for this family.
            print('RTNETLINK answers: Address family not supported by protocol',file=sys.stderr)
            if args[1]=='show':print('Dump terminated',file=sys.stderr)
            sys.exit(2)
        if args[1]=='show':
            if family in read('ip-rule-show-fail.json',[]):sys.exit(2)
            once=read('ip-rule-show-fail-once.json',[])
            if family in once:once.remove(family);write('ip-rule-show-fail-once.json',once);sys.exit(2)
            # Another program removes a rule just before a listing.
            drop=read('ip-rule-drop.json',None)
            if drop and drop['family']==family:
                if drop['skip']:drop['skip']-=1;write('ip-rule-drop.json',drop)
                else:
                    rules[family].remove(next(rule for rule in rules[family] if fields(rule)['pref']==drop['pref']))
                    write('ip-rules.json',rules);(root/'ip-rule-drop.json').unlink()
            # iproute2 order: from, to, fwmark, iif, oif, lookup, then the action.
            for rule in sorted(rules[family],key=lambda words:int(fields(words)['pref'])):
                f=fields(rule);line=f['pref']+':\tfrom '+f.get('from','all')
                for key in ('to','fwmark','iif','oif','lookup'):
                    if key in f:line+=' '+key+' '+(f[key] if key!='lookup' else read('rt-tables.json',{}).get(f[key],f[key]))
                if f['action']=='goto':
                    line+=' goto '+f['goto']
                    if not any(fields(other)['pref']==f['goto'] for other in rules[family]):line+=' [unresolved]'
                elif f['action']=='nop':line+=' nop'
                print(line)
            sys.exit(0)
        if args[1]=='add':
            fail=read('ip-rule-fail.json','')
            once=read('ip-rule-fail-once.json','')
            if once and once in rest:
                (root/'ip-rule-fail-once.json').unlink();sys.exit(2)
            if fail and fail in rest:sys.exit(2)
            # iproute2 adds with NLM_F_EXCL. Like the kernel's rule_exists, the
            # check compares source and destination only when the new rule has
            # them, and never the goto target.
            want=fields(rest)
            def exists(have):
                if any(have.get(key)!=want.get(key) for key in ('pref','action','lookup','iif','oif','fwmark')):return False
                return all(have.get(key)==want[key] for key in ('from','to') if key in want)
            if any(exists(fields(rule)) for rule in rules[family]):
                print('RTNETLINK answers: File exists',file=sys.stderr);sys.exit(2)
            rules[family].append(rest)
        elif args[1]=='del':
            # Like the kernel's rule_find: every given selector must match; an
            # action is compared only when given, the goto target never.
            want=fields(rest)
            def matches(rule):
                have=fields(rule)
                if ('nop' in rest or 'goto' in rest) and have['action']!=want['action']:return False
                return all(have.get(key)==want[key] for key in ('pref','from','to','fwmark','iif','oif','lookup') if key in want)
            match=next((rule for rule in rules[family] if matches(rule)),None)
            if match is None:sys.exit(2)
            rules[family].remove(match)
        else:raise RuntimeError(args)
        write('ip-rules.json',rules)
    else:raise RuntimeError(args)
else:raise RuntimeError(name)
'''


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="tsks-backend-")
        self.base = Path(self.temp.name)
        self.ks = self.base / "koolshare"
        self.run = self.base / "run"
        self.web = self.base / "web"
        self.mock = self.base / "mock"
        self.mock.mkdir()
        self.utilities = self.base / "utilities"
        self.utilities.mkdir()
        busybox = os.environ.get("TSKS_TEST_BUSYBOX")
        for name in FIRMWARE_TOOLS:
            target = busybox or shutil.which(name)
            if not target:
                raise RuntimeError("Test host lacks fixture utility: " + name)
            (self.utilities / name).symlink_to(target)
        (self.ks / "bin").mkdir(parents=True)
        (self.ks / "tailscale/current").mkdir(parents=True)
        shutil.copytree(ROOT / "plugin/scripts", self.ks / "scripts")
        self.command = self.mock / "mock-command"
        self.command.write_text(MOCK.replace("#!/usr/bin/env python3", "#!" + sys.executable + " -S"))
        self.command.chmod(0o755)
        for name in ("dbus", "nvram", "flock", "curl", "cru", "iptables", "ip6tables", "iptables-save", "ip6tables-save", "ip"):
            (self.mock / name).symlink_to(self.command)
        (self.ks / "bin/tsks-helper").symlink_to(self.command)
        for name in ("tailscale", "tailscaled"):
            (self.ks / "tailscale/current" / name).symlink_to(self.command)
        self.env = dict(os.environ, TSKS_ROOT=str(self.ks), TSKS_RUN=str(self.run),
                        TSKS_WEB=str(self.web), TSKS_SYSFS=str(self.base / "sys"),
                        TSKS_PROC=str(self.base / "proc"), MOCK_ROOT=str(self.mock),
                        PATH=os.pathsep.join((str(self.mock), str(self.utilities))))
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "1"})
        self.write("nvram.json", {"lan_ifname": "br0", "lan_ipaddr": "192.168.50.1",
                                  "lan_netmask": "255.255.255.0", "wan_primary": "0",
                                  "wan0_state_t": "2", "wan0_link": "1"})
        self.status = dict(ok=True, version="1.102.4", backend_state="Running", online=True,
                           health_codes=[], health_messages=[], auth_url="", ips=["100.64.2.3", "fd7a:115c:a1e0::123"],
                           want_running=True, logged_out=False, sync_enabled=True, monitoring_available=True,
                           node_id="node-original", have_node_key=True,
                           app_connector={"advertise": False, "tags": [], "assigned_domains": [], "wildcards": 0, "learned": {}, "error": ""})
        self.write("status.json", self.status)
        self.shell(":")

    def tearDown(self):
        forbidden = self.mock / "forbidden-cli"
        self.assertFalse(forbidden.exists(), "forbidden preference-resetting CLI invocation: " + (forbidden.read_text() if forbidden.exists() else ""))
        self.temp.cleanup()

    def write(self, name, value):
        (self.mock / name).write_text(json.dumps(value))

    def read(self, name):
        return json.loads((self.mock / name).read_text())

    def calls(self, name=None):
        path = self.mock / "calls.jsonl"
        data = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [args for command, args in data if name is None or command == name]

    def shell(self, code, check=True):
        source = '. "$TSKS_ROOT/scripts/tailscale_lib.sh"; ts_init || exit; ' + code
        result = subprocess.run([SHELL, "-c", source], env=self.env, text=True, capture_output=True, timeout=40)
        if check and result.returncode:
            self.fail(f"shell failed ({result.returncode}): {code}\n{result.stdout}\n{result.stderr}")
        return result

    def entry(self, name, *args, check=True):
        result = subprocess.run([SHELL, str(self.ks / "scripts" / name), *args], env=self.env,
                                text=True, capture_output=True, timeout=40)
        if check and result.returncode:
            self.fail(f"{name} failed: {result.stderr}\n{result.stdout}")
        return result

    def tick(self, now, alive=True):
        return self.shell(f"ts_now() {{ echo {now}; }}; ts_pid_alive() {{ return {0 if alive else 1}; }}; "
                          'ts_restart() { echo recovery >>"$RUN/recoveries"; }; ts_lock; ts_watchdog_run')

    def recoveries(self):
        path = self.run / "recoveries"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def rule_changes(self):
        return [args for args in self.calls("iptables") if "-S" not in args and args != ["--help"]]

    def events(self):
        path = self.run / "events.log"
        return path.read_text() if path.exists() else ""

    def test_bool_validation_never_evaluates_configuration(self):
        payload = "$(touch " + str(self.base / "pwned") + ")"
        self.write("config.json", {"tailscale_enable": payload})
        self.assertNotEqual(self.shell("ts_config_read", check=False).returncode, 0)
        self.assertFalse((self.base / "pwned").exists())
        self.assertEqual(self.calls("dbus")[-1], ["get", "tailscale_enable"])

    def test_busy_nat_event_is_replayed_without_restart_for_unchanged_address(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        self.tick(20000)
        self.assertTrue((self.run / "firewall-status.json").exists())
        before = len(self.rule_changes())
        result = self.shell('ts_lock() { return 1; }; ID=501; ts_mutation start_nat', check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.run / "nat-pending").exists())
        self.tick(20060)
        self.assertGreater(len(self.rule_changes()), before)
        self.assertFalse((self.run / "nat-pending").exists())
        after = len(self.rule_changes())
        self.tick(20120)
        self.assertEqual(len(self.rule_changes()), after)
        self.assertEqual(self.recoveries(), 0)

    def test_lan_cidr_masks_are_validated(self):
        self.assertEqual(self.shell('ts_lan; echo "$LAN_CIDR"').stdout.strip(), "192.168.50.0/24")
        values = self.read("nvram.json")
        for mask in ("255.0.255.0", "0.0.0.0", "255.255.999.0", "255.255.255.0;id"):
            values["lan_netmask"] = mask
            self.write("nvram.json", values)
            self.assertNotEqual(self.shell("ts_lan", check=False).returncode, 0)

    def test_firmware_fixture_excludes_missing_applet_dependencies(self):
        for name in ("od", "mkfifo", "mktemp", "timeout", "sha256sum"):
            self.assertNotEqual(self.shell("which " + name, check=False).returncode, 0)

    def test_firewall_legacy_commands_are_bounded_without_wait_option(self):
        self.shell("ts_firewall_apply; ts_firewall_apply")
        for family in ("iptables", "ip6tables"):
            calls = self.calls(family)
            self.assertEqual(calls.count(["--help"]), 1)
            self.assertFalse(any("-w" in args for args in calls))
        firewall_calls = [args for args in self.calls("tsks-helper") if args[0] == "timeout" and args[2].startswith(("iptables", "ip6tables"))]
        self.assertTrue(firewall_calls)
        for args in firewall_calls:
            self.assertEqual(args[1], "3" if args[-1] == "--help" else "5")

    def test_firewall_wait_option_is_advertised_and_bounded(self):
        for mode in ("wait", "seconds"):
            with self.subTest(mode=mode):
                self.write("iptables-wait.json", mode)
                (self.mock / "calls.jsonl").unlink(missing_ok=True)
                self.shell("ts_firewall_apply")
                for family in ("iptables", "ip6tables"):
                    calls = [args for args in self.calls(family) if args != ["--help"]]
                    self.assertTrue(calls)
                    self.assertTrue(all(args[0] == "-w" and args[1] != "2" for args in calls))

    def test_firewall_failed_help_probe_does_not_guess_options_or_mutate(self):
        self.write("iptables-wait.json", "help-failed")
        self.assertNotEqual(self.shell("ts_chain iptables filter INPUT TSKS_INPUT", check=False).returncode, 0)
        self.assertEqual(self.calls("iptables"), [["--help"]])
        self.assertFalse((self.mock / "firewall.json").exists())

    def test_firewall_idempotence_scoping_and_fullcone_preservation(self):
        foreign = ["-m", "comment", "--comment", "tailscale_rule", "-j", "FULLCONENAT"]
        legacy = ["-m", "comment", "--comment", "tailscale_rule", "-j", "MASQUERADE"]
        unrelated = ["-m", "comment", "--comment", "different_tag", "-j", "MASQUERADE"]
        self.write("firewall.json", {"iptables:nat": {"INPUT": [], "OUTPUT": [], "FORWARD": [],
                   "PREROUTING": [], "POSTROUTING": [foreign, legacy, unrelated]}})
        self.write("config.json", {"tailscale_enable": "1", "tailscale_ipv4_enable": "0"})
        self.shell("ts_firewall_apply; ts_firewall_apply")
        fw = self.read("firewall.json")
        self.assertIn(foreign, fw["iptables:nat"]["POSTROUTING"])
        self.assertIn(unrelated, fw["iptables:nat"]["POSTROUTING"])
        self.assertNotIn(legacy, fw["iptables:nat"]["POSTROUTING"])
        self.assertEqual(fw["iptables:filter"]["INPUT"], [["-j", "TSKS_INPUT"]])
        self.assertEqual(fw["iptables:filter"]["TSKS_INPUT"], [["-p", "udp", "--dport", "22893", "-j", "DROP"]])
        self.assertEqual(fw["ip6tables:filter"]["TSKS_INPUT"], [])
        self.assertEqual(fw["iptables:nat"]["TSKS_POSTROUTING"], [["-s", "192.168.50.0/24", "-o", "tailscale0", "-j", "MASQUERADE"]])
        self.assertEqual(fw["iptables:nat"]["TSKS_PREROUTING"], [["-i", "tailscale0", "-d", "100.64.2.3/32", "-j", "DNAT", "--to-destination", "192.168.50.1"]])
        self.shell("ts_firewall_remove; ts_firewall_remove")
        self.assertEqual(self.read("firewall.json")["iptables:nat"]["POSTROUTING"], [foreign, unrelated])

    def test_nat_event_only_reapplies_firewall(self):
        # Not even a daemon whose own rules the rebuild removed is restarted here.
        self.write("daemon-hooks.json", [])
        self.entry("tailscale_config", "start_nat")
        self.assertEqual(self.calls("tailscale"), [])
        self.assertEqual(self.calls("tailscaled"), [])
        self.assertEqual(self.calls("cru"), [])

    def test_fullcone_postrouting_hook_stays_ahead_of_plugin_fallback(self):
        hook = ["-j", "FCONE_POST"]
        fullcone_rules = [["-o", "eth0", "-j", "FULLCONENAT"]]
        self.write("firewall.json", {"iptables:nat": {"INPUT": [], "OUTPUT": [], "FORWARD": [],
                   "PREROUTING": [], "POSTROUTING": [["-j", "TSKS_POSTROUTING"], hook],
                   "FCONE_POST": fullcone_rules, "TSKS_POSTROUTING": [["-j", "MASQUERADE"]]}})
        self.shell("ts_firewall_apply; ts_firewall_apply")
        table = self.read("firewall.json")["iptables:nat"]
        self.assertEqual(table["POSTROUTING"], [hook, ["-j", "TSKS_POSTROUTING"]])
        self.assertEqual(table["FCONE_POST"], fullcone_rules)
        self.assertIn("MASQUERADE", table["TSKS_POSTROUTING"][0])

    def test_address_maintenance_after_auth_and_address_change_without_watchdog(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        self.write("status.json", dict(self.status, backend_state="NeedsLogin", ips=[]))
        self.shell("ts_config_read; ts_cron; ts_firewall_apply")
        self.assertTrue(any(args[0] == "a" for args in self.calls("cru")))
        self.assertEqual(self.read("firewall.json")["iptables:nat"]["TSKS_PREROUTING"], [])
        self.write("status.json", self.status)
        self.tick(20000)
        rule = self.read("firewall.json")["iptables:nat"]["TSKS_PREROUTING"][0]
        self.assertIn("100.64.2.3/32", rule)
        count = len(self.rule_changes())
        self.tick(20060)
        self.assertEqual(len(self.rule_changes()), count)
        self.write("status.json", dict(self.status, ips=["100.64.2.9"]))
        self.tick(20120)
        rules = self.read("firewall.json")["iptables:nat"]["TSKS_PREROUTING"]
        self.assertEqual(len(rules), 1)
        self.assertIn("100.64.2.9/32", rules[0])
        count = len(self.rule_changes())
        self.tick(20180)
        self.assertEqual(len(self.rule_changes()), count)
        self.assertEqual(len([args for args in self.calls("tsks-helper") if args[0] == "status"]), 5)
        self.assertEqual(self.recoveries(), 0)
        self.assertEqual(self.calls("tailscaled"), [])
        self.assertEqual(self.calls("tailscale"), [])

    def test_failed_address_refresh_retries_same_address_without_restart(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        self.write("status.json", dict(self.status, backend_state="NeedsLogin", ips=[]))
        self.shell("ts_firewall_apply")
        self.write("status.json", self.status)
        self.write("iptables-fail-once.json", "DNAT")
        self.tick(20000)
        self.assertFalse((self.run / "firewall-status.json").exists())
        self.assertEqual(self.read("firewall.json")["iptables:nat"]["TSKS_PREROUTING"], [])
        self.tick(20060)
        self.assertEqual(json.loads((self.run / "firewall-status.json").read_text())["ips"], self.status["ips"])
        self.assertIn("100.64.2.3/32", self.read("firewall.json")["iptables:nat"]["TSKS_PREROUTING"][0])
        count = len(self.rule_changes())
        self.tick(20120)
        self.assertEqual(len(self.rule_changes()), count)
        self.assertEqual(self.recoveries(), 0)

    def firmware_rebuild(self, *tables):
        """Replace whole tables, as the firmware's iptables-restore does."""
        db = self.read("firewall.json")
        for table in tables:
            for family in ("iptables", "ip6tables"):
                if family + ":" + table in db:
                    db[family + ":" + table] = {chain: [] for chain in ("INPUT", "OUTPUT", "FORWARD", "PREROUTING", "POSTROUTING")}
        self.write("firewall.json", db)

    def test_tick_reapplies_plugin_rules_cleared_after_the_nat_event(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        self.tick(20000)
        applied = self.read("firewall.json")
        self.assertIn(["-j", "TSKS_FORWARD"], applied["iptables:filter"]["FORWARD"])
        for step, table in enumerate(("filter", "nat"), 1):
            with self.subTest(table=table):
                # The firmware replaced this table after its NAT event had
                # already been handled, and no further event follows.
                self.firmware_rebuild(table)
                self.tick(20000 + 60 * step)
                self.assertEqual(self.read("firewall.json"), applied)
                count = len(self.rule_changes())
                self.tick(20030 + 60 * step)
                self.assertEqual(len(self.rule_changes()), count)
        self.assertEqual(self.events().count("插件防火墙规则已被固件重建清除"), 2)
        self.assertEqual(self.recoveries(), 0)

    def test_tick_reapplies_cleared_plugin_rules_before_any_address_exists(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        self.write("status.json", dict(self.status, backend_state="NeedsLogin", ips=[]))
        self.shell("ts_firewall_apply")
        applied = self.read("firewall.json")
        self.firmware_rebuild("filter")
        self.tick(20000)
        self.assertEqual(self.read("firewall.json"), applied)
        self.assertEqual(self.recoveries(), 0)

    def test_unreadable_rule_listing_is_never_treated_as_missing_rules(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        self.tick(20000)
        self.firmware_rebuild("filter", "nat")
        self.write("daemon-hooks.json", [])
        self.write("iptables-list-exit.json", 1)
        cleared = self.read("firewall.json")
        self.tick(20060)
        self.assertEqual(self.read("firewall.json"), cleared)
        self.assertEqual(self.recoveries(), 0)
        self.write("iptables-list-exit.json", 0)
        self.tick(20120)
        self.assertEqual(self.recoveries(), 1)

    def test_lost_daemon_rules_restart_the_service_within_bounds(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        self.tick(20000)
        self.assertEqual(self.recoveries(), 0)
        # A rebuilt nat table alone removes one of the daemon's three hooks.
        self.write("daemon-hooks.json", ["filter"])
        changes = len(self.rule_changes())
        self.tick(20060)
        self.assertEqual(self.recoveries(), 1)
        self.assertIn("Tailscale 自身的规则已丢失", self.events())
        # The restart owns rule application; the stale sample is not reused.
        self.assertEqual(len(self.rule_changes()), changes)
        # Rule repair is maintenance: it spends no automatic-recovery budget.
        self.assertFalse((self.ks / "configs/tailscale/watchdog-ledger").exists())
        self.write("daemon-hooks.json", [])
        self.tick(20120)
        self.tick(20180)
        self.assertEqual(self.recoveries(), 3)
        self.tick(20240)
        self.tick(20300)
        self.assertEqual(self.recoveries(), 3)
        self.assertEqual(self.events().count("已停止自动修复"), 1)
        # Seeing the rules again proves the daemon can install them.
        self.write("daemon-hooks.json", ["filter", "nat"])
        self.tick(20360)
        self.assertFalse((self.run / "netfilter-repairs").exists())
        self.write("daemon-hooks.json", ["nat"])
        self.tick(20420)
        self.assertEqual(self.recoveries(), 4)

    def test_daemon_rules_are_repaired_only_when_a_restart_can_restore_them(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "1"})
        self.write("daemon-hooks.json", [])
        # Before it has a network map the daemon has not installed any rule.
        for state in ("Starting", "NeedsLogin", "NeedsMachineAuth", "Stopped", "NoState"):
            with self.subTest(state=state):
                self.write("status.json", dict(self.status, backend_state=state))
                self.tick(20000)
                self.assertEqual(self.recoveries(), 0)
        self.write("status.json", self.status)
        nvram = self.read("nvram.json")
        for delta in ({"wan0_state_t": "4"}, {"wan0_link": "0"}):
            with self.subTest(delta=delta):
                self.write("nvram.json", dict(nvram, **delta))
                self.tick(20060)
                self.assertEqual(self.recoveries(), 0)
        self.write("nvram.json", nvram)
        self.tick(20120)
        self.assertEqual(self.recoveries(), 1)

    def test_nat_event_leaves_lost_daemon_rules_to_the_minute_task(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        nat = 'ts_restart() { echo "$1" >>"$RUN/recoveries"; }; ID=; ts_mutation start_nat'
        # The rebuild that raised the event removed the daemon's rules, and the
        # firmware raises several events while one rebuild is still under way.
        self.write("daemon-hooks.json", [])
        for _ in range(4):
            self.shell(nat)
        self.assertEqual(self.recoveries(), 0)
        self.assertIn(["-j", "TSKS_FORWARD"], self.read("firewall.json")["iptables:filter"]["FORWARD"])
        self.tick(20000)
        self.assertEqual(self.recoveries(), 1)

    def test_nat_event_and_lifecycle_request_renew_the_rule_repairs(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        self.write("daemon-hooks.json", [])
        for step in range(5):
            self.tick(20000 + 60 * step)
        self.assertEqual(self.recoveries(), 3)
        self.assertEqual(self.events().count("已停止自动修复"), 1)
        # A further rebuild explains a further loss of the rules.
        self.shell('ID=; ts_mutation start_nat')
        self.tick(20300)
        self.assertEqual(self.recoveries(), 4)
        self.tick(20360)
        self.tick(20420)
        self.tick(20480)
        self.assertEqual(self.recoveries(), 6)
        self.shell('ts_start() { :; }; ID=; ts_mutation start')
        self.tick(20540)
        self.assertEqual(self.recoveries(), 7)
        # A NAT event that found the lock busy renews them when it is replayed.
        self.tick(20600)
        self.tick(20660)
        self.tick(20720)
        self.assertEqual(self.recoveries(), 9)
        self.shell('ts_lock() { return 1; }; ID=; ts_mutation start_nat', check=False)
        self.tick(20780)
        self.assertEqual(self.recoveries(), 9)
        self.assertFalse((self.run / "nat-pending").exists())
        self.tick(20840)
        self.assertEqual(self.recoveries(), 10)
        # The marker is spent: it does not renew the repairs a second time.
        for step in range(4):
            self.tick(20900 + 60 * step)
        self.assertEqual(self.recoveries(), 12)

    def test_rule_repair_that_cannot_be_recorded_is_not_attempted(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        self.write("daemon-hooks.json", [])
        # Without a record of the attempts nothing would ever reach the limit.
        (self.run / "netfilter-repairs").mkdir(parents=True)
        for step in range(5):
            self.tick(20000 + 60 * step)
        self.assertEqual(self.recoveries(), 0)
        self.assertNotIn("正在重启服务以恢复", self.events())
        # The plugin's own rules are still maintained.
        self.assertIn(["-j", "TSKS_FORWARD"], self.read("firewall.json")["iptables:filter"]["FORWARD"])
        (self.run / "netfilter-repairs").rmdir()
        self.tick(20300)
        self.assertEqual(self.recoveries(), 1)

    def test_firmware_lifecycle_request_waits_for_a_busy_lock(self):
        hold = '. "$TSKS_ROOT/scripts/tailscale_lib.sh"; ts_init; ts_lock; echo locked; read done'
        start = '. "$TSKS_ROOT/scripts/tailscale_lib.sh"; ts_init; ts_start() { : >"$RUN/started"; }; ID=; ts_mutation start'
        holder = subprocess.Popen([SHELL, "-c", hold], env=self.env, text=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        waiter = None
        try:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            # A page shows "busy" and lets the user retry.
            result = self.entry("tailscale_config", "88", "start", check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "busy"})
            # Nothing retries the firmware's WAN event, so it must not be dropped.
            def lock_attempts():
                # Every call is logged before it runs; skip a line still being written.
                lines = (self.mock / "calls.jsonl").read_text().splitlines(keepends=True)
                return sum(line.endswith("\n") and json.loads(line)[0] == "flock" for line in lines)
            before = lock_attempts()
            waiter = subprocess.Popen([SHELL, "-c", start], env=self.env, text=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            # A second attempt means the first one found the lock busy and the
            # waiter slept, however long the shell took to start.
            deadline = time.monotonic() + 20
            while lock_attempts() < before + 2:
                self.assertIsNone(waiter.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.05)
            self.assertIsNone(waiter.poll())
            self.assertFalse((self.run / "started").exists())
            holder.communicate("done\n", timeout=5)
            self.assertEqual(waiter.wait(timeout=20), 0)
        finally:
            if holder.poll() is None:
                holder.communicate("done\n", timeout=5)
            if waiter is not None:
                if waiter.poll() is None:
                    waiter.kill()
                waiter.communicate()
        self.assertTrue((self.run / "started").exists())
        self.assertRegex(self.events(), r"start 请求等待其他操作 [1-9][0-9]* 秒后开始执行")

    def test_firmware_lifecycle_failures_reach_the_firmware_log(self):
        (self.mock / "logger").symlink_to(self.command)
        result = self.shell('ts_lock() { return 1; }; sleep() { :; }; ts_start() { : >"$RUN/started"; }; ID=; ts_mutation start', check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {"accepted": False, "error": "busy"})
        self.assertFalse((self.run / "started").exists())
        self.assertEqual(self.calls("logger"), [["-t", "tailscale-plugin", "start 未执行：等待其他操作超过 120 秒"]])
        self.shell('ts_start() { return 1; }; ID=; ts_mutation start', check=False)
        self.assertEqual(self.calls("logger")[-1], ["-t", "tailscale-plugin", f"start 失败；原因见 {self.run}/events.log"])
        count = len(self.calls("logger"))
        # A page shows its own task result; a busy NAT event is replayed later.
        self.shell('ts_start() { return 1; }; ID=77; ts_mutation start', check=False)
        self.shell('ts_lock() { return 1; }; ID=; ts_mutation start_nat', check=False)
        self.assertEqual(len(self.calls("logger")), count)
        self.assertTrue((self.run / "nat-pending").exists())
        # A core transaction that cannot be recovered stops a request before it starts.
        (self.run / "started").unlink(missing_ok=True)
        (self.ks / "tailscale/update.txn").write_text("not a journal\n")
        start = 'ts_start() { : >"$RUN/started"; }; ID=; ts_mutation start'
        self.assertNotEqual(self.shell(start, check=False).returncode, 0)
        self.assertEqual(self.calls("logger")[-1], ["-t", "tailscale-plugin", "start 失败：上次核心操作尚未恢复"])
        (self.ks / "scripts/tailscale_core_lib.sh").unlink()
        self.assertNotEqual(self.shell(start, check=False).returncode, 0)
        self.assertEqual(self.calls("logger")[-1], ["-t", "tailscale-plugin", "start 失败：核心恢复组件不可用"])
        self.assertFalse((self.run / "started").exists())
        self.assertEqual(len(self.calls("logger")), count + 2)

    def test_existing_identity_and_preferences_are_retained_on_start(self):
        state = self.ks / "configs/tailscale/tailscaled.state"
        state.write_bytes(b"secret-persisted-identity\x00prefs")
        self.shell("ts_pid_alive() { return 0; }; ts_start")
        self.assertEqual(state.read_bytes(), b"secret-persisted-identity\x00prefs")
        args = self.calls("tailscale")[0]
        self.assertIn("--netfilter-mode=on", args)
        self.assertIn("--auto-update=false", args)
        self.assertIn("--update-check=false", args)
        self.assertIn("--accept-dns=false", args)
        self.assertFalse(any("--reset" in a for a in args))
        self.assertEqual(self.calls("tailscaled"), [])
        self.assertIn("* * * * *", self.calls("cru")[-1][-1])

    def test_existing_daemon_start_refreshes_wan_grace_but_nat_does_not(self):
        (self.run / "started-at").write_text("10000")
        self.shell("ts_now() { echo 20000; }; ts_pid_alive() { return 0; }; ts_start")
        self.assertEqual((self.run / "started-at").read_text().strip(), "20000")
        self.entry("tailscale_config", "start_nat")
        self.assertEqual((self.run / "started-at").read_text().strip(), "20000")
        self.assertEqual(self.calls("tailscaled"), [])

    def test_start_applies_managed_preferences_once_before_connect(self):
        for startup in ("manual", "automatic"):
            for have_key in (None, False, True):
                with self.subTest(startup=startup, have_key=have_key):
                    (self.mock / "calls.jsonl").unlink(missing_ok=True)
                    self.write("status.json", dict(self.status, have_node_key=have_key, want_running=False,
                                                   backend_state="NeedsLogin", logged_out=True))
                    self.write("config.json", {"tailscale_enable": "1", "tailscale_exit_node": "1"})
                    # A nonempty state file is not evidence of a logged-in identity.
                    (self.ks / "configs/tailscale/tailscaled.state").write_text("{}")
                    self.shell("ts_pid_alive() { return 0; }; ts_start " + startup)
                    calls = self.calls("tailscale")
                    self.assertEqual(len(calls), 1)
                    args = calls[0]
                    self.assertEqual(args[1], "set")
                    for flag in ("--auto-update=false", "--update-check=false", "--advertise-exit-node=true", "--advertise-connector=false"):
                        self.assertIn(flag, args)
                    self.assertIn("--accept-dns=false", args)
                    sequence = [json.loads(line) for line in (self.mock / "calls.jsonl").read_text().splitlines()]
                    connect = [i for i, (name, argv) in enumerate(sequence) if name == "tsks-helper" and argv[0] == "connect"]
                    self.assertEqual(len(connect), 1 if startup == "manual" else 0)
                    if connect:
                        set_index = next(i for i, (name, argv) in enumerate(sequence) if name == "tailscale")
                        self.assertLess(set_index, connect[0])
                        self.assertEqual(sequence[connect[0]][1], ["connect", str(self.run / "tailscaled.sock")])

    def test_daemon_only_restore_never_edits_preferences_or_connects(self):
        state = self.ks / "configs/tailscale/tailscaled.state"
        identity = b'{"CorpDNS":true,"WantRunning":false,"PrivateNodeKey":"fixture-identity"}'
        state.write_bytes(identity)
        for backend in ("Running", "Stopped", "NeedsLogin", "NoState"):
            with self.subTest(backend=backend):
                self.write("status.json", dict(self.status, backend_state=backend, want_running=False))
                self.shell("ts_pid_alive() { return 0; }; ts_daemon_start; ts_config_read; ts_cron; ts_firewall_apply")
                self.assertEqual(state.read_bytes(), identity)
                self.assertEqual(self.calls("tailscale"), [])
                self.assertFalse(any(args[0] == "connect" for args in self.calls("tsks-helper")))
        self.assertFalse(any(args[0] != "get" for args in self.calls("dbus")))
        self.assertTrue(self.calls("cru"))
        self.assertTrue(self.calls("iptables"))

    def test_dns_setting_is_applied_for_new_and_existing_identities(self):
        for have_key in (False, True):
            for setting in ("0", "1"):
                with self.subTest(have_key=have_key, setting=setting):
                    (self.mock / "calls.jsonl").unlink(missing_ok=True)
                    self.write("status.json", dict(self.status, have_node_key=have_key))
                    self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_dns": setting})
                    self.shell("ts_pid_alive() { return 0; }; ts_start automatic")
                    calls = self.calls("tailscale")
                    self.assertEqual(len(calls), 1)
                    self.assertIn("--accept-dns=" + ("true" if setting == "1" else "false"), calls[0])
                    self.assertIn("--auto-update=false", calls[0])
                    self.assertIn("--update-check=false", calls[0])
                    self.assertFalse(any(args[0] == "connect" for args in self.calls("tsks-helper")))

    def test_advertised_routes_merge_lan_and_custom_without_duplicates(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_custom_routes_enable": "1",
            "tailscale_custom_routes": "119.188.240.179/32,192.168.50.0/24,2001:0DB8:0:0::/64,119.188.240.179/32"})
        self.shell("ts_pid_alive() { return 0; }; ts_start")
        self.assertIn("--advertise-routes=192.168.50.0/24,119.188.240.179/32,2001:db8::/64", self.calls("tailscale")[0])
        log = (self.run / "events.log").read_text()
        self.assertIn("已宣告 3 条网段", log)
        self.assertNotIn("2001:0DB8:0:0::/64", log)
        self.assertIn("请在管理控制台批准", log)

    def test_custom_route_limit_allows_lan_as_additional_route(self):
        routes = [f"192.168.{60 + i}.0/24" for i in range(32)]
        self.write("route-fixtures.json", {value: value for value in routes})
        self.write("config.json", {"tailscale_enable": "1", "tailscale_custom_routes_enable": "1",
                                  "tailscale_custom_routes": ",".join(routes)})
        self.shell("ts_pid_alive() { return 0; }; ts_start")
        self.assertIn("--advertise-routes=192.168.50.0/24," + ",".join(routes), self.calls("tailscale")[0])
        self.assertIn("已宣告 33 条网段", (self.run / "events.log").read_text())

    def test_custom_routes_work_without_reading_lan_configuration(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_advertise_routes": "0",
            "tailscale_custom_routes_enable": "1", "tailscale_custom_routes": "119.188.240.179/32,2001:db8::/64"})
        self.write("nvram.json", {})
        self.shell("ts_pid_alive() { return 0; }; ts_lan() { return 99; }; ts_start")
        self.assertIn("--advertise-routes=119.188.240.179/32,2001:db8::/64", self.calls("tailscale")[0])

    def test_disabled_custom_routes_are_retained_but_not_advertised(self):
        original = {"tailscale_enable": "1", "tailscale_advertise_routes": "0",
            "tailscale_custom_routes_enable": "0", "tailscale_custom_routes": "119.188.240.179/32", "tailscale_app_connector": "0"}
        self.write("config.json", original)
        self.shell("ts_pid_alive() { return 0; }; ts_start")
        self.assertIn("--advertise-routes=", self.calls("tailscale")[0])
        self.assertEqual(self.read("config.json"), original)

    def test_corrupt_saved_routes_block_start_even_when_disabled(self):
        for value in ("192.168.60.1/24", "119.188.240.179/32\n", "119.188.240.179/32\nother=value"):
            with self.subTest(value=value):
                self.write("config.json", {"tailscale_enable": "1", "tailscale_custom_routes_enable": "0",
                                          "tailscale_custom_routes": value})
                result = self.shell("ts_pid_alive() { return 0; }; ts_start", check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.calls("tailscale"), [])
                self.assertEqual(self.calls("tailscaled"), [])
                self.assertIn("设置值无效", (self.run / "events.log").read_text())

    def test_route_status_is_copied_as_one_structured_object(self):
        routes = {"advertised": ["119.188.240.179/32", "2001:db8::/64"], "primary": ["119.188.240.179/32"]}
        self.write("status.json", dict(self.status, routes=routes))
        result = json.loads(self.shell("ts_status_json").stdout)
        self.assertEqual(result["routes"], routes)
        fields = [args[2] for args in self.calls("tsks-helper") if args[0] == "json-get"]
        self.assertEqual(fields.count("routes"), 1)
        self.assertFalse(any(field.startswith("routes.") for field in fields))
        self.write("status.json", None)
        self.assertEqual(json.loads(self.shell("ts_status_json").stdout)["routes"], {"advertised": [], "primary": []})

    def test_connector_migration_uses_ready_sample_before_any_preference_edit(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                (self.mock / "calls.jsonl").unlink(missing_ok=True)
                self.write("config.json", {"tailscale_enable": "1"})
                self.write("status.json", dict(self.status, app_connector={"advertise": enabled}))
                self.write("routes-plan.json", "keep")
                self.shell("ts_pid_alive() { return 0; }; ts_start")
                self.assertEqual(self.read("config.json")["tailscale_app_connector"], "1" if enabled else "0")
                sequence = [json.loads(line) for line in (self.mock / "calls.jsonl").read_text().splitlines()]
                migration = next(i for i, (name, args) in enumerate(sequence) if name == "dbus" and args[0] == "set")
                edit = next(i for i, (name, args) in enumerate(sequence) if name == "tailscale")
                self.assertLess(migration, edit)
                self.assertIn("--advertise-connector=" + str(enabled).lower(), self.calls("tailscale")[0])
                self.assertFalse(any(args[0] in ("appc-current", "appc-prime") for args in self.calls("tsks-helper")))
                self.assertIn("已沿用核心当前的应用连接器设置：" + ("开启" if enabled else "关闭"),
                              (self.run / "events.log").read_text())

    def test_connector_migration_unknown_or_write_failure_blocks_preferences(self):
        for connector in (None, {}, {"advertise": None}, {"advertise": "invalid"}):
            with self.subTest(connector=connector):
                self.write("status.json", dict(self.status, app_connector=connector))
                result = self.shell("ts_pid_alive() { return 0; }; ts_start", check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("tailscale_app_connector", self.read("config.json"))
                self.assertEqual(self.calls("tailscale"), [])
        self.write("status.json", self.status)
        self.env["DBUS_FAIL_ONCE_KEY"] = "tailscale_app_connector"
        self.assertNotEqual(self.shell("ts_pid_alive() { return 0; }; ts_start", check=False).returncode, 0)
        self.assertEqual(self.calls("tailscale"), [])

    def test_existing_connector_key_is_authoritative_and_not_migrated(self):
        for value in ("0", "1"):
            with self.subTest(value=value):
                (self.mock / "calls.jsonl").unlink(missing_ok=True)
                self.write("config.json", {"tailscale_enable": "1", "tailscale_app_connector": value})
                self.write("status.json", dict(self.status, app_connector={"advertise": value == "1"}))
                self.write("routes-plan.json", "keep")
                self.shell("ts_pid_alive() { return 0; }; ts_start")
                self.assertEqual([args for args in self.calls("dbus") if args[0] != "get"], [])
                self.assertFalse(any(args[0] in ("appc-current", "appc-prime") for args in self.calls("tsks-helper")))
                self.assertIn("--advertise-connector=" + ("true" if value == "1" else "false"), self.calls("tailscale")[0])

    def test_unknown_core_connector_preference_does_not_overwrite_saved_choice(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_app_connector": "1"})
        self.write("status.json", dict(self.status, app_connector={"advertise": None, "error": "prefs_unavailable"}))
        self.assertNotEqual(self.shell("ts_pid_alive() { return 0; }; ts_start", check=False).returncode, 0)
        self.assertEqual(self.read("config.json")["tailscale_app_connector"], "1")
        self.assertEqual(self.calls("tailscale"), [])

    def test_routes_plan_controls_both_route_flags_and_preserves_helper_list(self):
        for plan in ("keep", "set\t", "set\t192.168.50.0/24,203.0.113.7/32,2001:db8::7/128"):
            with self.subTest(plan=plan):
                (self.mock / "calls.jsonl").unlink(missing_ok=True)
                self.write("config.json", {"tailscale_enable": "1", "tailscale_app_connector": "1", "tailscale_exit_node": "1"})
                self.write("status.json", dict(self.status, app_connector={"advertise": True}))
                self.write("routes-plan.json", plan)
                self.shell("ts_pid_alive() { return 0; }; ts_start")
                args = self.calls("tailscale")[0]
                self.assertEqual(len(self.calls("tailscale")), 1)
                route_flags = [a for a in args if a.startswith(("--advertise-exit-node=", "--advertise-routes="))]
                self.assertEqual(route_flags, [] if plan == "keep" else
                                 ["--advertise-exit-node=true", "--advertise-routes=" + plan.split("\t")[1]])
                planner = [a for a in self.calls("tsks-helper") if a[0] == "routes-plan"]
                self.assertEqual(planner, [["routes-plan", str(self.run / "tailscaled.sock"), "192.168.50.0/24", "1", "1"]])
                prime = [a for a in self.calls("tsks-helper") if a[0] == "appc-prime"]
                self.assertEqual(len(prime), 0 if plan == "keep" else 1)

    def test_first_connector_enable_primes_even_without_route_edit(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_app_connector": "1"})
        self.write("routes-plan.json", "keep")
        self.shell("ts_pid_alive() { return 0; }; ts_start")
        self.assertEqual(len([a for a in self.calls("tsks-helper") if a[0] == "appc-prime"]), 1)
        self.assertFalse(any(a.startswith("--advertise-routes=") for a in self.calls("tailscale")[0]))

    def test_disabled_connector_never_primes_and_routes_plan_errors_fail_start(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_app_connector": "0"})
        self.shell("ts_pid_alive() { return 0; }; ts_start")
        self.assertFalse(any(a[0] == "appc-prime" for a in self.calls("tsks-helper")))
        (self.mock / "calls.jsonl").unlink()
        self.write("routes-plan-exit.json", 1)
        self.assertNotEqual(self.shell("ts_pid_alive() { return 0; }; ts_start", check=False).returncode, 0)
        self.assertEqual(self.calls("tailscale"), [])
        self.assertIn("无法读取当前宣告列表，未应用设置", (self.run / "events.log").read_text())
        self.write("routes-plan-exit.json", 0)
        self.write("routes-plan.json", "unexpected")
        self.assertNotEqual(self.shell("ts_pid_alive() { return 0; }; ts_start", check=False).returncode, 0)
        self.assertEqual(self.calls("tailscale"), [])

    def test_connector_prime_failure_is_visible_but_does_not_fail_start(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_app_connector": "1"})
        cases = [({"assigned": 0, "primed": 0, "learned": 0, "wildcards": 0, "denied": False}, "后台未给本机分配应用"),
                 ({"assigned": 2, "primed": 0, "learned": 0, "wildcards": 0, "denied": True}, "本机查询被访问控制拒绝"),
                 ({"assigned": 3, "primed": 1, "learned": 1, "wildcards": 1, "denied": False}, "部分域名尚未完成自查"),
                 ({"assigned": 1, "primed": 0, "learned": 0, "wildcards": 1, "denied": False}, "通配域名需要设备查询后才能学习"),
                 ({"assigned": "bad"}, "无法读取自查结果")]
        for result, message in cases:
            with self.subTest(result=result):
                (self.run / "events.log").unlink(missing_ok=True)
                self.write("appc-prime.json", result)
                self.shell("ts_pid_alive() { return 0; }; ts_start")
                self.assertIn(message, (self.run / "events.log").read_text())
                self.assertEqual(list(self.run.glob("appc-prime.*")), [])
        self.write("appc-prime-exit.json", 1)
        self.shell("ts_pid_alive() { return 0; }; ts_start")
        self.assertIn("自查暂未完成", (self.run / "events.log").read_text())

    def test_connector_status_is_passed_as_one_object_without_more_api_reads(self):
        appc = {"advertise": True, "tags": ["tag:connector"], "assigned_domains": ["example.com"],
                "learned": {"example.com": ["203.0.113.7"]}, "wildcards": 0, "error": ""}
        self.write("status.json", dict(self.status, app_connector=appc))
        result = json.loads(self.shell("ts_status_json").stdout)
        self.assertEqual(result["app_connector"], appc)
        fields = [a[2] for a in self.calls("tsks-helper") if a[0] == "json-get"]
        self.assertEqual(fields.count("app_connector"), 1)
        self.assertFalse(any(a[0] in ("appc-current", "appc-prime", "routes-plan") for a in self.calls("tsks-helper")))
        self.write("status.json", None)
        unknown = json.loads(self.shell("ts_status_json").stdout)["app_connector"]
        self.assertIsNone(unknown["advertise"])
        self.assertTrue(unknown["error"])

    def test_running_manual_start_does_not_connect(self):
        self.shell("ts_pid_alive() { return 0; }; ts_start manual")
        self.assertEqual(len(self.calls("tailscale")), 1)
        self.assertFalse(any(args[0] == "connect" for args in self.calls("tsks-helper")))

    def test_json_scalar_fast_path_preserves_escaping_and_unicode(self):
        for value in ("", "1.104.1", "r2", "legacy", "Running", "https://example.invalid/a-b:c",
                      '"', "\\", "line\nnext", "\t\r\b\x01", "中文", "\u2028", "<script>&", "[]{}!"):
            with self.subTest(value=value):
                self.env["TSKS_QUOTE_VALUE"] = value
                self.assertEqual(json.loads(self.shell('ts_quote "$TSKS_QUOTE_VALUE"').stdout), value)
        self.env.pop("TSKS_QUOTE_VALUE", None)

    def test_offline_nostate_requires_healthy_persisted_connection_intent(self):
        status = dict(self.status, backend_state="NoState", node_id="", online=None,
                      monitoring_available=False, health_available=True)
        self.write("status.json", status)
        self.shell("ts_pid_alive() { return 0; }; ts_start automatic")
        self.assertIn("等待控制面同步", (self.run / "events.log").read_text())
        self.assertFalse(any(args[0] == "connect" for args in self.calls("tsks-helper")))
        for delta in ({"have_node_key": False}, {"want_running": False}, {"logged_out": True},
                      {"health_available": False}, {"health_available": None},
                      {"health_codes": ["state-store-health"]}):
            with self.subTest(delta=delta):
                self.write("status.json", dict(status, **delta))
                result = self.shell("ts_pid_alive() { return 0; }; ts_start automatic", check=False)
                self.assertNotEqual(result.returncode, 0)

    def test_connection_failure_is_reported_and_not_swallowed(self):
        self.write("status.json", dict(self.status, backend_state="NeedsLogin", want_running=False, have_node_key=None))
        self.write("connect_exit.json", 1)
        result = self.shell("ts_pid_alive() { return 0; }; ts_start manual", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("无法发起连接或登录", (self.run / "events.log").read_text())
        self.assertEqual(len(self.calls("tailscale")), 1)
        self.assertEqual(self.calls("iptables"), [])

    def test_daemon_logger_lifecycle_and_children_release_lock(self):
        self.env["MOCK_DAEMON"] = "1"
        try:
            self.shell("ts_lock; ts_start; ts_unlock")
            self.shell("ts_pid_alive; ts_lock; ts_unlock")
            self.assertIn("mock daemon started", (self.run / "daemon.log").read_text())
            self.assertEqual(self.calls("tailscaled")[0], ["--state=" + str(self.ks / "configs/tailscale/tailscaled.state"),
                                                         "--socket=" + str(self.run / "tailscaled.sock"), "--port=22893"])
            self.assertTrue((self.run / "logger.pid").exists())
            self.assertEqual((self.run / "daemon.pipe").stat().st_mode & 0o777, 0o600)
            self.assertIn(["fifo", str(self.run / "daemon.pipe")], self.calls("tsks-helper"))
            pid = (self.run / "tailscaled.pid").read_text()
            (self.run / "tailscaled.pid").unlink()
            self.shell("ts_lock; ts_start; ts_unlock")
            self.assertEqual((self.run / "tailscaled.pid").read_text(), pid)
            self.assertEqual(len(self.calls("tailscaled")), 1)
            self.shell("ts_lock; ts_stop; ts_unlock")
            self.assertFalse((self.run / "daemon.pipe").exists())
            self.assertFalse((self.run / "tailscaled.pid").exists())
        finally:
            pidfile = self.run / "tailscaled.pid"
            if pidfile.exists():
                try:os.kill(int(pidfile.read_text()), 15)
                except ProcessLookupError:pass

    def test_bad_pid_record_does_not_signal_unrelated_process(self):
        (self.run / "tailscaled.pid").write_text(str(os.getpid()))
        proc = self.base / "proc" / str(os.getpid())
        proc.mkdir(parents=True)
        (proc / "cmdline").write_bytes(b"python\0unrelated-process\0")
        self.assertNotEqual(self.shell("ts_pid_alive", check=False).returncode, 0)
        self.shell("ts_stop")

    def test_watchdog_grace_three_failures_and_persistent_budget(self):
        (self.run / "started-at").write_text("10000")
        self.write("status.json", None)
        self.tick(10179, alive=False)
        self.assertFalse((self.run / "watchdog-state").exists())
        for now in (10200, 10260):
            self.tick(now, alive=False)
        self.assertEqual(self.recoveries(), 0)
        self.tick(10320, alive=False)
        self.assertEqual(self.recoveries(), 1)
        ledger = self.ks / "configs/tailscale/watchdog-ledger"
        self.assertEqual(ledger.read_text(), "10320\n")
        stamp = ledger.stat().st_mtime_ns
        for now in (10380, 10440, 10500, 10600):
            self.tick(now, alive=False)
        self.assertEqual(self.recoveries(), 1)
        self.assertEqual(ledger.stat().st_mtime_ns, stamp)
        self.tick(12120, alive=False)
        self.assertEqual(self.recoveries(), 2)
        # A new shell process and deleted RAM counters do not reset the budget.
        (self.run / "watchdog-state").unlink()
        for now in (20000, 20060, 20120):
            self.tick(now, alive=False)
        self.assertEqual(self.recoveries(), 2)
        for now in (97000, 97060, 97120):
            self.tick(now, alive=False)
        self.assertEqual(self.recoveries(), 3)

    def test_watchdog_auth_manual_off_and_disabled_exemptions(self):
        (self.run / "started-at").write_text("10000")
        cases = [dict(backend_state="NeedsLogin"), dict(backend_state="NeedsMachineAuth"),
                 dict(backend_state="Stopped"), dict(want_running=False), dict(logged_out=True),
                 dict(sync_enabled=False)]
        for update in cases:
            self.write("status.json", dict(self.status, **update))
            for now in (20000, 20100, 20200):
                self.tick(now, alive=False)
        self.assertEqual(self.recoveries(), 0)
        self.write("status.json", None)
        (self.run / "manual-stop").touch()
        for now in (21000, 21100, 21200):
            self.tick(now, alive=False)
        self.assertEqual(self.recoveries(), 0)
        (self.run / "manual-stop").unlink()
        self.write("config.json", {"tailscale_enable": "0", "tailscale_watchdog_enable": "1"})
        for now in (22000, 22100, 22200):
            self.tick(now, alive=False)
        self.assertEqual(self.recoveries(), 0)

    def assert_automatic_restart_preserves_intent(self, update, manual_start=False):
        saved = dict(self.status, ips=[], **update)
        state = self.ks / "configs/tailscale/tailscaled.state"
        state.write_text("persisted-identity-and-connection-preferences")
        (self.run / "started-at").write_text("10000")
        self.write("status.json", saved)
        self.tick(20000, alive=True)
        self.write("status.json", None)
        self.tick(20060, alive=False)
        self.tick(20120, alive=False)
        # Both pre-recovery probes observe the missing service. The new daemon
        # then exposes the same persisted preference and lifecycle state.
        self.write("status.json", saved)
        self.write("status-queue.json", [None, None, saved])
        self.env["MOCK_DAEMON"] = "1"
        try:
            self.shell("ts_now() { echo 20180; }; ts_lock; ts_watchdog_run; ts_unlock")
            self.assertEqual(len(self.calls("tailscaled")), 1)
            self.assertFalse(any(args[0] == "connect" for args in self.calls("tsks-helper")))
            self.assertEqual(state.read_text(), "persisted-identity-and-connection-preferences")
            self.assertEqual((state.parent / "watchdog-ledger").read_text(), "20180\n")
            if manual_start:
                self.shell("ts_lock; ts_start; ts_unlock")
                self.assertTrue(any(args[0] == "connect" for args in self.calls("tsks-helper")))
                self.assertEqual(len(self.calls("tailscaled")), 1)
        finally:
            self.shell("ts_lock; ts_stop; ts_unlock")

    def test_automatic_restart_preserves_cli_down_after_process_loss(self):
        self.assert_automatic_restart_preserves_intent(dict(backend_state="Stopped", want_running=False), manual_start=True)

    def test_automatic_restart_preserves_logout_after_process_loss(self):
        self.assert_automatic_restart_preserves_intent(dict(backend_state="NeedsLogin", want_running=False, logged_out=True))

    def test_automatic_restart_preserves_waiting_login_after_process_loss(self):
        self.assert_automatic_restart_preserves_intent(dict(backend_state="NeedsLogin", want_running=True))

    def test_automatic_restart_resumes_wanted_service_without_up(self):
        self.assert_automatic_restart_preserves_intent(dict(backend_state="Running", want_running=True))

    def test_watchdog_control_timeout_requires_continuity_and_https(self):
        (self.run / "started-at").write_text("10000")
        self.write("status.json", dict(self.status, online=False))
        self.tick(20000)
        self.tick(20599)
        self.assertEqual(self.recoveries(), 0)
        self.write("https.json", 60)
        self.tick(20600)
        self.assertEqual(self.recoveries(), 0)
        self.write("https.json", 0)
        self.tick(20660)
        self.assertEqual(self.recoveries(), 1)
        self.write("status.json", self.status)
        self.tick(24000)
        self.write("status.json", dict(self.status, health_codes=["mapresponse-timeout"]))
        self.tick(24100)
        self.tick(24699)
        self.assertEqual(self.recoveries(), 1)
        self.tick(24700)
        self.assertEqual(self.recoveries(), 2)

    def test_watchdog_clock_rollback_fails_closed(self):
        (self.run / "started-at").write_text("10000")
        (self.ks / "configs/tailscale/watchdog-ledger").write_text("25000\n")
        self.write("status.json", None)
        for now in (20000, 20100, 20200):
            self.tick(now, alive=False)
        self.assertEqual(self.recoveries(), 0)

    def test_watchdog_monitoring_unavailable_never_guesses_control_state(self):
        (self.run / "started-at").write_text("10000")
        self.write("status.json", dict(self.status, monitoring_available=False, online=False))
        for now in (20000, 20600, 22000):
            self.tick(now)
        self.assertEqual(self.recoveries(), 0)
        self.assertEqual(self.calls("curl"), [])

    def test_status_interfaces_and_http_response_json(self):
        self.write("status.json", dict(self.status, health_messages=['safe "quoted" message\nnext line']))
        (self.ks / "tailscale/current/descriptor.json").write_text('{"version":"1.102.4"}')
        (self.ks / "tailscale/available.json").write_text('{"version":"1.104.0"}')
        status = json.loads(self.entry("tailscale_fettle").stdout)
        self.assertEqual(status["core"], {"installed": "1.102.4", "installed_build": "", "available": "", "available_build": "", "update_available": False, "previous": "", "previous_build": "", "can_rollback": False, "can_cleanup": False, "keep_previous": True, "arch": ""})
        self.assertEqual(status["health_messages"], ['safe "quoted" message\nnext line'])
        self.entry("tailscale_fettle", "123456789012345")
        self.assertEqual(self.read("reply.json")["plugin_version"], (ROOT / "VERSION").read_text().strip())
        statistics = self.base / "sys/class/net/tailscale0/statistics"
        statistics.mkdir(parents=True)
        (statistics / "rx_bytes").write_text("12000000000000")
        (statistics / "tx_bytes").write_text("999")
        net = json.loads(self.entry("tailscale_tsnets").stdout)
        self.assertEqual(len(net["interfaces"]), 2)
        self.assertEqual(net["interfaces"][0]["ip"], "100.64.2.3")
        self.assertEqual(net["interfaces"][0]["rx"], 12000000000000)

    def test_core_update_status_uses_exact_validated_target(self):
        data = self.ks / "tailscale"
        shutil.rmtree(data / "current")
        current = data / "cores/1.104.1-r1-arm"
        current.mkdir(parents=True)
        (current / "descriptor.json").write_text(json.dumps(dict(version="1.104.1", build="r1", arch="arm")))
        (data / "current").symlink_to("cores/1.104.1-r1-arm")
        previous = data / "cores/1.102.4-legacy-arm"
        previous.mkdir()
        (previous / "descriptor.json").write_text(json.dumps(dict(version="1.102.4", build="legacy", arch="arm")))
        (previous / "tailscaled").write_text("binary fixture")
        (previous / "tailscaled").chmod(0o755)
        (data / "previous").symlink_to("cores/1.102.4-legacy-arm")
        for build, expected in (("r2", True), ("r1", False)):
            with self.subTest(build=build):
                (data / "available.json").write_text(json.dumps(dict(version="1.104.1", build=build, arch="arm")))
                core = json.loads(self.entry("tailscale_fettle").stdout)["core"]
                self.assertEqual(core, dict(installed="1.104.1", installed_build="r1", available="1.104.1",
                                            available_build=build, update_available=expected,
                                            previous="1.102.4", previous_build="legacy", can_rollback=True,
                                            can_cleanup=True, keep_previous=True, arch="arm"))
        # The retention choice is reported as saved; an unreadable value keeps the old core.
        for saved, expected in (("0", False), ("1", True), ("yes", True)):
            with self.subTest(saved=saved):
                self.write("config.json", {"tailscale_enable": "1", "tailscale_core_keep_previous": saved})
                self.assertIs(json.loads(self.entry("tailscale_fettle").stdout)["core"]["keep_previous"], expected)
        (data / "current").unlink()
        (data / "current").symlink_to("cores/1.102.4-legacy-arm")
        (data / "available.json").write_text(json.dumps(dict(version="1.104.1", build="r2", arch="arm")))
        core = json.loads(self.entry("tailscale_fettle").stdout)["core"]
        self.assertEqual(core["installed_build"], "legacy")
        self.assertTrue(core["update_available"])
        (data / "available.json").unlink()
        core = json.loads(self.entry("tailscale_fettle").stdout)["core"]
        self.assertFalse(core["update_available"])
        self.assertEqual(core["available_build"], "")
        self.assertEqual(core["installed_build"], "legacy")
        for changes in ({"version": "1.104.1/../../outside"}, {"version": "1.104.1\n1.104.2"},
                        {"build": "r2/../outside"}, {"build": "r2\nr3"}, {"arch": "arm64"}, {"arch": "x86"}):
            with self.subTest(invalid=changes):
                descriptor = dict(version="1.104.1", build="r2", arch="arm")
                descriptor.update(changes)
                (data / "available.json").write_text(json.dumps(descriptor))
                core = json.loads(self.entry("tailscale_fettle").stdout)["core"]
                self.assertFalse(core["update_available"])
                self.assertEqual((core["available"], core["available_build"]), ("", ""))
        (data / "available.json").write_text(json.dumps(dict(version="1.104.1", build="r2", arch="arm")))
        for target in (str(current), "cores/../current", "cores/.hidden", "cores/missing"):
            with self.subTest(target=target):
                (data / "current").unlink()
                (data / "current").symlink_to(target)
                core = json.loads(self.entry("tailscale_fettle").stdout)["core"]
                self.assertFalse(core["update_available"])
                self.assertEqual((core["available"], core["available_build"]), ("", ""))

    def test_reply_encodes_the_real_software_center_string_envelope(self):
        values = [
            {"accepted": True, "job_id": "123"},
            {"accepted": False, "error": "busy"},
            {"schema": 1, "interfaces": []},
            {"schema": 1, "id": "123", "state": "failed", "message": '中文 "引号" \\ 路径\r\n下一行\t<&>'},
            {"value": "x" * 8192, "number": 0, "enabled": False, "nullable": None},
        ]
        for value in values:
            with self.subTest(value=repr(value)[:120]):
                self.env["WIRE_PAYLOAD"] = json.dumps(value, ensure_ascii=False)
                self.shell('ID=123; ts_reply "$WIRE_PAYLOAD"')
                envelope = self.read("reply-envelope.json")
                self.assertIsInstance(envelope["result"], str)
                self.assertEqual(json.loads(envelope["result"]), value)
                self.assertEqual(self.read("reply.json"), value)
                self.assertIn("--data-binary", self.calls("curl")[-1])
                self.assertEqual(json.loads(self.shell('ID=; ts_reply "$WIRE_PAYLOAD"').stdout), value)

    def test_missing_job_reports_idle_only_after_acquiring_and_rechecking_lock(self):
        self.entry("tailscale_job", "900", "999")
        self.assertEqual(self.read("reply.json")["operation_busy"], False)
        source = '. "$TSKS_ROOT/scripts/tailscale_lib.sh"; ts_init; ts_lock; echo locked; read done'
        proc = subprocess.Popen([SHELL, "-c", source], env=self.env, text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertEqual(proc.stdout.readline().strip(), "locked")
            self.entry("tailscale_job", "901", "999")
            self.assertEqual(self.read("reply.json")["operation_busy"], True)
        finally:
            proc.communicate("done\n", timeout=5)
        completed = {"schema": 1, "id": "999", "state": "success", "phase": "complete", "message": "完成"}
        self.env["PUBLISH_JOB_ON_LOCK"] = json.dumps(completed)
        self.entry("tailscale_job", "902", "999")
        self.assertEqual(self.read("reply.json"), completed)

    def test_mutation_ack_and_atomic_terminal_job(self):
        self.entry("tailscale_config", "000123", "start_nat")
        self.assertEqual(self.read("reply.json"), {"accepted": True, "job_id": "000123"})
        job = json.loads((self.web / "tailscale3_000123.json").read_text())
        self.assertEqual((job["state"], job["id"]), ("success", "000123"))
        self.assertEqual(list(self.web.glob(".tailscale3*")), [])
        self.assertEqual((self.web / "tailscale3_000123.json").stat().st_mode & 0o777, 0o644)

    def test_connection_details_returns_job_ack_and_bounded_sanitized_log(self):
        self.write("cli_output.json", "100.64.2.3 test-device active\n")
        original = self.read("config.json")
        self.entry("tailscale_status", "000124")
        self.assertEqual(self.read("reply.json"), {"accepted": True, "job_id": "000124"})
        job = json.loads((self.web / "tailscale3_000124.json").read_text())
        self.assertEqual((job["state"], job["id"]), ("success", "000124"))
        self.assertIn("test-device", (self.web / "tailscale3_000124.log").read_text())
        helper_calls = self.calls("tsks-helper")
        self.assertIn(["temp", str(self.run / "status-result.XXXXXX")], helper_calls)
        self.assertIn(["timeout", "15", str(self.ks / "tailscale/current/tailscale"),
                       "--socket=" + str(self.run / "tailscaled.sock"), "status"], helper_calls)
        self.assertIn(["log", str(self.web / "tailscale3_000124.log"), "65536"], helper_calls)
        self.assertEqual(self.read("config.json"), original)
        self.assertEqual(list(self.run.glob("status-result.*")), [])

    def test_connection_details_cli_or_log_failure_is_terminal_failure(self):
        for failure in ("cli_exit.json", "log_exit.json"):
            with self.subTest(failure=failure):
                self.write("cli_exit.json", 0)
                self.write("log_exit.json", 0)
                self.write(failure, 1)
                result = self.entry("tailscale_status", "125", check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.read("reply.json"), {"accepted": True, "job_id": "125"})
                job = json.loads((self.web / "tailscale3_125.json").read_text())
                self.assertEqual(job["state"], "failed")
                self.assertEqual(list(self.run.glob("status-result.*")), [])

    def test_shared_lock_rejects_parallel_mutation(self):
        source = '. "$TSKS_ROOT/scripts/tailscale_lib.sh"; ts_init; ts_lock; echo locked; read done'
        proc = subprocess.Popen([SHELL, "-c", source], env=self.env, text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertEqual(proc.stdout.readline().strip(), "locked")
            result = self.entry("tailscale_config", "88", "start_nat", check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "busy"})
            self.assertFalse((self.web / "tailscale3_88.json").exists())
        finally:
            proc.communicate("done\n", timeout=5)

    def test_logs_are_bounded_and_public_jobs_retained(self):
        self.shell('ts_job_begin 7; i=0; while [ "$i" -lt 100 ]; do ts_job_log "$(printf "%0500d" 0)"; i=$((i+1)); done')
        self.assertLessEqual((self.run / "events.log").stat().st_size, 32768)
        self.assertLessEqual((self.web / "tailscale3_7.log").stat().st_size, 32768)

    def test_seven_bit_snapshot_is_applied_under_lock_in_documented_order(self):
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        self.entry("tailscale_config", "200", "web_submit", "0101010")
        keys = ["tailscale_enable", "tailscale_ipv4_enable", "tailscale_ipv6_enable", "tailscale_advertise_routes",
                "tailscale_accept_routes", "tailscale_exit_node", "tailscale_watchdog_enable"]
        self.assertEqual(self.read("config.json"), dict(zip(keys, "0101010")))
        self.assertEqual(self.read("reply.json"), {"accepted": True, "job_id": "200"})
        self.assertEqual(json.loads((self.web / "tailscale3_200.json").read_text())["state"], "success")

    def test_nine_bit_submission_normalizes_routes_and_writes_under_lock(self):
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        self.entry("tailscale_config", "210", "web_submit", "010101011",
                   routes_wire("119.188.240.179/32,2001:0DB8:0:0::/64,119.188.240.179/32"))
        keys = ["tailscale_enable", "tailscale_ipv4_enable", "tailscale_ipv6_enable", "tailscale_advertise_routes",
                "tailscale_accept_routes", "tailscale_exit_node", "tailscale_watchdog_enable",
                "tailscale_accept_dns", "tailscale_custom_routes_enable"]
        expected = dict(zip(keys, "010101011"))
        expected["tailscale_custom_routes"] = "119.188.240.179/32,2001:db8::/64"
        self.assertEqual(self.read("config.json"), expected)
        self.assertEqual(self.read("reply.json"), {"accepted": True, "job_id": "210"})
        self.assertEqual(json.loads((self.web / "tailscale3_210.json").read_text())["state"], "success")

    def test_ten_bit_submission_writes_connector_and_routes_under_lock(self):
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        self.entry("tailscale_config", "230", "web_submit", "0101010111", routes_wire("119.188.240.179/32"))
        config = self.read("config.json")
        self.assertEqual(config["tailscale_app_connector"], "1")
        self.assertEqual(config["tailscale_custom_routes"], "119.188.240.179/32")
        self.assertEqual(config["tailscale_accept_dns"], "1")
        self.assertEqual(json.loads((self.web / "tailscale3_230.json").read_text())["state"], "success")

    def test_nine_bit_submission_and_failed_restore_preserve_connector(self):
        for saved in (None, "0", "1"):
            with self.subTest(saved=saved):
                (self.mock / "calls.jsonl").unlink(missing_ok=True)
                config = {"tailscale_enable": "0"}
                if saved is not None: config["tailscale_app_connector"] = saved
                self.write("config.json", config)
                self.entry("tailscale_config", "231", "web_submit", "000000000", routes_wire(""))
                self.assertEqual(self.read("config.json").get("tailscale_app_connector"), saved)
                self.env["DBUS_FAIL_ONCE_KEY"] = "tailscale_accept_routes"
                (self.mock / "dbus-failed").unlink(missing_ok=True)
                self.assertNotEqual(self.entry("tailscale_config", "232", "web_submit", "000000000", routes_wire(""), check=False).returncode, 0)
                self.env.pop("DBUS_FAIL_ONCE_KEY")
                self.assertEqual(self.read("config.json").get("tailscale_app_connector"), saved)
                self.assertFalse(any(a[1].split("=", 1)[0] == "tailscale_app_connector" for a in self.calls("dbus") if a[0] != "get"))

    def test_ten_bit_failed_apply_restores_connector_including_absent_key(self):
        for saved in (None, "0", "1"):
            with self.subTest(saved=saved):
                config = {"tailscale_enable": "0"}
                if saved is not None: config["tailscale_app_connector"] = saved
                self.write("config.json", config)
                result = self.shell('ts_pid_alive() { return 1; }; ts_restart() { return 1; }; ts_stop() { return 0; }; '
                                    'ID=233; ts_mutation web_submit 1000000001 b64.', check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.read("config.json"), config)

    def test_failed_first_connector_edit_restores_original_core_choice_for_on_and_off_service(self):
        for old_enabled in ("0", "1"):
            for old_connector in (False, True):
                with self.subTest(old_enabled=old_enabled, old_connector=old_connector):
                    (self.mock / "calls.jsonl").unlink(missing_ok=True)
                    (self.run / "fw-failed").unlink(missing_ok=True)
                    self.write("config.json", {"tailscale_enable": old_enabled})
                    self.write("status.json", dict(self.status, app_connector={"advertise": old_connector}))
                    new_connector = "0" if old_connector else "1"
                    overrides = ('ts_daemon_start() { cp "$MOCK_ROOT/status.json" "$RUN/start-status.json"; }; '
                                 'ts_stop() { :; }; ts_pid_alive() { return ' + ("0" if old_enabled == "1" else "1") + '; }; '
                                 'ts_firewall_apply() { if [ ! -f "$RUN/fw-failed" ]; then : >"$RUN/fw-failed"; return 1; fi; return 0; }; ')
                    result = self.shell(overrides + 'ID=234; ts_mutation web_submit 111110100' + new_connector + ' b64.', check=False)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(self.read("config.json"), {"tailscale_enable": old_enabled,
                                     "tailscale_app_connector": "1" if old_connector else "0"})
                    calls = self.calls("tailscale")
                    self.assertIn("--advertise-connector=" + str(not old_connector).lower(), calls[0])
                    # A stopped old service is not restarted by rollback; its
                    # next normal start must still use the original choice.
                    config = self.read("config.json"); config["tailscale_enable"] = "1"
                    self.write("config.json", config)
                    self.shell('ts_pid_alive() { return 0; }; ts_start')
                    self.assertIn("--advertise-connector=" + str(old_connector).lower(), self.calls("tailscale")[-1])
                    self.assertEqual(self.read("status.json")["app_connector"]["advertise"], old_connector)

    def test_connector_rollback_migration_write_failure_is_reported(self):
        self.write("config.json", {"tailscale_enable": "0"})
        self.env["DBUS_FAIL_ONCE_KEY"] = "tailscale_app_connector"
        # Fail only the restoration write: the first submission write is
        # allowed, then the simulated post-set failure arms the fixture.
        (self.mock / "dbus-failed").touch()
        result = self.shell('ts_daemon_start() { cp "$MOCK_ROOT/status.json" "$RUN/start-status.json"; }; '
                            'ts_pid_alive() { return 1; }; ts_stop() { :; }; '
                            'ts_firewall_apply() { rm -f "$MOCK_ROOT/dbus-failed"; return 1; }; '
                            'ID=235; ts_mutation web_submit 1111101001 b64.', check=False)
        self.assertNotEqual(result.returncode, 0)
        log = (self.run / "events.log").read_text()
        self.assertIn("原应用连接器设置恢复失败", log)
        self.assertNotIn("操作失败后已恢复原设置", log)
        self.assertEqual(json.loads((self.web / "tailscale3_235.json").read_text())["state"], "failed")

    def test_connector_restore_whitelist_rejects_other_keys(self):
        self.shell('ts_lock; printf "tailscale_app_connector=1\\n" >"$RUN/config.previous"; ts_config_restore; ts_unlock')
        self.assertEqual(self.read("config.json")["tailscale_app_connector"], "1")
        self.assertNotEqual(self.shell('ts_lock; printf "unrelated_key=1\\n" >"$RUN/config.previous"; ts_config_restore', check=False).returncode, 0)
        self.assertNotIn("unrelated_key", self.read("config.json"))

    def test_seven_bit_submission_preserves_new_settings(self):
        new = {"tailscale_app_connector": "1", "tailscale_accept_dns": "1", "tailscale_custom_routes_enable": "1",
               "tailscale_custom_routes": "119.188.240.179/32"}
        self.write("config.json", dict(self.read("config.json"), **new))
        self.entry("tailscale_config", "211", "web_submit", "0000000")
        result = self.read("config.json")
        self.assertEqual({key: result[key] for key in new}, new)
        self.assertFalse(any(args[1].split("=", 1)[0] in new for args in self.calls("dbus") if args[0] != "get"))

    def test_failed_seven_bit_submission_does_not_write_new_keys(self):
        new = {"tailscale_app_connector": "1", "tailscale_accept_dns": "1", "tailscale_custom_routes_enable": "1",
               "tailscale_custom_routes": "119.188.240.179/32"}
        original = dict(self.read("config.json"), **new)
        self.write("config.json", original)
        self.env["DBUS_FAIL_ONCE_KEY"] = "tailscale_accept_routes"
        self.assertNotEqual(self.entry("tailscale_config", "220", "web_submit", "0000000", check=False).returncode, 0)
        self.assertEqual(self.read("config.json"), original)
        self.assertFalse(any(args[1].split("=", 1)[0] in new for args in self.calls("dbus") if args[0] != "get"))

    def test_legacy_submission_without_snapshot_preserves_all_settings(self):
        original = {"tailscale_enable": "0", "tailscale_accept_dns": "1", "tailscale_custom_routes_enable": "1",
                    "tailscale_custom_routes": "119.188.240.179/32"}
        self.write("config.json", original)
        self.entry("tailscale_config", "221", "web_submit")
        self.assertEqual(self.read("config.json"), original)
        self.assertEqual([args for args in self.calls("dbus") if args[0] != "get"], [])

    def test_snapshot_argument_count_must_match_snapshot_width(self):
        original = self.read("config.json")
        # A snapshot with the route list may carry one more argument, the port.
        for args in (("000000000",), ("0000000000",), ("0000000", ""), ("0000000", "", "30000"),
                     ("000000000", "b64.", "30000", "extra"), ("0000000000", "b64.", "30000", "extra"),
                     ("000000000000", "b64.", "30000", "extra")):
            with self.subTest(args=args):
                self.assertNotEqual(self.entry("tailscale_config", "212", "web_submit", *args, check=False).returncode, 0)
                self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "invalid_config_snapshot"})
                self.assertEqual(self.read("config.json"), original)
                self.assertFalse((self.web / "tailscale3_212.json").exists())
        self.assertEqual([args for args in self.calls("dbus") if args[0] != "get"], [])

    def test_invalid_routes_are_rejected_before_job_with_escaped_detail(self):
        original = self.read("config.json")
        value = '119.188.240.179/32,\"bad\"'
        self.write("route-errors.json", {value: '2\t\"bad\"\t无效的 CIDR 网段'})
        self.assertNotEqual(self.entry("tailscale_config", "213", "web_submit", "000000001", routes_wire(value), check=False).returncode, 0)
        self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "invalid_custom_routes",
                                                 "detail": '2 \"bad\"：无效的 CIDR 网段'})
        self.assertEqual(self.read("config.json"), original)
        self.assertFalse((self.web / "tailscale3_213.json").exists())
        self.assertEqual([args for args in self.calls("dbus") if args[0] != "get"], [])
        self.assertEqual(list(self.run.glob(".routes-check.*")), [])

    def test_nine_bit_submission_requires_encoded_routes_on_wire(self):
        original = self.read("config.json")
        for value in ("", "119.188.240.179/32", "b64.@@@@", "b64.YQ=="):
            with self.subTest(value=value):
                self.assertNotEqual(self.entry("tailscale_config", "219", "web_submit", "000000001", value, check=False).returncode, 0)
                reply = self.read("reply.json")
                self.assertEqual(reply["error"], "invalid_custom_routes")
                self.assertFalse(reply["accepted"])
                self.assertEqual(self.read("config.json"), original)
                self.assertFalse((self.web / "tailscale3_219.json").exists())

    def test_empty_route_submission_removes_key_under_lock(self):
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        self.write("config.json", dict(self.read("config.json"), tailscale_custom_routes="119.188.240.179/32"))
        self.entry("tailscale_config", "214", "web_submit", "000000000", routes_wire(""))
        self.assertNotIn("tailscale_custom_routes", self.read("config.json"))
        self.assertIn(["remove", "tailscale_custom_routes"], self.calls("dbus"))

    def test_failed_apply_restores_custom_routes_and_dns(self):
        original = dict(self.read("config.json"), tailscale_accept_dns="1", tailscale_custom_routes_enable="1",
                        tailscale_custom_routes="119.188.240.179/32")
        self.write("config.json", original)
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        self.env["DBUS_FAIL_ONCE_KEY"] = "tailscale_custom_routes"
        result = self.entry("tailscale_config", "215", "web_submit", "000000000", routes_wire("2001:db8::/64"), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read("config.json"), original)

    def test_failed_service_action_restores_absent_route_key(self):
        original = self.read("config.json")
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        result = self.shell('ts_pid_alive() { return 1; }; ts_restart() { return 1; }; ts_stop() { return 0; }; '
                            'ID=216; ts_mutation web_submit 100000001 b64.MTE5LjE4OC4yNDAuMTc5LzMy', check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read("config.json"), original)
        self.assertIn(["remove", "tailscale_custom_routes"], self.calls("dbus"))

    def test_valid_submission_can_repair_invalid_saved_routes(self):
        self.write("config.json", dict(self.read("config.json"), tailscale_custom_routes="bad\ntailscale_enable=1\n"))
        self.entry("tailscale_config", "217", "web_submit", "000000001", routes_wire("119.188.240.179/32"))
        result = self.read("config.json")
        self.assertEqual(result["tailscale_custom_routes"], "119.188.240.179/32")
        self.assertEqual(result["tailscale_enable"], "0")
        self.assertEqual(list(self.run.glob("config.*previous")), [])
        self.assertFalse((self.run / "config.routes.invalid").exists())

    def test_failed_repair_restores_original_untrusted_routes_as_data(self):
        original = dict(self.read("config.json"), tailscale_custom_routes='bad\ntailscale_enable=0\n$(touch /tmp/never-run)\n')
        self.write("config.json", original)
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        result = self.shell('ts_pid_alive() { return 1; }; ts_restart() { return 1; }; ts_stop() { return 0; }; '
                            'ID=218; ts_mutation web_submit 100000001 b64.MTE5LjE4OC4yNDAuMTc5LzMy', check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read("config.json"), original)
        self.assertIn("已恢复原无效网段设置", (self.run / "events.log").read_text())
        self.assertNotEqual(self.shell("ts_start", check=False).returncode, 0)
        self.assertEqual(self.calls("tailscale"), [])

    def test_invalid_snapshots_never_write_dbus(self):
        original = self.read("config.json")
        for bits in ("", "101010", "10101010", "10101x1", "$(touch /tmp/invalid)"):
            with self.subTest(bits=bits):
                self.assertNotEqual(self.entry("tailscale_config", "201", "web_submit", bits, check=False).returncode, 0)
                self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "invalid_config_snapshot"})
                self.assertEqual(self.read("config.json"), original)
        self.assertEqual([args for args in self.calls("dbus") if args[0] != "get"], [])

    def test_busy_snapshot_never_changes_saved_settings(self):
        original = self.read("config.json")
        source = '. "$TSKS_ROOT/scripts/tailscale_lib.sh"; ts_init; ts_lock; echo locked; read done'
        proc = subprocess.Popen([SHELL, "-c", source], env=self.env, text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertEqual(proc.stdout.readline().strip(), "locked")
            self.assertNotEqual(self.entry("tailscale_config", "202", "web_submit", "0000000", check=False).returncode, 0)
            self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "busy"})
            self.assertEqual(self.read("config.json"), original)
            self.assertEqual([args for args in self.calls("dbus") if args[0] != "get"], [])
        finally:
            proc.communicate("done\n", timeout=5)

    def test_partial_dbus_write_failure_restores_old_values_and_absent_keys(self):
        original = self.read("config.json")
        self.env["DBUS_FAIL_ONCE_KEY"] = "tailscale_accept_routes"
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        result = self.entry("tailscale_config", "203", "web_submit", "0000000", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read("config.json"), original)
        self.assertEqual(self.calls("tailscale"), [])
        self.assertEqual(json.loads((self.web / "tailscale3_203.json").read_text())["state"], "failed")

    def test_failed_service_action_restores_settings_and_previous_running_state(self):
        original = self.read("config.json")
        code = r'''
            ts_pid_alive() { return 0; }
            ts_restart() {
                value=$(dbus get tailscale_ipv4_enable)
                printf '%s\n' "restart:$value" >>"$RUN/config-lifecycle"
                [ "$value" != 0 ]
            }
            ID=204; ts_mutation web_submit 1000000
        '''
        result = self.shell(code, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read("config.json"), original)
        self.assertEqual((self.run / "config-lifecycle").read_text().splitlines(), ["restart:0", "restart:"])
        self.assertEqual(json.loads((self.web / "tailscale3_204.json").read_text())["state"], "failed")

    def test_failed_service_action_restores_manual_stop(self):
        original = self.read("config.json")
        (self.run / "manual-stop").touch()
        code = r'''
            ts_pid_alive() { return 1; }
            ts_restart() { rm -f "$RUN/manual-stop"; return 1; }
            ts_stop() { echo stopped >"$RUN/config-stopped"; }
            ID=205; ts_mutation web_submit 1000000
        '''
        self.assertNotEqual(self.shell(code, check=False).returncode, 0)
        self.assertEqual(self.read("config.json"), original)
        self.assertTrue((self.run / "manual-stop").exists())
        self.assertTrue((self.run / "config-stopped").exists())

    def test_watchdog_fresh_sample_cancels_recovery_without_spending_budget(self):
        (self.run / "started-at").write_text("10000")
        self.write("status.json", None)
        self.tick(20000)
        self.tick(20060)
        self.write("status-queue.json", [None, self.status])
        self.tick(20120)
        self.assertEqual(self.recoveries(), 0)
        self.assertFalse((self.ks / "configs/tailscale/watchdog-ledger").exists())
        # The control connection recovers between the threshold sample and the
        # final sample: no HTTPS probe or daemon restart is necessary.
        (self.run / "watchdog-state").write_text("failures=0\ncontrol_since=20000\n")
        self.write("status-queue.json", [dict(self.status, online=False), self.status])
        self.tick(20600)
        self.assertEqual(self.recoveries(), 0)
        self.assertEqual(self.calls("curl"), [])

    def test_job_files_refuse_preexisting_symlinks_and_predictable_temps(self):
        self.web.mkdir()
        victim = self.base / "do-not-touch"
        victim.write_text("private-content")
        for suffix in ("log", "json"):
            link = self.web / f"tailscale3_300.{suffix}"
            link.symlink_to(victim)
            self.assertNotEqual(self.shell("ts_job_begin 300", check=False).returncode, 0)
            self.assertEqual(victim.read_text(), "private-content")
            link.unlink()
        self.shell('ln -s "$MOCK_ROOT/../do-not-touch" "$WEB/.tailscale3_301.$$"; TS_JOB=301; ts_job_write success complete done')
        self.assertEqual(victim.read_text(), "private-content")
        self.assertEqual(json.loads((self.web / "tailscale3_301.json").read_text())["state"], "success")
        (self.web / "tailscale3_301.log").symlink_to(victim)
        self.assertNotEqual(self.shell('TS_JOB=301; ts_job_log hello', check=False).returncode, 0)
        self.assertEqual(victim.read_text(), "private-content")

    LAN_RULES = {
        "-4": [["pref", "5271", "nop"], ["pref", "5268", "to", "100.64.0.0/10", "iif", "br0", "goto", "5270"],
               ["pref", "5269", "iif", "br0", "goto", "5271"]],
        "-6": [["pref", "5271", "nop"], ["pref", "5268", "to", "fd7a:115c:a1e0::/48", "iif", "br0", "goto", "5270"],
               ["pref", "5269", "iif", "br0", "goto", "5271"]]}
    # tailscaled's rules that forwarded traffic can match; the others need its mark.
    TAILSCALE_RULES = [["pref", "5210", "fwmark", "0x80000/0xff0000", "lookup", "main"], ["pref", "5270", "lookup", "52"]]
    # Other programs' rules at and around the plugin's priorities.
    FOREIGN_RULES = [["pref", "5268", "fwmark", "0x1", "lookup", "100"], ["pref", "5269", "iif", "br0", "lookup", "200"],
                     ["pref", "5271", "fwmark", "0x2", "lookup", "300"], ["pref", "5290", "iif", "br0", "lookup", "400"]]

    def ip_rules(self):
        path = self.mock / "ip-rules.json"
        return json.loads(path.read_text()) if path.exists() else {"-4": [], "-6": []}

    def lookups(self, family, destination, iif="br0"):
        """Tables a forwarded packet consults, walking the rules as the kernel does."""
        import ipaddress
        def fields(words):
            out = dict(zip(words[::2], words[1::2])) if "nop" not in words else {"pref": words[1], "action": "nop"}
            out.setdefault("action", "goto" if "goto" in out else "lookup")
            return out
        rules = [fields(words) for words in sorted(self.ip_rules()[family], key=lambda words: int(words[1]))]
        tables, index = [], 0
        while index < len(rules):
            rule = rules[index]
            if ("fwmark" not in rule and rule.get("iif", iif) == iif and
                    ("to" not in rule or ipaddress.ip_address(destination) in ipaddress.ip_network(rule["to"]))):
                if rule["action"] == "goto":
                    target = next((i for i, other in enumerate(rules) if other["pref"] == rule["goto"]), None)
                    if target is not None:
                        index = target
                        continue
                elif rule["action"] == "lookup":
                    tables.append(rule["lookup"])
            index += 1
        return tables

    def with_tailscale_rules(self, *extra):
        rules = self.ip_rules()
        for family in ("-4", "-6"):
            rules[family] = self.TAILSCALE_RULES + [list(rule) for rule in extra] + rules[family]
        self.write("ip-rules.json", rules)

    def test_lan_devices_use_remote_routes_by_default_with_ipv6_masquerading(self):
        self.write("lan6.json", {"br0": ["2001:DB8:1:2::1/64", "fd00:1:2:3::1/64", "fd7a:115c:a1e0::5/128",
                                         "2001:db8:1:2::1/64", "2001:db8:9::1/129", "2001:db8:a::1"]})
        self.shell("ts_firewall_apply; ts_firewall_apply")
        fw = self.read("firewall.json")
        self.assertEqual(fw["iptables:nat"]["TSKS_POSTROUTING"], [["-s", "192.168.50.0/24", "-o", "tailscale0", "-j", "MASQUERADE"]])
        self.assertEqual(fw["ip6tables:nat"]["POSTROUTING"], [["-j", "TSKS_POSTROUTING"]])
        # Tailnet, duplicate and malformed entries are skipped; ip6tables masks the rest.
        self.assertEqual(fw["ip6tables:nat"]["TSKS_POSTROUTING"], [
            ["-s", "2001:db8:1:2::1/64", "-o", "tailscale0", "-j", "MASQUERADE"],
            ["-s", "fd00:1:2:3::1/64", "-o", "tailscale0", "-j", "MASQUERADE"]])
        self.assertEqual(self.ip_rules(), {"-4": [], "-6": []})
        self.assertEqual((self.run / "firewall-lan6").read_text(), "2001:db8:1:2::1/64\nfd00:1:2:3::1/64\n")
        # With no rules to keep, the minute task does not list them.
        self.assertFalse((self.run / "firewall-rules").exists())
        self.shell("ts_firewall_remove")
        fw = self.read("firewall.json")
        self.assertNotIn("TSKS_POSTROUTING", fw["ip6tables:nat"])
        self.assertEqual(fw["ip6tables:nat"]["POSTROUTING"], [])

    def test_lan_devices_kept_off_remote_routes_except_tailnet_addresses(self):
        self.write("lan6.json", {"br0": ["2001:db8:1:2::1/64"]})
        self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_routes_lan": "0"})
        self.shell("ts_firewall_apply; ts_firewall_apply")
        self.assertEqual(self.ip_rules(), self.LAN_RULES)
        # Masquerading stays: LAN devices still reach tailnet addresses.
        self.assertEqual(len(self.read("firewall.json")["ip6tables:nat"]["TSKS_POSTROUTING"]), 1)
        self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_routes": "0", "tailscale_accept_routes_lan": "0"})
        self.shell("ts_firewall_apply")
        self.assertEqual(self.ip_rules(), {"-4": [], "-6": []})
        self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_routes_lan": "0"})
        self.shell("ts_firewall_apply")
        (self.mock / "calls.jsonl").unlink()
        self.shell("ts_firewall_remove; ts_firewall_remove")
        self.assertEqual(self.ip_rules(), {"-4": [], "-6": []})
        for family in ("-4", "-6"):
            # The jump is removed first, so table 52 is never skipped for tailnet addresses.
            prefs = [args[4] for args in self.calls("ip") if args[:3] == [family, "rule", "del"]]
            self.assertEqual(prefs, ["5269", "5268", "5271"])
        self.write("config.json", {"tailscale_enable": "0", "tailscale_accept_routes_lan": "0"})
        self.write("ip-rules.json", self.LAN_RULES)
        self.shell("ts_firewall_apply")
        self.assertEqual(self.ip_rules(), {"-4": [], "-6": []})

    def test_lan_rules_pass_over_only_the_rules_up_to_their_targets(self):
        self.write("lan6.json", {"br0": ["2001:db8:1:2::1/64"]})
        self.with_tailscale_rules(*self.FOREIGN_RULES)
        before = self.ip_rules()
        self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_routes_lan": "0"})
        self.shell("ts_firewall_apply")
        for family, remote, tailnet in (("-4", "192.168.60.1", "100.100.1.1"), ("-6", "2001:db8:60::1", "fd7a:115c:a1e0::9")):
            # A VPN rule after table 52 still applies; only tailscaled's lookup is skipped.
            self.assertEqual(self.lookups(family, remote), ["200", "400"])
            # Tailnet addresses go on at 5270, past the other rule at 5269.
            self.assertEqual(self.lookups(family, tailnet), ["52", "400"])
            # Traffic from the router itself, or arriving from the tunnel, is unchanged.
            self.assertEqual(self.lookups(family, remote, iif="lo"), ["52"])
        self.write("config.json", {"tailscale_enable": "1"})
        self.shell("ts_firewall_apply")
        self.assertEqual(self.ip_rules(), before)
        self.assertEqual(self.lookups("-4", "192.168.60.1"), ["200", "52", "400"])
        self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_routes_lan": "0"})
        self.shell("ts_firewall_apply; ts_firewall_remove")
        # Removal names every selector: the other rules at 5268, 5269 and 5271 stay.
        self.assertEqual(self.ip_rules(), before)

    def test_unchanged_lan_rules_are_not_removed_and_added_again(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_routes_lan": "0"})
        self.shell("ts_firewall_apply")
        (self.mock / "calls.jsonl").unlink()
        self.shell("ts_firewall_apply")
        self.assertEqual([args for args in self.calls("ip") if args[1:2] == ["rule"] and args[2] in ("add", "del")], [])
        # A stale form, such as one for an old LAN interface, and a copy left by
        # a kernel that accepts duplicates go; a missing rule comes back.
        rules = self.ip_rules()
        rules["-4"] += [["pref", "5269", "iif", "br9", "goto", "5271"], ["pref", "5271", "nop"]]
        rules["-6"] = [rule for rule in rules["-6"] if rule[1] != "5268"]
        self.write("ip-rules.json", rules)
        self.shell("ts_firewall_apply")
        for family in ("-4", "-6"):
            self.assertEqual(sorted(self.ip_rules()[family]), sorted(self.LAN_RULES[family]))

    def test_maintenance_restores_lan_rules_another_program_removed(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0", "tailscale_accept_routes_lan": "0"})
        self.tick(20000)
        self.assertEqual(self.ip_rules(), self.LAN_RULES)
        self.tick(20060)
        self.assertNotIn("路由规则被其他程序改动", self.events())
        rules = self.ip_rules()
        rules["-4"] = [rule for rule in rules["-4"] if rule[1] != "5269"]
        self.write("ip-rules.json", rules)
        self.tick(20120)
        self.assertEqual(sorted(self.ip_rules()["-4"]), sorted(self.LAN_RULES["-4"]))
        self.assertEqual(self.events().count("局域网设备的路由规则被其他程序改动，已重新应用"), 1)
        # A listing that fails is unknown, never a change.
        self.write("ip-rule-show-fail.json", ["-6"])
        self.tick(20180)
        self.assertEqual(self.events().count("局域网设备的路由规则被其他程序改动"), 1)
        self.assertEqual(self.recoveries(), 0)

    def test_a_rule_a_delete_request_cannot_single_out_is_left_alone(self):
        # The kernel deletes the first rule with the named selectors, ignoring
        # a mark it was not given and the goto target. Here another program's
        # jump at 5269 comes first, so deleting the plugin's would remove it.
        foreign = ["pref", "5269", "fwmark", "0x1", "iif", "br0", "goto", "5300"]
        self.write("ip-rules.json", {"-4": [foreign], "-6": []})
        self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_routes_lan": "0"})
        self.shell("ts_firewall_apply")
        self.write("config.json", {"tailscale_enable": "1"})
        self.shell("ts_firewall_apply")
        # The jump stays, and with it the rules it depends on.
        self.assertEqual(self.ip_rules()["-4"], [foreign] + self.LAN_RULES["-4"])
        self.assertEqual(self.ip_rules()["-6"], [])
        self.assertIn("局域网设备的路由规则设置失败", self.events())
        # Listed after the plugin's rule, it is not the one a request removes.
        self.write("ip-rules.json", {"-4": self.LAN_RULES["-4"] + [foreign], "-6": []})
        self.shell("ts_firewall_apply")
        self.assertEqual(self.ip_rules()["-4"], [foreign])

    def test_a_failed_refresh_never_deletes_a_rule_twice(self):
        # The plugin's jump for an old LAN interface comes before another
        # program's jump with the same selectors. Deleting the plugin's once is
        # right; a second request would remove the other program's.
        foreign = ["pref", "5269", "fwmark", "0x1", "iif", "br9", "goto", "5300"]
        self.write("ip-rules.json", {"-4": [["pref", "5271", "nop"], ["pref", "5268", "to", "100.64.0.0/10", "iif", "br9", "goto", "5270"],
                                            ["pref", "5269", "iif", "br9", "goto", "5271"], foreign], "-6": []})
        self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_routes_lan": "0"})
        self.write("ip-rule-fail.json", "5268")
        self.shell("ts_firewall_apply")
        self.assertEqual(self.ip_rules()["-4"], [["pref", "5271", "nop"], foreign])
        self.assertIn("局域网设备的路由规则设置失败", self.events())

    def test_another_programs_jump_with_the_same_selectors_is_not_taken_for_the_plugins(self):
        # The kernel refuses a rule like one it holds without comparing the
        # goto target, so the plugin's jump cannot be added next to this one.
        foreign = ["pref", "5269", "iif", "br0", "goto", "5400"]
        self.with_tailscale_rules(foreign)
        self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_routes_lan": "0"})
        self.shell("ts_firewall_apply")
        for family, remote in (("-4", "192.168.60.1"), ("-6", "2001:db8:60::1")):
            self.assertEqual(self.ip_rules()[family], self.TAILSCALE_RULES + [foreign] + self.LAN_RULES[family][:2])
            # LAN traffic still reaches table 52, and the apply says so.
            self.assertEqual(self.lookups(family, remote), ["52"])
        self.assertIn("局域网设备的路由规则设置失败", self.events())
        self.assertTrue((self.run / "firewall-retry").exists())
        self.assertFalse((self.run / "firewall-rules").exists())

    def test_maintenance_finds_a_rule_removed_while_a_refresh_completed(self):
        # Another program removes the jump right after the refresh listed the
        # rules. The record holds the rules put in place, not a later listing.
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0", "tailscale_accept_routes_lan": "0"})
        self.write("ip-rule-drop.json", {"family": "-4", "pref": "5269", "skip": 1})
        self.tick(20000)
        self.tick(20060)
        self.assertEqual(sorted(self.ip_rules()["-4"]), sorted(self.LAN_RULES["-4"]))
        self.assertEqual(self.events().count("局域网设备的路由规则被其他程序改动，已重新应用"), 1)
        self.assertFalse((self.mock / "ip-rule-drop.json").exists())

    def test_a_kernel_without_ipv6_policy_routing_needs_no_ipv6_rules(self):
        # Without IPv6 policy routing tailscaled has no IPv6 rule either.
        self.write("ip-rule-unsupported.json", ["-6"])
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0", "tailscale_accept_routes_lan": "0"})
        self.tick(20000)
        self.assertEqual(self.ip_rules(), {"-4": self.LAN_RULES["-4"], "-6": []})
        self.assertEqual(self.events().count("路由规则"), 0)
        self.assertFalse((self.run / "firewall-retry").exists())
        self.assertTrue(all(line.startswith("-4 ") for line in (self.run / "firewall-rules").read_text().splitlines()))
        self.tick(20060)
        self.assertEqual(self.events().count("路由规则"), 0)
        # IPv4 is still checked while IPv6 cannot be listed.
        rules = self.ip_rules()
        rules["-4"] = [rule for rule in rules["-4"] if rule[1] != "5269"]
        self.write("ip-rules.json", rules)
        self.tick(20120)
        self.assertEqual(sorted(self.ip_rules()["-4"]), sorted(self.LAN_RULES["-4"]))
        self.assertEqual(self.events().count("局域网设备的路由规则被其他程序改动，已重新应用"), 1)
        self.assertEqual([args for args in self.calls("ip") if args[:3] in (["-6", "rule", "add"], ["-6", "rule", "del"])], [])

    def test_an_unreadable_rule_listing_fails_even_with_no_rules_wanted(self):
        # Rules from an earlier setting may still be there to remove.
        self.write("ip-rules.json", self.LAN_RULES)
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        self.write("ip-rule-show-fail.json", ["-4"])
        self.tick(20000)
        self.assertEqual(self.ip_rules(), {"-4": self.LAN_RULES["-4"], "-6": []})
        self.assertEqual(self.events().count("局域网设备的路由规则设置失败"), 1)
        self.assertEqual((self.run / "firewall-retry").read_text(), "0\n")
        self.write("ip-rule-show-fail.json", [])
        self.tick(20060)
        self.assertEqual(self.ip_rules(), {"-4": [], "-6": []})
        self.assertEqual(self.events().count("已补上之前未能设置的防火墙规则"), 1)

    def uninstall(self):
        # Installed, "current" is a link to a core directory.
        current, core = self.ks / "tailscale/current", self.ks / "tailscale/cores/test"
        core.parent.mkdir()
        current.rename(core)
        current.symlink_to("cores/test")
        return subprocess.run([SHELL, str(ROOT / "plugin/uninstall.sh")], env=self.env, text=True, capture_output=True, timeout=30)

    def test_uninstall_removes_lan_rules_that_stopping_could_not_list(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_routes_lan": "0"})
        self.shell("ts_firewall_apply")
        self.write("ip-rule-show-fail-once.json", ["-4"])
        result = self.uninstall()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ip_rules(), {"-4": [], "-6": []})
        self.assertNotIn("路由规则", result.stderr)

    def test_uninstall_says_when_lan_rules_stay(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_routes_lan": "0"})
        self.shell("ts_firewall_apply")
        self.write("ip-rule-show-fail.json", ["-4"])
        result = self.uninstall()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ip_rules(), {"-4": self.LAN_RULES["-4"], "-6": []})
        self.assertIn("局域网设备的路由规则未能删除，重启路由器后会消失", result.stderr)

    def test_a_jump_restored_as_fast_as_it_is_removed_does_not_hold_the_lock(self):
        self.write("lan6.json", {"br0": ["2001:db8:1:2::1/64"]})
        self.shell("ts_firewall_apply")
        self.write("ipt-restored.json", "ip6tables:nat:POSTROUTING")
        deletes = lambda: len([args for args in self.calls("ip6tables") if args[-4:] == ["-D", "POSTROUTING", "-j", "TSKS_POSTROUTING"]])
        before = deletes()
        self.shell("ts_firewall_apply")
        self.assertEqual(deletes() - before, 16)
        # Masquerading is not confirmed: IPv6 stays off remote routes and the
        # refresh is tried again.
        self.assertFalse((self.run / "firewall-nat6").exists())
        self.assertTrue((self.run / "firewall-retry").exists())
        self.assertEqual(self.ip_rules(), {"-4": [], "-6": self.LAN_RULES["-6"]})
        self.assertEqual(self.events().count("局域网 IPv6 的来源改写设置失败"), 1)
        before = deletes()
        self.shell("ts_firewall_remove")
        self.assertEqual(deletes() - before, 16)

    def test_a_named_table_52_changes_nothing(self):
        # iproute2 lists a table by the name rt_tables gives it. The plugin's
        # rules name no table, so they are recognized either way.
        self.write("rt-tables.json", {"52": "tailscale"})
        self.with_tailscale_rules()
        tailscale = self.ip_rules()
        self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_routes_lan": "0"})
        self.shell("ts_firewall_apply")
        self.assertEqual(self.ip_rules(), {family: tailscale[family] + self.LAN_RULES[family] for family in ("-4", "-6")})
        (self.mock / "calls.jsonl").unlink()
        self.shell("ts_firewall_apply; ts_firewall_apply")
        self.assertEqual([args for args in self.calls("ip") if args[1:2] == ["rule"] and args[2] in ("add", "del")], [])
        self.assertNotIn("路由规则设置失败", self.events())
        # Stopping removes every rule of the plugin and only those.
        self.shell("ts_stop >/dev/null")
        self.assertEqual(self.ip_rules(), tailscale)

    def test_failures_that_may_pass_are_retried_three_times(self):
        failure = "局域网设备的路由规则设置失败"
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0", "tailscale_accept_routes_lan": "0"})
        self.write("ip-rule-fail-once.json", "5269")
        self.tick(20000)
        self.assertEqual((self.run / "firewall-retry").read_text(), "0\n")
        self.assertEqual(self.ip_rules()["-4"], self.LAN_RULES["-4"][:2])
        self.assertEqual(self.events().count(failure), 1)
        self.tick(20060)
        self.assertEqual(self.ip_rules(), self.LAN_RULES)
        self.assertFalse((self.run / "firewall-retry").exists())
        self.assertEqual(self.events().count("已补上之前未能设置的防火墙规则"), 1)
        # A failure that stays is tried three times after each refresh. Only
        # the refresh logs it.
        self.write("ip-rules.json", {"-4": [], "-6": []})
        self.write("ip-rule-fail.json", "5269")
        self.shell("ts_firewall_apply")
        self.assertEqual(self.events().count(failure), 2)
        attempts = lambda: len([args for args in self.calls("ip") if args[1:3] == ["rule", "add"] and "5269" in args])
        before = attempts()
        for now in range(20120, 20420, 60):
            self.tick(now)
        self.assertEqual(attempts() - before, 3 * 2)
        self.assertEqual((self.run / "firewall-retry").read_text(), "3\n")
        self.assertEqual(self.events().count(failure), 2)
        self.assertEqual(self.events().count("已补上之前未能设置的防火墙规则"), 1)
        self.assertEqual(self.recoveries(), 0)

    def test_busy_ipv6_nat_is_retried_but_a_missing_table_is_not(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        self.write("lan6.json", {"br0": ["2001:db8:1:2::1/64"]})
        self.write("nat6-busy.json", 2)
        self.tick(20000)
        # Meanwhile LAN IPv6 traffic stays off the tunnel, as without IPv6 NAT.
        self.assertEqual(self.ip_rules(), {"-4": [], "-6": self.LAN_RULES["-6"]})
        self.assertTrue((self.run / "firewall-retry").exists())
        self.tick(20060)
        self.assertEqual(self.read("firewall.json")["ip6tables:nat"]["TSKS_POSTROUTING"],
                         [["-s", "2001:db8:1:2::1/64", "-o", "tailscale0", "-j", "MASQUERADE"]])
        self.assertEqual(self.ip_rules(), {"-4": [], "-6": []})
        self.assertTrue((self.run / "firewall-nat6").exists())
        self.assertEqual(self.events().count("局域网 IPv6 的来源改写设置失败"), 1)
        self.assertEqual(self.events().count("已补上之前未能设置的防火墙规则"), 1)
        self.write("nat6-missing.json", True)
        self.shell("ts_firewall_apply")
        self.assertFalse((self.run / "firewall-retry").exists())
        self.assertEqual(self.events().count("局域网 IPv6 的来源改写设置失败"), 1)

    def test_lan_rules_are_in_place_before_the_daemon_starts(self):
        # A start that stops at the daemon never reaches the firewall apply.
        start = 'ts_daemon_start() { return 1; }; ts_start'
        self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_routes_lan": "0"})
        self.assertNotEqual(self.shell(start, check=False).returncode, 0)
        self.assertEqual(self.ip_rules(), self.LAN_RULES)
        # Turning the option on leaves the removal to the firewall apply.
        self.write("config.json", {"tailscale_enable": "1"})
        self.assertNotEqual(self.shell(start, check=False).returncode, 0)
        self.assertEqual(self.ip_rules(), self.LAN_RULES)

    def test_lan_ipv6_stays_off_the_tunnel_without_ipv6_nat(self):
        self.write("lan6.json", {"br0": ["2001:db8:1:2::1/64"]})
        self.write("nat6-missing.json", True)
        self.shell("ts_firewall_apply")
        self.assertEqual(self.ip_rules(), {"-4": [], "-6": self.LAN_RULES["-6"]})
        fw = self.read("firewall.json")
        self.assertNotIn("ip6tables:nat", fw)
        self.assertEqual(fw["iptables:nat"]["TSKS_POSTROUTING"], [["-s", "192.168.50.0/24", "-o", "tailscale0", "-j", "MASQUERADE"]])
        self.assertIn(["-j", "TSKS_FORWARD"], fw["ip6tables:filter"]["FORWARD"])
        self.assertEqual(self.events(), "")

    def test_routing_rule_failure_is_reported_without_failing_the_apply(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_routes_lan": "0"})
        self.write("ip-rule-fail.json", "goto")
        self.shell("ts_firewall_apply")
        for family in ("-4", "-6"):
            self.assertFalse(any("goto" in rule for rule in self.ip_rules()[family]))
        self.assertIn("局域网设备的路由规则设置失败", self.events())
        self.assertTrue((self.run / "firewall-lan6").exists())
        self.assertFalse((self.run / "firewall-rules").exists())
        self.assertIn(["-j", "TSKS_POSTROUTING"], self.read("firewall.json")["iptables:nat"]["POSTROUTING"])
        # A jump left without its tailnet exception would skip table 52 for
        # tailnet addresses too, so a failed exception takes the jump away.
        rules = {family: self.TAILSCALE_RULES + [rule for rule in self.LAN_RULES[family] if rule[1] != "5268"] for family in ("-4", "-6")}
        self.write("ip-rules.json", rules)
        self.write("ip-rule-fail.json", "5268")
        self.shell("ts_firewall_apply")
        for family, tailnet in (("-4", "100.100.1.1"), ("-6", "fd7a:115c:a1e0::9")):
            self.assertEqual(self.ip_rules()[family], self.TAILSCALE_RULES + [["pref", "5271", "nop"]])
            self.assertEqual(self.lookups(family, tailnet), ["52"])

    def test_lan_ipv6_prefix_change_reapplies_rules_on_the_next_tick(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        self.write("lan6.json", {"br0": ["2001:db8:1:2::1/64"]})
        masquerade = lambda: self.read("firewall.json")["ip6tables:nat"]["TSKS_POSTROUTING"]
        self.tick(20000)
        self.assertEqual(masquerade(), [["-s", "2001:db8:1:2::1/64", "-o", "tailscale0", "-j", "MASQUERADE"]])
        count = len(self.rule_changes())
        self.tick(20060)
        self.assertEqual(len(self.rule_changes()), count)
        self.write("lan6.json", {"br0": ["2001:db8:7:8::1/64"]})
        self.tick(20120)
        self.assertEqual(masquerade(), [["-s", "2001:db8:7:8::1/64", "-o", "tailscale0", "-j", "MASQUERADE"]])
        self.assertIn("已根据局域网 IPv6 地址刷新防火墙规则", self.events())
        count = len(self.rule_changes())
        self.tick(20180)
        self.assertEqual(len(self.rule_changes()), count)
        self.write("lan6.json", {})
        self.tick(20240)
        self.assertEqual(masquerade(), [])
        self.assertEqual(self.recoveries(), 0)

    def test_unreadable_lan_ipv6_addresses_keep_ipv6_off_the_tunnel_until_read(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        self.write("lan6.json", {"br0": ["2001:db8:1:2::1/64"]})
        self.write("lan6-fail.json", True)
        self.tick(20000)
        # Unknown prefixes are not taken as "no prefixes, all masqueraded".
        self.assertEqual(self.ip_rules(), {"-4": [], "-6": self.LAN_RULES["-6"]})
        self.assertEqual((self.run / "firewall-lan6").read_text(), "unknown\n")
        self.tick(20060)
        self.assertNotIn("局域网 IPv6", self.events())
        self.write("lan6-fail.json", False)
        self.tick(20120)
        self.assertEqual(self.read("firewall.json")["ip6tables:nat"]["TSKS_POSTROUTING"],
                         [["-s", "2001:db8:1:2::1/64", "-o", "tailscale0", "-j", "MASQUERADE"]])
        self.assertEqual(self.ip_rules(), {"-4": [], "-6": []})
        self.assertEqual(self.events().count("已根据局域网 IPv6 地址刷新防火墙规则"), 1)

    def test_lost_ipv6_masquerading_hook_is_restored_by_maintenance(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        self.write("lan6.json", {"br0": ["2001:db8:1:2::1/64"]})
        self.tick(20000)
        self.assertTrue((self.run / "firewall-nat6").exists())
        # Another program replaces only the IPv6 nat table; the IPv4 hooks stay.
        fw = self.read("firewall.json")
        fw["ip6tables:nat"] = {chain: [] for chain in ["INPUT", "OUTPUT", "FORWARD", "PREROUTING", "POSTROUTING"]}
        self.write("firewall.json", fw)
        self.tick(20060)
        self.assertIn(["-j", "TSKS_POSTROUTING"], self.read("firewall.json")["ip6tables:nat"]["POSTROUTING"])
        self.assertEqual(self.events().count("插件防火墙规则已被固件重建清除，已重新应用"), 1)
        # Without IPv6 NAT there is no hook to look for.
        self.write("nat6-missing.json", True)
        self.shell("ts_firewall_apply")
        self.assertFalse((self.run / "firewall-nat6").exists())
        self.tick(20120)
        self.assertEqual(self.events().count("插件防火墙规则已被固件重建清除"), 1)
        self.assertEqual(self.recoveries(), 0)

    def test_direct_protocols_leave_lan_traffic_to_remote_routes_unchanged(self):
        # 直连协议 only filters the router's own UDP port to and from peers.
        # The LAN rules depend on the remote-route settings alone.
        self.write("lan6.json", {"br0": ["2001:db8:1:2::1/64"]})
        self.with_tailscale_rules()
        base = self.ip_rules()
        drops = [["-p", "udp", "--dport", "22893", "-j", "DROP"]], [["-p", "udp", "--sport", "22893", "-j", "DROP"]]
        for ipv4 in "01":
            for ipv6 in "01":
                for accept in "01":
                    for lan in "01":
                        with self.subTest(ipv4=ipv4, ipv6=ipv6, accept=accept, lan=lan):
                            self.write("ip-rules.json", base)
                            self.write("config.json", {"tailscale_enable": "1", "tailscale_ipv4_enable": ipv4, "tailscale_ipv6_enable": ipv6,
                                                       "tailscale_accept_routes": accept, "tailscale_accept_routes_lan": lan})
                            self.shell("ts_firewall_apply")
                            fw = self.read("firewall.json")
                            for binary, allowed in (("iptables", ipv4), ("ip6tables", ipv6)):
                                chains = fw[binary + ":filter"]
                                self.assertEqual((chains["TSKS_INPUT"], chains["TSKS_OUTPUT"]), ([], []) if allowed == "1" else drops)
                                # Forwarded LAN traffic passes the same rules either way.
                                self.assertEqual(chains["TSKS_FORWARD"], [["-i", "tailscale0", "-o", "br0", "-j", "ACCEPT"],
                                                                          ["-i", "br0", "-o", "tailscale0", "-j", "ACCEPT"]])
                            self.assertEqual(fw["iptables:nat"]["TSKS_POSTROUTING"], [["-s", "192.168.50.0/24", "-o", "tailscale0", "-j", "MASQUERADE"]])
                            self.assertEqual(fw["ip6tables:nat"]["TSKS_POSTROUTING"], [["-s", "2001:db8:1:2::1/64", "-o", "tailscale0", "-j", "MASQUERADE"]])
                            # With remote routes off, table 52 holds no remote routes to find.
                            kept_off = accept == "1" and lan == "0"
                            for family, remote, tailnet in (("-4", "192.168.60.1", "100.100.1.1"), ("-6", "2001:db8:60::1", "fd7a:115c:a1e0::9")):
                                self.assertEqual(self.lookups(family, remote), [] if kept_off else ["52"])
                                self.assertEqual(self.lookups(family, tailnet), ["52"])
                            self.shell("ts_firewall_remove")
                            self.assertEqual(self.ip_rules(), base)

    def test_twelve_bit_submission_writes_lan_and_periodic_settings_under_lock(self):
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        self.entry("tailscale_config", "240", "web_submit", "010101011101", routes_wire(""))
        config = self.read("config.json")
        self.assertEqual(config["tailscale_app_connector"], "1")
        self.assertEqual(config["tailscale_accept_routes_lan"], "0")
        self.assertEqual(config["tailscale_app_connector_periodic"], "1")
        self.assertEqual(json.loads((self.web / "tailscale3_240.json").read_text())["state"], "success")

    def test_shorter_snapshots_keep_the_lan_and_periodic_settings(self):
        for args in (("0101010",), ("010101011", routes_wire("")), ("0101010111", routes_wire(""))):
            with self.subTest(width=len(args[0])):
                self.write("config.json", {"tailscale_enable": "0", "tailscale_accept_routes_lan": "0",
                                           "tailscale_app_connector_periodic": "1"})
                self.entry("tailscale_config", "241", "web_submit", *args)
                config = self.read("config.json")
                self.assertEqual(config["tailscale_accept_routes_lan"], "0")
                self.assertEqual(config["tailscale_app_connector_periodic"], "1")
        original = self.read("config.json")
        for bits in ("01010101110", "0101010111010"):
            with self.subTest(bits=bits):
                self.assertNotEqual(self.entry("tailscale_config", "242", "web_submit", bits, routes_wire(""), check=False).returncode, 0)
                self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "invalid_config_snapshot"})
                self.assertEqual(self.read("config.json"), original)

    def test_twelve_bit_failed_apply_restores_lan_and_periodic_settings(self):
        for saved in (None, "0", "1"):
            with self.subTest(saved=saved):
                config = {"tailscale_enable": "0", "tailscale_app_connector": "0"}
                if saved is not None:
                    config.update(tailscale_accept_routes_lan=saved, tailscale_app_connector_periodic=saved)
                self.write("config.json", config)
                result = self.shell('ts_pid_alive() { return 1; }; ts_restart() { return 1; }; ts_stop() { return 0; }; '
                                    'ID=243; ts_mutation web_submit 100000000101 b64.', check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.read("config.json"), config)

    def primes(self):
        return [args for args in self.calls("tsks-helper") if args[:1] == ["appc-prime"]]

    def test_periodic_learning_queries_every_thirty_minutes_only_when_enabled(self):
        base = {"tailscale_enable": "1", "tailscale_watchdog_enable": "0", "tailscale_app_connector": "1"}
        self.write("config.json", base)
        self.tick(20000)
        self.assertEqual(self.primes(), [])
        self.write("config.json", dict(base, tailscale_app_connector_periodic="1"))
        self.tick(20060)
        self.assertEqual(len(self.primes()), 1)
        self.assertEqual(self.events().count("定期学习完成，已学习 1 个地址"), 1)
        self.tick(20120); self.tick(20060 + 1799)
        self.assertEqual(len(self.primes()), 1)
        self.tick(20060 + 1800)
        self.assertEqual(len(self.primes()), 2)
        # An unchanged count is not logged again.
        self.assertEqual(self.events().count("定期学习完成"), 1)
        self.write("appc-prime.json", {"assigned": 2, "primed": 2, "learned": 2, "wildcards": 0, "denied": False})
        self.tick(20060 + 3600)
        self.assertIn("定期学习完成，已学习 2 个地址", self.events())
        # A clock set backwards does not postpone learning.
        self.tick(10000)
        self.assertEqual(len(self.primes()), 4)
        # Learning needs a running backend and resumes once it runs.
        self.write("status.json", dict(self.status, backend_state="Starting"))
        self.tick(10000 + 1800)
        self.assertEqual(len(self.primes()), 4)
        self.write("status.json", self.status)
        self.tick(10000 + 1860)
        self.assertEqual(len(self.primes()), 5)
        self.write("config.json", base)
        self.tick(20000 + 7200)
        self.assertEqual(len(self.primes()), 5)
        self.assertFalse((self.run / "appc-periodic").exists())
        self.assertEqual(self.recoveries(), 0)
        self.assertEqual(self.calls("tailscale"), [])

    def test_periodic_learning_reports_failures_and_denials_once(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0", "tailscale_app_connector": "1",
                                   "tailscale_app_connector_periodic": "1"})
        self.write("appc-prime-exit.json", 1)
        self.tick(20000); self.tick(21800)
        self.assertEqual(len(self.primes()), 2)
        self.assertEqual(self.events().count("定期学习暂未完成"), 1)
        self.write("appc-prime-exit.json", 0)
        self.write("appc-prime.json", {"assigned": 2, "primed": 0, "learned": 0, "wildcards": 0, "denied": True})
        self.tick(23600); self.tick(25400)
        self.assertEqual(self.events().count("定期学习的查询被访问控制拒绝"), 1)
        self.write("appc-prime.json", {"assigned": 2, "primed": 2, "learned": 1, "wildcards": 0, "denied": False})
        self.tick(27200)
        self.assertIn("定期学习完成，已学习 1 个地址", self.events())
        self.write("appc-prime-exit.json", 1)
        self.tick(29000)
        self.assertEqual(self.events().count("定期学习暂未完成"), 2)
        # With only wildcard domains nothing is queried, so no count is reported.
        self.write("appc-prime-exit.json", 0)
        self.write("appc-prime.json", {"assigned": 1, "primed": 0, "learned": 0, "wildcards": 1, "denied": False})
        self.tick(30800)
        self.assertNotIn("已学习 0 个地址", self.events())
        # Queries that taught the connector nothing are a failure, not a success.
        self.write("appc-prime.json", {"assigned": 2, "primed": 0, "learned": 0, "wildcards": 0, "denied": False})
        self.tick(32600); self.tick(34400)
        self.assertEqual(self.events().count("定期学习暂未完成"), 3)
        self.assertNotIn("已学习 0 个地址", self.events())

    def test_turning_periodic_learning_off_and_on_forgets_its_schedule(self):
        periodic = {"tailscale_enable": "1", "tailscale_watchdog_enable": "0", "tailscale_app_connector": "1",
                    "tailscale_app_connector_periodic": "1"}
        start = 'ts_daemon_start() { return 1; }; ts_start'
        self.write("config.json", periodic)
        self.tick(20000)
        self.assertEqual(len(self.primes()), 1)
        # Both applies happen before the next minute task.
        for config in (dict(periodic, tailscale_app_connector_periodic="0"), periodic):
            self.write("config.json", config)
            self.shell(start, check=False)
        self.tick(20060)
        self.assertEqual(len(self.primes()), 2)
        # Applying unrelated settings keeps the schedule.
        self.shell(start, check=False)
        self.tick(20120)
        self.assertEqual(len(self.primes()), 2)

    def test_stopping_the_service_and_periodic_learning_together_forgets_the_schedule(self):
        # enable, ipv4, ipv6, advertise, accept, exit, watchdog, dns, custom,
        # connector, LAN devices, periodic learning
        for bits, kept in (("011110100110", False), ("011110100111", True)):
            with self.subTest(bits=bits):
                (self.run / "appc-periodic").write_text("at=20000\nlearned=1\nnotice=\n")
                self.entry("tailscale_config", "250", "web_submit", bits, routes_wire(""))
                self.assertEqual((self.run / "appc-periodic").exists(), kept)

    # UDP port: tailscale_port, sent as a fourth web_submit argument only when changed.
    def test_port_setting_is_validated_without_evaluation(self):
        payload = "$(touch " + str(self.base / "pwned") + ")"
        for value, valid in (("", True), ("22893", True), ("1024", True), ("65535", True), ("41641", True),
                             ("1023", False), ("65536", False), ("0", False), ("022893", False), (" 22893", False),
                             ("2e4", False), ("-1", False), ("99999999999999999999", False), (payload, False)):
            with self.subTest(value=value):
                config = {"tailscale_enable": "1"}
                if value:
                    config["tailscale_port"] = value
                self.write("config.json", config)
                result = self.shell('ts_config_read && printf "%s" "$PORT"', check=False)
                if valid:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout, value or "22893")
                else:
                    self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.base / "pwned").exists())

    def test_direct_protocol_rules_follow_the_configured_port(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_port": "41641", "tailscale_ipv4_enable": "0", "tailscale_ipv6_enable": "0"})
        self.shell("ts_firewall_apply")
        fw = self.read("firewall.json")
        for binary in ("iptables", "ip6tables"):
            self.assertEqual(fw[binary + ":filter"]["TSKS_INPUT"], [["-p", "udp", "--dport", "41641", "-j", "DROP"]])
            self.assertEqual(fw[binary + ":filter"]["TSKS_OUTPUT"], [["-p", "udp", "--sport", "41641", "-j", "DROP"]])
        # A new port replaces the old rules on the next apply.
        self.write("config.json", {"tailscale_enable": "1", "tailscale_port": "30000", "tailscale_ipv4_enable": "0", "tailscale_ipv6_enable": "1"})
        self.shell("ts_firewall_apply")
        fw = self.read("firewall.json")
        self.assertEqual(fw["iptables:filter"]["TSKS_INPUT"], [["-p", "udp", "--dport", "30000", "-j", "DROP"]])
        self.assertEqual(fw["ip6tables:filter"]["TSKS_INPUT"], [])

    def test_daemon_start_reports_a_port_another_program_holds(self):
        # IPv4 direct connections off: the rules would cut off the program
        # holding the port, while tailscaled listens on a random one.
        self.write("config.json", {"tailscale_enable": "1", "tailscale_port": "30000", "tailscale_ipv4_enable": "0"})
        self.write("udp-busy.json", ["30000"])
        self.env["MOCK_DAEMON"] = "1"
        try:
            self.shell("ts_lock; ts_start; ts_unlock")
            self.assertIn("UDP 端口 30000 的 IPv4 和 IPv6 已被其他程序占用，Tailscale 在 IPv4 和 IPv6 上会改用随机端口，「直连协议」对它暂时不起作用；请在插件页面换一个端口", self.events())
            self.assertIn("--port=30000", self.calls("tailscaled")[0])
            fw = self.read("firewall.json")
            self.assertEqual((fw["iptables:filter"]["TSKS_INPUT"], fw["iptables:filter"]["TSKS_OUTPUT"]), ([], []))
            # The minute task's reapplication leaves the taken port alone too.
            self.shell("ts_firewall_apply")
            self.assertEqual(self.read("firewall.json")["iptables:filter"]["TSKS_INPUT"], [])
            # Once the port is free again, the next start filters it.
            self.write("udp-busy.json", [])
            self.shell("ts_lock; ts_stop; ts_unlock")
            self.assertFalse((self.run / "port-taken").exists())
            self.shell("ts_lock; ts_start; ts_unlock")
            self.assertEqual(self.read("firewall.json")["iptables:filter"]["TSKS_INPUT"], [["-p", "udp", "--dport", "30000", "-j", "DROP"]])
        finally:
            pidfile = self.run / "tailscaled.pid"
            if pidfile.exists():
                try:os.kill(int(pidfile.read_text()), 15)
                except ProcessLookupError:pass

    def test_a_port_taken_in_one_family_keeps_the_other_family_filtered(self):
        # tailscaled binds each family on its own: IPv4 still gets the port.
        self.write("config.json", {"tailscale_enable": "1", "tailscale_port": "30000", "tailscale_ipv4_enable": "0", "tailscale_ipv6_enable": "0"})
        self.write("udp-busy.json", {"30000": "ipv6"})
        self.env["MOCK_DAEMON"] = "1"
        try:
            self.shell("ts_lock; ts_start; ts_unlock")
            self.assertIn("UDP 端口 30000 的 IPv6 已被其他程序占用", self.events())
            fw = self.read("firewall.json")
            self.assertEqual(fw["iptables:filter"]["TSKS_INPUT"], [["-p", "udp", "--dport", "30000", "-j", "DROP"]])
            self.assertEqual(fw["ip6tables:filter"]["TSKS_INPUT"], [])
            # A marker for another port does not count.
            (self.run / "port-taken").write_text("41641 ipv4 ipv6\n")
            self.shell("ts_firewall_apply")
            self.assertEqual(self.read("firewall.json")["ip6tables:filter"]["TSKS_INPUT"], [["-p", "udp", "--dport", "30000", "-j", "DROP"]])
        finally:
            pidfile = self.run / "tailscaled.pid"
            if pidfile.exists():
                try:os.kill(int(pidfile.read_text()), 15)
                except ProcessLookupError:pass

    def test_submission_saves_a_changed_port_under_lock(self):
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        self.entry("tailscale_config", "260", "web_submit", "010101011101", routes_wire(""), "41641")
        self.assertEqual(self.read("config.json")["tailscale_port"], "41641")
        self.assertEqual(json.loads((self.web / "tailscale3_260.json").read_text())["state"], "success")
        # Nine- and ten-bit snapshots may carry the port too.
        for bits, port in (("010101011", "30000"), ("0101010111", "30001")):
            with self.subTest(bits=bits):
                self.entry("tailscale_config", "261", "web_submit", bits, routes_wire(""), port)
                self.assertEqual(self.read("config.json")["tailscale_port"], port)

    def test_submissions_without_a_port_keep_it(self):
        for args in (("0101010",), ("010101011", routes_wire("")), ("0101010111", routes_wire("")), ("010101011101", routes_wire(""))):
            with self.subTest(width=len(args[0])):
                self.write("config.json", {"tailscale_enable": "0", "tailscale_port": "41641"})
                self.entry("tailscale_config", "262", "web_submit", *args)
                self.assertEqual(self.read("config.json")["tailscale_port"], "41641")

    def test_invalid_port_submissions_are_rejected_before_any_write(self):
        original = {"tailscale_enable": "0", "tailscale_port": "41641"}
        for port in ("1023", "65536", "022893", "abc", " 30000", "$(id)"):
            with self.subTest(port=port):
                self.write("config.json", original)
                self.assertNotEqual(self.entry("tailscale_config", "263", "web_submit", "010101011101", routes_wire(""), port, check=False).returncode, 0)
                self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "invalid_port"})
                self.assertEqual(self.read("config.json"), original)
                self.assertFalse((self.web / "tailscale3_263.json").exists())
        # A seven-bit snapshot never carries more than itself.
        self.assertNotEqual(self.entry("tailscale_config", "264", "web_submit", "0101010", "30000", check=False).returncode, 0)
        self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "invalid_config_snapshot"})
        self.assertNotEqual(self.entry("tailscale_config", "265", "web_submit", "010101011101", routes_wire(""), "30000", "extra", check=False).returncode, 0)
        self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "invalid_config_snapshot"})
        self.assertEqual(self.read("config.json"), original)

    def test_a_taken_port_is_refused_only_when_it_changes(self):
        original = {"tailscale_enable": "0", "tailscale_port": "41641", "tailscale_exit_node": "0"}
        self.write("config.json", original)
        self.write("udp-busy.json", {"30000": "ipv6", "41641": "ipv4 ipv6"})
        self.assertNotEqual(self.entry("tailscale_config", "266", "web_submit", "010001011101", routes_wire(""), "30000", check=False).returncode, 0)
        job = json.loads((self.web / "tailscale3_266.json").read_text())
        self.assertEqual(job["state"], "failed")
        self.assertEqual(job["message"], "UDP 端口 30000 已被其他程序占用，未应用设置；请换一个端口")
        self.assertEqual(self.read("config.json"), original)
        # The current port is held by the service itself: no check.
        self.entry("tailscale_config", "267", "web_submit", "010001011101", routes_wire(""), "41641")
        self.assertEqual(self.read("config.json")["tailscale_exit_node"], "1")
        # A check that gives no answer does not count as a free port.
        self.write("config.json", original)
        self.write("udp-error.json", ["30002"])
        self.assertNotEqual(self.entry("tailscale_config", "269", "web_submit", "010001011101", routes_wire(""), "30002", check=False).returncode, 0)
        job = json.loads((self.web / "tailscale3_269.json").read_text())
        self.assertEqual(job["message"], "无法检查 UDP 端口 30002 是否被占用，未应用设置；请稍后重试")
        self.assertEqual(self.read("config.json"), original)

    def test_a_port_with_trailing_whitespace_is_invalid(self):
        for value in ("30000\n", "30000 ", "30000\t"):
            with self.subTest(value=value):
                self.write("config.json", {"tailscale_enable": "1", "tailscale_port": value})
                self.assertNotEqual(self.shell("ts_config_read", check=False).returncode, 0)

    def test_a_failed_apply_restores_the_previous_port_exactly(self):
        for saved in (None, "41641", "bad", "bad\n"):
            with self.subTest(saved=saved):
                config = {"tailscale_enable": "0", "tailscale_app_connector": "0"}
                if saved is not None:
                    config["tailscale_port"] = saved
                self.write("config.json", config)
                result = self.shell('ts_pid_alive() { return 1; }; ts_restart() { return 1; }; ts_stop() { return 0; }; '
                                    'ID=268; ts_mutation web_submit 100000000101 b64. 30000', check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.read("config.json"), config)
                self.assertFalse((self.run / "config.port.previous").exists())

    def test_status_reports_the_architecture_of_the_installed_core(self):
        for arch, expected in (("arm64", "arm64"), ("arm", "arm"), ("mips", ""), (None, "")):
            with self.subTest(arch=arch):
                descriptor = {"version": "1.104.7", "build": "r2"}
                if arch:
                    descriptor["arch"] = arch
                (self.ks / "tailscale/current/descriptor.json").write_text(json.dumps(descriptor))
                status = json.loads(self.shell("ts_status_json").stdout)
                self.assertEqual(status["core"]["arch"], expected)
                self.assertEqual(status["plugin_version"], (ROOT / "VERSION").read_text().strip())


if __name__ == "__main__":
    unittest.main()
