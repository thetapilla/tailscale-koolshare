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
                  "mv", "readlink", "rm", "sed", "sh", "sleep", "tail", "tr", "uname", "wc", "which")

# The switches of a settings submission, in the order of its snapshot.
SETTINGS = ("enable", "ipv4_enable", "ipv6_enable", "advertise_routes", "accept_routes", "exit_node", "watchdog_enable",
            "accept_dns", "custom_routes_enable", "app_connector", "accept_routes_lan", "app_connector_periodic",
            "proxy_compat", "relay_enable")


def snapshot(*on):
    """The fourteen-bit snapshot with only the named switches on."""
    assert set(on) <= set(SETTINGS), on
    return "".join("1" if name in on else "0" for name in SETTINGS)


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
def json_vars(argv):
    # Same values as json-get, as shell assignments; see vars.go.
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
            val=doc
            for part in field.split('.'):val=val[int(part)] if isinstance(val,list) else val[part]
        except (KeyError,IndexError,ValueError,TypeError):continue
        text=(val if isinstance(val,str) else json.dumps(val,separators=(',',':'))).rstrip('\n').replace('\0','')
        out.append(name+"='"+text.replace("'","'\\''")+"'\n")
    return ''.join(out)
with (root/'calls.jsonl').open('a') as f:f.write(json.dumps([name,args])+'\n')

def break_public_log(log):
    # Another program puts a directory where the page's copy of a job log
    # goes, after the job began.
    if read('break-public-log.json',False):
        job=Path(log).name[len('job-'):-len('.log')]
        public=Path(os.environ['TSKS_WEB'])/('tailscale3_'+job+'.log')
        if public.is_file():public.unlink();public.mkdir()

if name=='dbus':
    data=read('config.json',{})
    if args[0]=='get':
        if read('dbus-unreadable.json','')==args[1]:sys.exit(1)
        print(data.get(args[1],''))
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
        job=os.environ['PUBLISH_JOB_ON_LOCK']
        (Path(os.environ['TSKS_RUN'])/('job-'+json.loads(job)['id']+'.json')).write_text(job)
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
    elif args[0]=='apply-prefs':
        # SOCKET LIST EXIT CONNECTOR ACCEPT DNS RELAY; a successful edit
        # changes the core's connector preference like the real one.
        code=read('apply-prefs-exit.json',0)
        # tailscaled refused the merged preferences and gave its reason.
        if code==5:print('refused '+read('apply-prefs-refusal.json','fixture reason'))
        if code:sys.exit(code)
        value=read('status.json',{})
        value.setdefault('app_connector',{})['advertise']=args[4]=='1'
        write('status.json',value)
        print(read('apply-prefs.json','set '+('off' if args[7]=='off' else 'on')))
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
    elif args[0]=='json-vars':
        sys.stdout.write(json_vars(args[1:]))
    elif args[0]=='status':
        # status SOCKET [--require-ok] [--vars FILE [NAME=FIELD...] [@FILE...]]
        queue=read('status-queue.json',[])
        if queue:value=queue.pop(0);write('status-queue.json',queue)
        else:value=read('status.json',{})
        if value is None:sys.exit(1)
        sample=json.dumps(value)
        rest=args[2:];require=rest[:1]==['--require-ok']
        if require:rest=rest[1:]
        if rest and (rest[0]!='--vars' or len(rest)<2):sys.exit(2)
        if not rest:print(sample)
        if require and value.get('ok') is not True:sys.exit(3)
        if rest:
            Path(rest[1]).write_text(sample+'\n')
            sys.stdout.write(json_vars(['@'+rest[1]]+rest[2:]))
    elif args[0]=='netcheck':
        # SOCKET CLI LOG. The Go suite owns the summary; this writes fixed lines.
        code=read('netcheck-exit.json',0)
        lines={0:['Tailscale 网络探测结果','IPv4：可用，公网地址 192.0.2.10（探测连接在公网上的端口为 41641）'],
               124:['网络探测超时：25 秒内没有完成，请检查联网状态后重试']}.get(code,['网络探测失败：fixture'])
        text='\n'.join(lines)+'\n'
        if args[3]=='-':sys.stdout.write(text)
        else:
            with open(args[3],'a') as dest:dest.write(text)
            break_public_log(args[3])
        sys.exit(code)
    elif args[0]=='peers':
        # SOCKET [NODE_ID]. The Go suite owns the list; this prints a fixed one.
        if read('peers-exit.json',0):sys.exit(1)
        value={'schema':1,'at':1798133000123,'backend_state':'Running','more':0,
               'peers':[{'id':'nAbC1','name':'nas "1"','path':'direct','rx':123,'tx':456}]}
        if len(args)>2:value['ping']={'id':args[2],'ms':31.4}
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
        # One line per port; one port without an answer fails them all.
        if any(port in read('udp-error.json',[]) for port in args[1:]):sys.exit(1)
        # A list holds ports taken in both families; a map names the families.
        busy=read('udp-busy.json',{})
        if isinstance(busy,list):busy={port:'ipv4 ipv6' for port in busy}
        print('\n'.join('busy '+busy[port] if port in busy else 'free' for port in args[1:]))
    elif args[0]=='log':
        if read('log_exit.json',0):sys.exit(1)
        with open(args[1],'a') as dest:
            for line in sys.stdin:dest.write(line);dest.flush()
        break_public_log(args[1])
elif name in ('tailscale','tailscaled'):
    if name=='tailscale' and (any(arg in ('up','login','update') for arg in args) or any(arg.startswith('--reset') for arg in args)):
        (root/'forbidden-cli').write_text(json.dumps(args));sys.exit(99)
    if name=='tailscaled':
        write('daemon-env.json',{key:os.environ.get(key) for key in ('TS_DEBUG_DISABLE_SRC_VALID_MARK','TS_NO_LOGS_NO_SUPPORT')})
    if name=='tailscaled' and os.environ.get('MOCK_DAEMON')=='1':
        import signal,shutil,time
        proc=Path(os.environ['TSKS_PROC'])/str(os.getpid());proc.mkdir(parents=True)
        (proc/'cmdline').write_bytes((sys.argv[0]+'\0'+'\0'.join(args)).encode())
        # Like the kernel's, the command line of an ended process is gone even
        # before its parent reaps it.
        def ended(*_):
            shutil.rmtree(proc,ignore_errors=True);os._exit(0)
        signal.signal(signal.SIGTERM,ended)
        print('mock daemon started',flush=True)
        while True:time.sleep(1)
    if name=='tailscale' and 'netcheck' in args:
        # A report as "netcheck --format=json" prints it, for the real helper.
        print(json.dumps(read('netcheck.json',{'UDP':True,'IPv4':True,'IPv4CanSend':True,'MappingVariesByDestIP':False,
              'PreferredDERP':1,'RegionLatency':{'1':20000000},'RegionV4Latency':{'1':20000000},'GlobalV4':'192.0.2.10:41641'})))
    elif name=='tailscale':
        print(read('cli_output.json',''),end='')
    sys.exit(read('cli_exit.json',0))
elif name=='cru':pass
elif name=='logger':pass
elif name in ('iptables-restore','ip6tables-restore'):
    # iptables-restore --noflush: each table is committed whole or not at all.
    import shlex
    mode=read('iptables-wait.json','legacy');family=name.split('-')[0]
    if args==['--help']:
        if mode=='help-failed':sys.exit(1)
        print('Usage: '+name+' [-b] [-c] [-v] [-t] [-h]'+(' [ --wait=<seconds> ]' if mode in ('wait','seconds') else ''))
        print('\t   [ --noflush ]')
        sys.exit(1)  # the firmware's iptables-restore 1.4 ends its help with 1
    if '-w' in args:
        if mode not in ('wait','seconds'):sys.exit(2)
        args.remove('-w')
    if args!=['--noflush']:raise RuntimeError(args)
    builtin=('INPUT','OUTPUT','FORWARD','PREROUTING','POSTROUTING')
    db=read('firewall.json',{});work=None;key=None
    # Another program, such as a firmware rebuild, removes a rule after the
    # plugin listed the table and before its restore.
    vanish=read('vanish-before-restore.json',None)
    if vanish and vanish['family']==family:
        db[family+':'+vanish['table']][vanish['chain']].remove(vanish['rule'])
        write('firewall.json',db);(root/'vanish-before-restore.json').unlink()
    def refuse(message):print(name+': '+message,file=sys.stderr);sys.exit(1)
    for line in sys.stdin.read().splitlines():
        line=line.strip()
        if not line or line.startswith('#'):continue
        if line.startswith('*'):
            table=line[1:]
            if family=='ip6tables' and table=='nat' and read('nat6-missing.json',False):refuse("can't initialize ip6tables table `nat'")
            if family=='ip6tables' and table=='nat' and read('nat6-busy.json',0)>0:
                write('nat6-busy.json',read('nat6-busy.json',0)-1)
                print('Another app is currently holding the xtables lock.',file=sys.stderr);sys.exit(4)
            if read('restore-fail.json','')==family+':'+table:refuse('commit failed')
            key=family+':'+table;work=json.loads(json.dumps(db.get(key) or {c:[] for c in builtin}))
        elif line.startswith(':'):
            chain=line[1:].split()[0]
            if chain not in builtin:work[chain]=[]
        elif line=='COMMIT':
            db[key]=work;write('firewall.json',db);work=None
        else:
            words=shlex.split(line);op,chain=words[:2];rule=words[2:]
            if read('iptables-fail-once.json','')=='DNAT' and 'DNAT' in rule and not (root/'iptables-restore-failed').exists():
                (root/'iptables-restore-failed').touch();refuse('DNAT target failed')
            if chain not in work:refuse("chain `"+chain+"' does not exist")
            if op=='-F':work[chain]=[]
            elif op=='-X':
                if work[chain] or any(r[r.index('-j')+1:r.index('-j')+2]==[chain] for c in work.values() for r in c if '-j' in r):refuse('chain in use')
                del work[chain]
            elif op=='-A':work[chain].append(rule)
            elif op=='-I':
                position=int(rule[0]) if rule and rule[0].isdigit() else 1
                work[chain].insert(position-1,rule[1:] if rule and rule[0].isdigit() else rule)
            elif op=='-D':
                if rule not in work[chain]:refuse('rule does not exist')
                work[chain].remove(rule)
            elif op=='-C':
                if rule not in work[chain]:refuse('rule does not exist')
            else:raise RuntimeError(words)
    if work is not None:refuse('missing COMMIT')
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
    if name.endswith('-save'):
        if read('iptables-list-exit.json',0) or family in read('save-fail.json',[]):sys.exit(4)
        builtin=('INPUT','OUTPUT','FORWARD','PREROUTING','POSTROUTING')
        daemon=read('daemon-hooks.json',['filter','nat']) if family=='iptables' else []
        if '-t' in sys.argv[1:]:
            if family=='ip6tables' and table=='nat' and read('nat6-missing.json',False):sys.exit(1)
            tables=[table]
        else:tables=sorted({k.split(':',1)[1] for k in db if k.startswith(family+':')}|({'filter','nat'} if family=='iptables' else set()))
        # A table holding a target iptables-save has no library for: the
        # listing stops there, cut short.
        unprintable=[t for t in read('unprintable-tables.json',[]) if t.startswith(family+':')]
        if unprintable and ('-t' not in sys.argv[1:] or family+':'+table in unprintable):
            print('*'+unprintable[0].split(':',1)[1]);print(':INPUT ACCEPT [0:0]');sys.exit(1)
        # A listing that ends well yet lacks a table or a COMMIT.
        malformed=read('save-malformed.json',{})
        for t in tables:
            how=malformed.get(family+':'+t)
            if how=='empty':continue
            chains=db.get(family+':'+t) or {c:[] for c in builtin}
            print('*'+t)
            for chain in chains:print(':'+chain+(' ACCEPT' if chain in builtin else ' -')+' [0:0]')
            for chain,rules in chains.items():
                for rule in rules:print('-A '+chain+' '+' '.join(rule))
            # The daemon's rules, unless a test cleared them as a firmware rebuild would.
            if t in daemon:
                for chain,target in {'filter':[('INPUT','ts-input'),('FORWARD','ts-forward')],'nat':[('POSTROUTING','ts-postrouting')]}.get(t,[]):
                    print('-A '+chain+' -j '+target)
            if how!='no-commit':print('COMMIT')
        sys.exit(0)
    chains=db.setdefault(key,{c:[] for c in ['INPUT','OUTPUT','FORWARD','PREROUTING','POSTROUTING']})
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
        for name in ("dbus", "nvram", "flock", "curl", "cru", "iptables", "ip6tables", "iptables-save", "ip6tables-save",
                     "iptables-restore", "ip6tables-restore", "ip"):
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
        # The kernel parameters as tailscaled 1.98 and later leave them.
        conf = self.base / "proc/sys/net/ipv4/conf/all"
        conf.mkdir(parents=True)
        # A kernel parameter answers only the first read: the shell, which
        # reads a byte at a time, sees the value without its newline.
        (conf / "src_valid_mark").write_text("1")
        (conf / "rp_filter").write_text("1")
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

    def prefs_edits(self):
        """The arguments of every preference edit, by name."""
        names = ("socket", "routes", "exit", "connector", "accept", "dns", "relay")
        return [dict(zip(names, args[1:], strict=True)) for args in self.calls("tsks-helper") if args[0] == "apply-prefs"]

    def fields_read(self):
        """Every JSON field the scripts read through the helper, in order."""
        fields = []
        for args in self.calls("tsks-helper"):
            if args[0] == "json-get":
                fields.append(args[2])
            elif args[0] == "json-vars":
                fields += [arg.split("=", 1)[1] for arg in args[1:] if not arg.startswith("@")]
            elif args[0] == "status" and "--vars" in args:
                rest = args[args.index("--vars") + 2:]
                fields += [arg.split("=", 1)[1] for arg in rest if not arg.startswith("@")]
        return fields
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
        changes = [args for args in self.calls("iptables") if "-S" not in args and args != ["--help"]]
        return changes + [args for args in self.calls("iptables-restore") if args != ["--help"]]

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

    def test_firewall_changes_are_one_bounded_restore_per_family(self):
        self.shell("ts_firewall_apply")
        self.shell("ts_firewall_apply")
        # IPv6 applies its filter rules and the LAN's masquerading separately:
        # a kernel without IPv6 NAT must not stop the filter rules.
        for family, per_apply in (("iptables", 1), ("ip6tables", 2)):
            # The rules go in with iptables-restore; the commands stay unused.
            self.assertEqual(self.calls(family), [])
            restores = self.calls(family + "-restore")
            # The wait option is read from the help once per boot, then cached.
            self.assertEqual(restores.count(["--help"]), 1)
            self.assertEqual([args for args in restores if args != ["--help"]], [["--noflush"]] * 2 * per_apply)
            # Each listing names the two tables the plugin uses.
            self.assertEqual(self.calls(family + "-save"), [["-t", "filter"], ["-t", "nat"]] * 2)
        # Every rule change still has a deadline: the helper is started once per
        # listing or transaction, never once per rule or per table.
        listed = [args for args in self.calls("tsks-helper") if args[0] == "timeout" and args[2] == "sh"]
        self.assertEqual([args[-3] for args in listed], ["iptables-save", "ip6tables-save"] * 2)
        bounded = [args for args in self.calls("tsks-helper") if args[0] == "timeout" and args[2].startswith(("iptables", "ip6tables"))]
        transactions, probes = 2 + 4, 1 + 1
        self.assertEqual(len(bounded), transactions + probes)
        for args in listed + bounded:
            self.assertEqual(args[1], "3" if args[-1] == "--help" else "5")

    def test_firewall_restore_waits_for_the_lock_when_it_can(self):
        for mode in ("wait", "seconds"):
            with self.subTest(mode=mode):
                self.write("iptables-wait.json", mode)
                (self.mock / "calls.jsonl").unlink(missing_ok=True)
                for cache in self.run.glob("restore-wait-*"):
                    cache.unlink()
                self.shell("ts_firewall_apply")
                for family, count in (("iptables", 1), ("ip6tables", 2)):
                    restores = [args for args in self.calls(family + "-restore") if args != ["--help"]]
                    self.assertEqual(restores, [["-w", "--noflush"]] * count)

    def test_unlisted_tables_fall_back_to_bounded_commands(self):
        # A table iptables-save cannot finish, such as one holding a target
        # without its library, is changed one command at a time, as before.
        self.write("save-fail.json", ["iptables", "ip6tables"])
        self.shell("ts_firewall_apply; ts_firewall_apply")
        for family in ("iptables", "ip6tables"):
            calls = self.calls(family)
            self.assertEqual(calls.count(["--help"]), 1)
            self.assertFalse(any("-w" in args for args in calls))
            self.assertEqual([args for args in self.calls(family + "-restore") if args != ["--help"]], [])
        firewall_calls = [args for args in self.calls("tsks-helper") if args[0] == "timeout" and args[2].startswith(("iptables", "ip6tables"))]
        self.assertTrue(firewall_calls)
        for args in firewall_calls:
            self.assertEqual(args[1], "3" if args[-1] == "--help" else "5")
        fw = self.read("firewall.json")
        self.assertEqual(fw["iptables:filter"]["INPUT"], [["-j", "TSKS_INPUT"]])
        self.assertEqual(fw["iptables:nat"]["POSTROUTING"], [["-j", "TSKS_POSTROUTING"]])
        for mode in ("wait", "seconds"):
            with self.subTest(mode=mode):
                self.write("iptables-wait.json", mode)
                (self.mock / "calls.jsonl").unlink(missing_ok=True)
                self.shell("ts_firewall_apply")
                for family in ("iptables", "ip6tables"):
                    calls = [args for args in self.calls(family) if args != ["--help"]]
                    self.assertTrue(calls)
                    self.assertTrue(all(args[0] == "-w" and args[1] != "2" for args in calls))

    def test_a_failed_restore_is_redone_one_command_at_a_time(self):
        self.write("restore-fail.json", "iptables:nat")
        self.shell("ts_firewall_apply")
        fw = self.read("firewall.json")
        self.assertEqual(fw["iptables:nat"]["TSKS_POSTROUTING"], [["-s", "192.168.50.0/24", "-o", "tailscale0", "-j", "MASQUERADE"]])
        self.assertEqual(fw["iptables:filter"]["INPUT"], [["-j", "TSKS_INPUT"]])
        self.assertTrue(self.calls("iptables"))
        self.assertTrue((self.run / "firewall-status.json").exists())

    def test_restore_commits_each_table_whole_and_keeps_other_rules(self):
        foreign = ["-o", "eth0", "-j", "FULLCONENAT"]
        self.write("firewall.json", {"iptables:nat": {"INPUT": [], "OUTPUT": [], "FORWARD": [], "PREROUTING": [],
                   "POSTROUTING": [["-j", "TSKS_POSTROUTING"], ["-j", "FCONE_POST"], ["-j", "TSKS_POSTROUTING"]],
                   "FCONE_POST": [foreign]},
                   "iptables:filter": {"INPUT": [["-i", "lo", "-j", "ACCEPT"], ["-j", "TSKS_INPUT"]], "OUTPUT": [],
                   "FORWARD": [], "PREROUTING": [], "POSTROUTING": [], "TSKS_INPUT": [["-j", "DROP"]]}})
        self.write("config.json", {"tailscale_enable": "1", "tailscale_ipv6_enable": "0"})
        self.shell("ts_firewall_apply")
        restore = (self.run / "restore-iptables").read_text().splitlines()
        self.assertEqual(restore, [
            "*filter", ":TSKS_INPUT - [0:0]", ":TSKS_OUTPUT - [0:0]", ":TSKS_FORWARD - [0:0]",
            # A listed jump is only checked, where it stands.
            "-C INPUT -j TSKS_INPUT", "-I OUTPUT 1 -j TSKS_OUTPUT", "-I FORWARD 1 -j TSKS_FORWARD",
            "-A TSKS_FORWARD -i tailscale0 -o br0 -j ACCEPT", "-A TSKS_FORWARD -i br0 -o tailscale0 -j ACCEPT", "COMMIT",
            "*nat", ":TSKS_POSTROUTING - [0:0]", ":TSKS_PREROUTING - [0:0]",
            "-D POSTROUTING -j TSKS_POSTROUTING", "-D POSTROUTING -j TSKS_POSTROUTING", "-A POSTROUTING -j TSKS_POSTROUTING",
            "-I PREROUTING 1 -j TSKS_PREROUTING",
            "-A TSKS_POSTROUTING -s 192.168.50.0/24 -o tailscale0 -j MASQUERADE",
            "-A TSKS_PREROUTING -i tailscale0 -d 100.64.2.3/32 -j DNAT --to-destination 192.168.50.1", "COMMIT"])
        fw = self.read("firewall.json")
        # The existing jump stays where it was; the old rules are replaced.
        self.assertEqual(fw["iptables:filter"]["INPUT"], [["-i", "lo", "-j", "ACCEPT"], ["-j", "TSKS_INPUT"]])
        self.assertEqual(fw["iptables:filter"]["TSKS_INPUT"], [])
        self.assertEqual(fw["iptables:nat"]["POSTROUTING"], [["-j", "FCONE_POST"], ["-j", "TSKS_POSTROUTING"]])
        self.assertEqual(fw["iptables:nat"]["FCONE_POST"], [foreign])
        # Removal deletes the jumps and chains it listed, nothing else.
        self.shell("ts_firewall_remove")
        fw = self.read("firewall.json")
        self.assertEqual(fw["iptables:nat"]["POSTROUTING"], [["-j", "FCONE_POST"]])
        self.assertEqual(fw["iptables:filter"]["INPUT"], [["-i", "lo", "-j", "ACCEPT"]])
        self.assertNotIn("TSKS_INPUT", fw["iptables:filter"])
        self.assertNotIn("TSKS_POSTROUTING", fw["iptables:nat"])

    def test_another_programs_unprintable_table_hides_neither_filter_nor_nat(self):
        # Only filter and nat are listed: a rule in mangle that iptables-save
        # cannot print neither forces the commands nor hides the daemon rules.
        self.write("unprintable-tables.json", ["iptables:mangle", "ip6tables:raw"])
        self.shell("ts_firewall_apply")
        self.assertEqual([args for args in self.calls("iptables") if args != ["--help"]], [])
        self.assertTrue([args for args in self.calls("iptables-restore") if args != ["--help"]])
        self.assertEqual(self.shell("ts_hooks_read && ts_hook filter INPUT ts-input && echo listed").stdout.strip(), "listed")
        # A table the plugin uses that cannot be listed still counts as unknown.
        self.write("unprintable-tables.json", ["iptables:nat"])
        self.assertNotEqual(self.shell("ts_hooks_read", check=False).returncode, 0)
        # IPv6 NAT may be absent; a nat table the kernel has must be listed.
        self.write("unprintable-tables.json", [])
        self.write("nat6-missing.json", True)
        self.assertEqual(self.shell("ts_save ip6tables && echo saved").stdout.strip(), "saved")
        proc_net = self.base / "proc/net"
        proc_net.mkdir(parents=True, exist_ok=True)
        (proc_net / "ip6_tables_names").write_text("filter\nnat\n")
        self.assertNotEqual(self.shell("ts_save ip6tables", check=False).returncode, 0)

    def test_a_listing_missing_a_table_or_a_commit_is_never_used(self):
        for malformed in ({"iptables:nat": "empty"}, {"iptables:filter": "no-commit"}, {"iptables:nat": "no-commit"}):
            with self.subTest(malformed=malformed):
                self.write("save-malformed.json", malformed)
                self.assertNotEqual(self.shell("ts_save iptables", check=False).returncode, 0)
                self.assertFalse((self.run / "save-iptables").exists())
        self.write("save-malformed.json", {})
        self.assertEqual(self.shell("ts_save iptables && echo saved").stdout.strip(), "saved")

    def test_a_jump_removed_after_the_listing_is_put_back_by_the_commands(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_ipv6_enable": "0"})
        self.shell("ts_firewall_apply")
        self.assertIn(["-j", "TSKS_INPUT"], self.read("firewall.json")["iptables:filter"]["INPUT"])
        # The jump goes between the listing and the restore: the restore's
        # check fails as a whole, and the commands read the table again.
        self.write("vanish-before-restore.json", {"family": "iptables", "table": "filter", "chain": "INPUT", "rule": ["-j", "TSKS_INPUT"]})
        (self.mock / "calls.jsonl").unlink(missing_ok=True)
        self.shell("ts_firewall_apply")
        self.assertFalse((self.mock / "vanish-before-restore.json").exists())
        self.assertIn(["-j", "TSKS_INPUT"], self.read("firewall.json")["iptables:filter"]["INPUT"])
        self.assertTrue([args for args in self.calls("iptables") if args[:2] == ["-I", "INPUT"] or args[2:4] == ["-I", "INPUT"]])

    def test_a_rule_removed_above_a_listed_jump_keeps_the_jump_ahead_of_the_rest(self):
        # Another program removes the rule above the jump between the listing
        # and the restore: the jump keeps its place ahead of the final DROP.
        self.write("firewall.json", {"iptables:filter": {"INPUT": [["-i", "lo", "-j", "ACCEPT"], ["-j", "TSKS_INPUT"], ["-j", "DROP"]],
                   "OUTPUT": [], "FORWARD": [], "PREROUTING": [], "POSTROUTING": [], "TSKS_INPUT": []}})
        self.write("config.json", {"tailscale_enable": "1", "tailscale_ipv6_enable": "0"})
        self.write("vanish-before-restore.json", {"family": "iptables", "table": "filter", "chain": "INPUT", "rule": ["-i", "lo", "-j", "ACCEPT"]})
        self.shell("ts_firewall_apply")
        self.assertFalse((self.mock / "vanish-before-restore.json").exists())
        self.assertEqual(self.read("firewall.json")["iptables:filter"]["INPUT"], [["-j", "TSKS_INPUT"], ["-j", "DROP"]])
        self.assertEqual([args for args in self.calls("iptables") if args != ["--help"]], [])

    def test_firewall_failed_help_probe_does_not_guess_options_or_mutate(self):
        self.write("iptables-wait.json", "help-failed")
        self.assertNotEqual(self.shell("ts_chain iptables filter INPUT TSKS_INPUT", check=False).returncode, 0)
        self.assertEqual(self.calls("iptables"), [["--help"]])
        self.assertFalse((self.mock / "firewall.json").exists())

    def test_firewall_idempotence_scoping_and_fullcone_preservation(self):
        foreign = ["-m", "comment", "--comment", "tailscale_rule", "-j", "FULLCONENAT"]
        unrelated = ["-m", "comment", "--comment", "different_tag", "-j", "MASQUERADE"]
        self.write("firewall.json", {"iptables:nat": {"INPUT": [], "OUTPUT": [], "FORWARD": [],
                   "PREROUTING": [], "POSTROUTING": [foreign, unrelated]}})
        self.write("config.json", {"tailscale_enable": "1", "tailscale_ipv4_enable": "0"})
        self.shell("ts_firewall_apply; ts_firewall_apply")
        fw = self.read("firewall.json")
        self.assertIn(foreign, fw["iptables:nat"]["POSTROUTING"])
        self.assertIn(unrelated, fw["iptables:nat"]["POSTROUTING"])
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
        self.assertEqual(self.prefs_edits(), [])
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
        self.assertEqual(self.prefs_edits(), [])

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
        # The helper's one masked edit leaves every other preference alone;
        # its fields are checked in cmd/tsks-helper/prefs_test.go.
        self.assertEqual([edit["dns"] for edit in self.prefs_edits()], ["0"])
        self.assertEqual(self.calls("tailscale"), [])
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
                    edits = self.prefs_edits()
                    self.assertEqual(len(edits), 1)
                    self.assertEqual((edits[0]["socket"], edits[0]["exit"], edits[0]["connector"], edits[0]["dns"], edits[0]["relay"]),
                                     (str(self.run / "tailscaled.sock"), "1", "0", "0", "off"))
                    self.assertEqual(self.calls("tailscale"), [])
                    sequence = [json.loads(line) for line in (self.mock / "calls.jsonl").read_text().splitlines()]
                    connect = [i for i, (name, argv) in enumerate(sequence) if name == "tsks-helper" and argv[0] == "connect"]
                    self.assertEqual(len(connect), 1 if startup == "manual" else 0)
                    if connect:
                        set_index = next(i for i, (name, argv) in enumerate(sequence) if name == "tsks-helper" and argv[0] == "apply-prefs")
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
                self.assertEqual(self.prefs_edits(), [])
                self.assertFalse(any(args[0] == "connect" for args in self.calls("tsks-helper")))
        self.assertFalse(any(args[0] != "get" for args in self.calls("dbus")))
        self.assertTrue(self.calls("cru"))
        self.assertTrue(self.calls("iptables-restore"))

    def test_dns_setting_is_applied_for_new_and_existing_identities(self):
        for have_key in (False, True):
            for setting in ("0", "1"):
                with self.subTest(have_key=have_key, setting=setting):
                    (self.mock / "calls.jsonl").unlink(missing_ok=True)
                    self.write("status.json", dict(self.status, have_node_key=have_key))
                    self.write("config.json", {"tailscale_enable": "1", "tailscale_accept_dns": setting})
                    self.shell("ts_pid_alive() { return 0; }; ts_start automatic")
                    self.assertEqual([edit["dns"] for edit in self.prefs_edits()], [setting])
                    self.assertFalse(any(args[0] == "connect" for args in self.calls("tsks-helper")))

    def test_advertised_routes_merge_lan_and_custom_without_duplicates(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_custom_routes_enable": "1",
            "tailscale_custom_routes": "119.188.240.179/32,192.168.50.0/24,2001:0DB8:0:0::/64,119.188.240.179/32"})
        self.shell("ts_pid_alive() { return 0; }; ts_start")
        self.assertEqual(self.prefs_edits()[0]["routes"], "192.168.50.0/24,119.188.240.179/32,2001:db8::/64")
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
        self.assertEqual(self.prefs_edits()[0]["routes"], "192.168.50.0/24," + ",".join(routes))
        self.assertIn("已宣告 33 条网段", (self.run / "events.log").read_text())

    def test_custom_routes_work_without_reading_lan_configuration(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_advertise_routes": "0",
            "tailscale_custom_routes_enable": "1", "tailscale_custom_routes": "119.188.240.179/32,2001:db8::/64"})
        self.write("nvram.json", {})
        self.shell("ts_pid_alive() { return 0; }; ts_lan() { return 99; }; ts_start")
        self.assertEqual(self.prefs_edits()[0]["routes"], "119.188.240.179/32,2001:db8::/64")

    def test_disabled_custom_routes_are_retained_but_not_advertised(self):
        original = {"tailscale_enable": "1", "tailscale_advertise_routes": "0",
            "tailscale_custom_routes_enable": "0", "tailscale_custom_routes": "119.188.240.179/32", "tailscale_app_connector": "0"}
        self.write("config.json", original)
        self.shell("ts_pid_alive() { return 0; }; ts_start")
        self.assertEqual(self.prefs_edits()[0]["routes"], "")
        self.assertEqual(self.read("config.json"), original)

    def test_corrupt_saved_routes_block_start_even_when_disabled(self):
        for value in ("192.168.60.1/24", "119.188.240.179/32\n", "119.188.240.179/32\nother=value"):
            with self.subTest(value=value):
                self.write("config.json", {"tailscale_enable": "1", "tailscale_custom_routes_enable": "0",
                                          "tailscale_custom_routes": value})
                result = self.shell("ts_pid_alive() { return 0; }; ts_start", check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.prefs_edits(), [])
                self.assertEqual(self.calls("tailscale"), [])
                self.assertEqual(self.calls("tailscaled"), [])
                self.assertIn("设置值无效", (self.run / "events.log").read_text())

    def test_unchanged_custom_routes_are_validated_once(self):
        # The page reads the settings every few seconds while it is open.
        config = {"tailscale_enable": "1", "tailscale_custom_routes_enable": "1",
                  "tailscale_custom_routes": "119.188.240.179/32,2001:0DB8:0:0::/64"}
        read = 'ts_config_read && printf "%s" "$CUSTOM_ROUTES"'
        validations = lambda: len([args for args in self.calls("tsks-helper") if args[0] == "routes"])
        self.write("config.json", config)
        for expected in (1, 0, 0):
            (self.mock / "calls.jsonl").unlink(missing_ok=True)
            self.assertEqual(self.shell(read).stdout, "119.188.240.179/32,2001:db8::/64")
            self.assertEqual(validations(), expected)
        # A changed list is validated again, and a corrupt one every time.
        for value, result in (("119.188.240.179/32", "119.188.240.179/32"), ("119.188.240.179/32\n", None),
                              ("119.188.240.179/32\n", None)):
            with self.subTest(value=value):
                (self.mock / "calls.jsonl").unlink(missing_ok=True)
                self.write("config.json", dict(config, tailscale_custom_routes=value))
                output = self.shell(read, check=False)
                self.assertEqual(output.stdout if output.returncode == 0 else None, result)
                self.assertEqual(validations(), 1)
        # A cache cut short, such as by a full /tmp, is no match: a list it
        # would have widened is validated again.
        self.write("config.json", dict(config, tailscale_custom_routes="119.188.240.179/32"))
        (self.run / "routes-valid").write_text("119.188.240.179/32,2001:db8::/64\n119.188.240.179/32")
        (self.mock / "calls.jsonl").unlink(missing_ok=True)
        self.assertEqual(self.shell(read).stdout, "119.188.240.179/32")
        self.assertEqual(validations(), 1)
        self.assertEqual((self.run / "routes-valid").read_text(), "119.188.240.179/32\n119.188.240.179/32\n")
        self.assertEqual(list(self.run.glob(".routes-valid.*")), [])
        # Each writer fills a file of its own, never a name another one holds.
        (self.run / "routes-valid").unlink()
        (self.run / "routes-valid.new").mkdir()
        self.assertEqual(self.shell(read).stdout, "119.188.240.179/32")
        self.assertEqual((self.run / "routes-valid").read_text(), "119.188.240.179/32\n119.188.240.179/32\n")
        self.assertEqual(list(self.run.glob(".routes-valid.*")), [])

    def test_route_status_is_copied_as_one_structured_object(self):
        routes = {"advertised": ["119.188.240.179/32", "2001:db8::/64"], "primary": ["119.188.240.179/32"]}
        self.write("status.json", dict(self.status, routes=routes))
        result = json.loads(self.shell("ts_status_json").stdout)
        self.assertEqual(result["routes"], routes)
        fields = self.fields_read()
        self.assertEqual(fields.count("routes"), 1)
        self.assertFalse(any(field.startswith("routes.") for field in fields))
        self.write("status.json", None)
        self.assertEqual(json.loads(self.shell("ts_status_json").stdout)["routes"], {"advertised": [], "primary": []})

    def test_the_saved_connector_setting_is_applied_and_never_written_back(self):
        for value in ("0", "1"):
            with self.subTest(value=value):
                (self.mock / "calls.jsonl").unlink(missing_ok=True)
                self.write("config.json", {"tailscale_enable": "1", "tailscale_app_connector": value})
                self.write("status.json", dict(self.status, app_connector={"advertise": value == "1"}))
                self.write("apply-prefs.json", "keep off")
                self.shell("ts_pid_alive() { return 0; }; ts_start")
                self.assertEqual([args for args in self.calls("dbus") if args[0] != "get"], [])
                self.assertFalse(any(args[0] == "appc-prime" for args in self.calls("tsks-helper")))
                self.assertEqual([e["connector"] for e in self.prefs_edits()], [value])
        # An unset key is off, whatever the core was last told.
        self.write("config.json", {"tailscale_enable": "1"})
        self.write("status.json", dict(self.status, app_connector={"advertise": True}))
        (self.mock / "calls.jsonl").unlink(missing_ok=True)
        self.shell("ts_pid_alive() { return 0; }; ts_start")
        self.assertEqual([e["connector"] for e in self.prefs_edits()], ["0"])
        self.assertEqual([args for args in self.calls("dbus") if args[0] != "get"], [])

    def test_one_preference_edit_gets_the_managed_routes_and_its_result_drives_priming(self):
        for result in ("keep off", "set off", "keep unsupported", "set unsupported"):
            with self.subTest(result=result):
                (self.mock / "calls.jsonl").unlink(missing_ok=True)
                self.write("config.json", {"tailscale_enable": "1", "tailscale_app_connector": "1", "tailscale_exit_node": "1"})
                self.write("status.json", dict(self.status, app_connector={"advertise": True}))
                self.write("apply-prefs.json", result)
                self.shell("ts_pid_alive() { return 0; }; ts_start")
                self.assertEqual(self.calls("tailscale"), [])
                self.assertEqual([(e["socket"], e["routes"], e["exit"], e["connector"], e["relay"]) for e in self.prefs_edits()],
                                 [(str(self.run / "tailscaled.sock"), "192.168.50.0/24", "1", "1", "off")])
                prime = [a for a in self.calls("tsks-helper") if a[0] == "appc-prime"]
                self.assertEqual(len(prime), 1 if result.startswith("set ") else 0)

    def test_first_connector_enable_primes_even_without_route_edit(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_app_connector": "1"})
        self.write("apply-prefs.json", "keep off")
        self.shell("ts_pid_alive() { return 0; }; ts_start")
        self.assertEqual(len([a for a in self.calls("tsks-helper") if a[0] == "appc-prime"]), 1)

    def test_disabled_connector_never_primes_and_preference_edit_errors_fail_start(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_app_connector": "0"})
        self.shell("ts_pid_alive() { return 0; }; ts_start")
        self.assertFalse(any(a[0] == "appc-prime" for a in self.calls("tsks-helper")))
        for exit_code, output, message in ((3, "", "无法读取核心当前的设置，未应用设置"),
                                           (4, "", "无法应用 Tailscale 设置，请检查本机服务状态"),
                                           (1, "", "无法应用 Tailscale 设置，请检查本机服务状态"),
                                           (0, "unexpected", "无法确认 Tailscale 设置的结果，请查看诊断摘要")):
            with self.subTest(exit_code=exit_code, output=output):
                (self.mock / "calls.jsonl").unlink(missing_ok=True)
                (self.run / "events.log").unlink(missing_ok=True)
                self.write("apply-prefs-exit.json", exit_code)
                self.write("apply-prefs.json", output)
                self.assertNotEqual(self.shell("ts_pid_alive() { return 0; }; ts_start", check=False).returncode, 0)
                self.assertEqual(len(self.prefs_edits()), 1)
                self.assertFalse(any(a[0] in ("connect", "appc-prime") for a in self.calls("tsks-helper")))
                self.assertEqual(self.calls("iptables-restore"), [])
                self.assertIn(message, (self.run / "events.log").read_text())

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
        fields = self.fields_read()
        self.assertEqual(fields.count("app_connector"), 1)
        self.assertFalse(any(a[0] in ("appc-current", "appc-prime", "apply-prefs") for a in self.calls("tsks-helper")))
        self.write("status.json", None)
        unknown = json.loads(self.shell("ts_status_json").stdout)["app_connector"]
        self.assertIsNone(unknown["advertise"])
        self.assertTrue(unknown["error"])

    def test_boot_entry_is_a_manual_start_that_connects_a_device_not_connected(self):
        # The firmware runs init.d/S96tailscale.sh with no argument at boot.
        boot = [SHELL, str(ROOT / "plugin/init.d/S96tailscale.sh")]
        self.env["MOCK_DAEMON"] = "1"
        try:
            # The second boot finds the daemon still running and keeps it.
            for status, connects, daemons in ((dict(self.status, want_running=False, backend_state="Stopped"), True, 1),
                                              (dict(self.status, want_running=True, backend_state="Running"), False, 0)):
                with self.subTest(backend=status["backend_state"]):
                    (self.mock / "calls.jsonl").unlink(missing_ok=True)
                    self.write("status.json", status)
                    result = subprocess.run(boot, env=self.env, text=True, capture_output=True, timeout=60)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(len(self.calls("tailscaled")), daemons)
                    helper = [args[0] for args in self.calls("tsks-helper")]
                    self.assertEqual(helper.count("connect"), 1 if connects else 0)
                    if connects:
                        self.assertLess(helper.index("apply-prefs"), helper.index("connect"))
        finally:
            pidfile = self.run / "tailscaled.pid"
            if pidfile.exists():
                try:os.kill(int(pidfile.read_text()), 15)
                except ProcessLookupError:pass

    def test_running_manual_start_does_not_connect(self):
        self.shell("ts_pid_alive() { return 0; }; ts_start manual")
        self.assertEqual(len(self.prefs_edits()), 1)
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
        self.assertEqual(len(self.prefs_edits()), 1)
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

    def test_an_attempt_that_cannot_be_recorded_is_not_made(self):
        # A write that fails leaves an empty file, and with it no limit.
        self.write("status.json", None)
        (self.run / "started-at").write_text("10000")
        ledger = self.ks / "configs/tailscale/watchdog-ledger"
        ledger.write_text("5000\n")
        attempt = ("ts_now() { echo 10320; }; ts_pid_alive() { return 1; }; ts_restart() { mkdir \"$RUN/restarted\"; }; "
                   "ts_watch_confirm() { trap '' XFSZ; ulimit -f 0; }; ts_lock; ts_watchdog_run")
        for lost in (True, False):
            (self.run / "watchdog-state").write_text("failures=2\ncontrol_since=0\n")
            self.shell(attempt if lost else attempt.replace("trap '' XFSZ; ulimit -f 0", "return 0"), check=False)
            self.assertEqual((ledger.read_text(), (self.run / "restarted").exists()),
                             ("5000\n", False) if lost else ("5000\n10320\n", True))
        # What another program left under the temporary name is not written
        # through: a link to the identity would end up holding a time.
        identity = ledger.with_name("tailscaled.state")
        identity.write_text("identity")
        for leave in (lambda path: path.symlink_to(identity), lambda path: os.link(identity, path), os.mkfifo):
            (self.run / "restarted").rmdir()
            leave(ledger.with_name("watchdog-ledger.new"))
            ledger.write_text("5000\n")
            (self.run / "watchdog-state").write_text("failures=2\ncontrol_since=0\n")
            self.shell(attempt.replace("trap '' XFSZ; ulimit -f 0", "return 0"), check=False)
            self.assertEqual((ledger.read_text(), identity.read_text(), (self.run / "restarted").exists()), ("5000\n10320\n", "identity", True))
        # A directory in the place of either file.
        (self.run / "restarted").rmdir()
        for name in ("watchdog-ledger.new", "watchdog-ledger"):
            path = ledger.with_name(name)
            path.unlink(missing_ok=True)
            path.mkdir()
            (self.run / "watchdog-state").write_text("failures=2\ncontrol_since=0\n")
            self.shell(attempt.replace("trap '' XFSZ; ulimit -f 0", "return 0").replace("10320", "99000"), check=False)
            self.assertFalse((self.run / "restarted").exists(), name)
            shutil.rmtree(path)

    def test_a_restart_never_drops_the_minute_task(self):
        # The task is what tries again after a restart that failed or was cut
        # short, so only stopping the service removes it.
        self.write("config.json", {"tailscale_enable": "1", "tailscale_app_connector": "1"})
        self.write("dbus-unreadable.json", "tailscale_app_connector")
        self.assertNotEqual(self.shell("ts_lock; ts_restart", check=False).returncode, 0)
        self.assertEqual(self.calls("cru"), [])
        self.write("dbus-unreadable.json", "")
        # A start registers it over the one in place, without removing that first.
        self.shell("ts_pid_alive() { return 0; }; ts_lock; ts_start")
        self.assertEqual(self.calls("cru"), [["a", "tailscale_watchdog", f"* * * * * {self.ks}/scripts/tailscale_watchdog"]])
        self.shell("ts_lock; ts_stop")
        self.assertEqual(self.calls("cru")[1:], [["d", "tailscale_watchdog"]])
        # A service that is off has none.
        self.write("config.json", {"tailscale_enable": "0"})
        self.shell("ts_lock; ts_start")
        self.assertEqual(self.calls("cru")[2:], [["d", "tailscale_watchdog"]])

    def test_a_new_start_forgets_the_failures_of_the_last_one(self):
        (self.run / "watchdog-state").write_text("failures=2\ncontrol_since=9000\n")
        self.env["MOCK_DAEMON"] = "1"
        try:
            self.shell("ts_lock; ts_start; ts_unlock")
        finally:
            self.end_mock_daemon()
        self.assertFalse((self.run / "watchdog-state").exists())

    def test_the_minute_task_stops_a_service_that_was_turned_off(self):
        # A submission cut short after it saved "off". It may have been
        # exchanging the two ports, which leaves settings that are invalid.
        for others in ({}, {"tailscale_relay_enable": "1", "tailscale_port": "22913", "tailscale_relay_port": "22913"}):
            self.write("config.json", dict(others, tailscale_enable="0"))
            for alive, stopped in ((True, 1), (False, 0)):
                self.shell(f"ts_pid_alive() {{ return {0 if alive else 1}; }}; ts_stop() {{ echo stop >>\"$RUN/recoveries\"; }}; ts_lock; ts_watchdog_run")
                self.assertEqual(self.recoveries(), stopped)
                (self.run / "recoveries").unlink(missing_ok=True)
        # A switch that cannot be read is not off.
        self.write("dbus-unreadable.json", "tailscale_enable")
        self.shell('ts_pid_alive() { return 0; }; ts_stop() { echo stop >>"$RUN/recoveries"; }; ts_lock; ts_watchdog_run', check=False)
        self.assertEqual(self.recoveries(), 0)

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

    def test_status_encodes_text_and_reaches_the_software_center(self):
        self.write("status.json", dict(self.status, health_messages=['safe "quoted" message\nnext line']))
        (self.ks / "tailscale/current/descriptor.json").write_text('{"version":"1.102.4"}')
        (self.ks / "tailscale/available.json").write_text('{"version":"1.104.0"}')
        status = json.loads(self.entry("tailscale_fettle").stdout)
        self.assertEqual(status["core"], {"installed": "1.102.4", "installed_build": "", "available": "", "available_build": "", "update_available": False, "previous": "", "previous_build": "", "can_rollback": False, "can_cleanup": False, "keep_previous": True, "arch": ""})
        self.assertEqual(status["health_messages"], ['safe "quoted" message\nnext line'])
        self.entry("tailscale_fettle", "123456789012345")
        self.assertEqual(self.read("reply.json")["plugin_version"], (ROOT / "VERSION").read_text().strip())

    def traffic(self, rx, tx):
        statistics = self.base / "sys/class/net/tailscale0/statistics"
        statistics.mkdir(parents=True, exist_ok=True)
        (statistics / "rx_bytes").write_text(rx)
        (statistics / "tx_bytes").write_text(tx)

    def process(self, pid, name, rss, *command):
        """A process as /proc shows it. The daemon's must be alive: the scripts check."""
        proc = self.base / "proc" / str(pid)
        proc.mkdir(parents=True, exist_ok=True)
        (proc / "cmdline").write_bytes(b"\0".join(part.encode() for part in command))
        lines = [f"Name:\t{name}", "Umask:\t0077", "State:\tS (sleeping)", "VmPeak:\t 1249088 kB"]
        if rss is not None:
            lines.append(f"VmRSS:\t{rss:8d} kB")
        (proc / "status").write_text("\n".join([*lines, "Threads:\t14"]) + "\n")

    def daemon_process(self, rss):
        self.process(os.getpid(), "tailscaled", rss, str(self.ks / "tailscale/current/tailscaled"), f"--socket={self.run}/tailscaled.sock")
        (self.run / "tailscaled.pid").write_text(f"{os.getpid()}\n")

    def test_status_reports_addresses_traffic_the_lan_and_memory(self):
        self.traffic("12000000000000", "999")
        self.daemon_process(58360)
        helper = str(self.ks / "bin/tsks-helper")
        self.process(4242, "tsks-helper", 8200, helper, "log", str(self.run / "daemon.log"), "65536")
        (self.run / "logger.pid").write_text("4242\n")
        status = json.loads(self.entry("tailscale_fettle").stdout)
        self.assertEqual(status["ips"], ["100.64.2.3", "fd7a:115c:a1e0::123"])
        self.assertEqual(status["traffic"], {"rx": 12000000000000, "tx": 999})
        self.assertEqual(status["lan"], "192.168.50.0/24")
        self.assertEqual(status["memory_kb"], 66560)
        # A process ID the log process no longer has may be anyone's, also
        # another helper's.
        for name, *argv in (("httpd", "httpd"), ("tsks-helper", helper, "peers", str(self.run / "tailscaled.sock")),
                            ("sh", "sh", "-c", f"{helper} log {self.run}/daemon.log 65536")):
            self.process(4242, name, 9999, *argv)
            self.assertEqual(json.loads(self.entry("tailscale_fettle").stdout)["memory_kb"], 58360)
        # Without the daemon's own figure the rest says nothing.
        self.process(4242, "tsks-helper", 8200, helper, "log", str(self.run / "daemon.log"), "65536")
        self.daemon_process(None)
        self.assertIsNone(json.loads(self.entry("tailscale_fettle").stdout)["memory_kb"])
        self.daemon_process(58360)
        (self.run / "logger.pid").unlink()
        self.assertEqual(json.loads(self.entry("tailscale_fettle").stdout)["memory_kb"], 58360)

    def test_status_says_unknown_for_what_it_cannot_read(self):
        # The service is off: no device, no daemon, no sample.
        self.write("status.json", None)
        self.write("nvram.json", {"lan_ipaddr": "", "lan_netmask": ""})
        status = json.loads(self.entry("tailscale_fettle").stdout)
        self.assertEqual((status["ips"], status["traffic"], status["lan"], status["memory_kb"]), ([], None, "", None))
        self.write("status.json", dict(self.status, ips=None))
        for rx, tx in (("", "5"), ("5", "abc"), ("-1", "5")):
            with self.subTest(rx=rx, tx=tx):
                self.traffic(rx, tx)
                status = json.loads(self.entry("tailscale_fettle").stdout)
                self.assertEqual((status["ips"], status["traffic"]), ([], None))
        # A process that is not the daemon, and one that already ended.
        self.process(os.getpid(), "httpd", 5000, "httpd")
        (self.run / "tailscaled.pid").write_text(f"{os.getpid()}\n")
        self.assertIsNone(json.loads(self.entry("tailscale_fettle").stdout)["memory_kb"])
        self.daemon_process(None)
        self.assertIsNone(json.loads(self.entry("tailscale_fettle").stdout)["memory_kb"])

    def test_one_unreadable_setting_does_not_turn_the_service_off_on_the_page(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "1", "tailscale_app_connector": "1"})
        self.write("config.json", dict(self.read("config.json"), tailscale_proxy_compat="1", tailscale_relay_enable="1"))
        shown = {"tailscale_enable": lambda s: s["enabled"], "tailscale_watchdog_enable": lambda s: s["watchdog"]["enabled"],
                 "tailscale_proxy_compat": lambda s: s["proxy_compat"]["enabled"], "tailscale_relay_enable": lambda s: s["relay"]["enabled"]}
        for unreadable in ("tailscale_app_connector", "tailscale_ipv4_enable", *shown):
            with self.subTest(unreadable=unreadable):
                self.write("dbus-unreadable.json", unreadable)
                status = json.loads(self.entry("tailscale_fettle").stdout)
                self.assertEqual({key: read(status) for key, read in shown.items()}, {key: None if key == unreadable else True for key in shown})
                self.assertEqual((status["error"], status["backend_state"]), ("invalid_configuration", "Running"))

    def test_a_status_read_starts_one_helper_process(self):
        # The compressed helper takes 0.2-0.3 s to start on a router; the page
        # polls the status all the time it is open.
        self.traffic("5\n", "7\n")
        self.daemon_process(58360)
        (self.ks / "tailscale/available.json").write_text('{"version":"1.106.3","build":"r3","arch":"arm64"}')
        self.entry("tailscale_fettle", "123456789012345")
        self.assertEqual([args[0] for args in self.calls("tsks-helper")], ["status"])
        self.assertEqual(self.read("reply.json")["traffic"], {"rx": 5, "tx": 7})

    def test_the_device_list_is_one_helper_start_without_a_lock_or_a_task(self):
        # Another operation holds the lock: the list changes nothing, so it is read all the same.
        source = '. "$TSKS_ROOT/scripts/tailscale_lib.sh"; ts_init; ts_lock; echo locked; read done'
        holder = subprocess.Popen([SHELL, "-c", source], env=self.env, text=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            for args, ping in (((), None), (("nAbC1",), {"id": "nAbC1", "ms": 31.4})):
                with self.subTest(args=args):
                    (self.mock / "calls.jsonl").unlink(missing_ok=True)
                    self.entry("tailscale_peers", "1234", *args)
                    self.assertEqual(self.calls("tsks-helper"), [["peers", str(self.run / "tailscaled.sock"), *args]])
                    reply = self.read("reply.json")
                    self.assertEqual(reply["peers"], [{"id": "nAbC1", "name": 'nas "1"', "path": "direct", "rx": 123, "tx": 456}])
                    self.assertEqual(reply.get("ping"), ping)
        finally:
            holder.communicate("done\n", timeout=5)
        self.assertEqual(list(self.web.glob("*")) if self.web.exists() else [], [])
        self.assertEqual(list(self.run.glob("job-*")), [])
        self.assertEqual(self.events(), "")

    def test_the_device_list_refuses_odd_node_ids_and_says_when_it_cannot_be_read(self):
        for node in ("../x", "n A", "$(id)", "n" * 65, "-h", "n1;id"):
            with self.subTest(node=node):
                (self.mock / "calls.jsonl").unlink(missing_ok=True)
                self.assertNotEqual(self.entry("tailscale_peers", "1235", node, check=False).returncode, 0)
                self.assertEqual(self.read("reply.json"), {"schema": 1, "error": "invalid_action"})
                self.assertEqual(self.calls("tsks-helper"), [])
        self.assertNotEqual(self.entry("tailscale_peers", "1237", "nAbC1", "extra", check=False).returncode, 0)
        self.assertEqual(self.read("reply.json"), {"schema": 1, "error": "invalid_action"})
        self.assertEqual(self.calls("tsks-helper"), [])
        self.write("peers-exit.json", 1)
        self.entry("tailscale_peers", "1236")
        self.assertEqual(self.read("reply.json"), {"schema": 1, "error": "local_api_unavailable"})

    def helper_starts(self, action):
        """The helper processes one action starts, named by subcommand."""
        (self.mock / "calls.jsonl").unlink(missing_ok=True)
        action()
        return [args[0] if args[0] != "timeout" else "timeout " + Path(args[2]).name
                for args in self.calls("tsks-helper")]

    def applied_with_lan6(self):
        self.write("lan6.json", {"br0": ["2001:db8:1:2::1/64"]})
        self.shell("ts_lock; ts_firewall_apply; ts_unlock")
        self.tick(19000)

    # Budgets as measured; each start takes 0.2-0.3 s on a router.
    def test_healthy_watchdog_tick_starts_at_most_four_helper_processes(self):
        # One LocalAPI sample, then the policy rules and both firewall families.
        self.applied_with_lan6()
        starts = self.helper_starts(lambda: self.tick(20000))
        self.assertLessEqual(len(starts), 4, starts)
        # The rules that keep the LAN off remote routes: a listing per family.
        self.write("config.json", dict(self.read("config.json"), tailscale_accept_routes_lan="0"))
        self.shell("ts_lock; ts_firewall_apply")
        starts = self.helper_starts(lambda: self.tick(20060))
        self.assertLessEqual(len(starts), 6, starts)

    def test_nat_event_starts_at_most_nine_helper_processes(self):
        self.applied_with_lan6()
        starts = self.helper_starts(lambda: self.entry("tailscale_config", "start_nat"))
        self.assertLessEqual(len(starts), 9, starts)

    def test_applying_settings_while_running_starts_at_most_twenty_four_helper_processes(self):
        # The page's own submission, with the service running: the daemon is
        # stopped and started again, as on a router.
        self.env["MOCK_DAEMON"] = "1"
        try:
            self.write("lan6.json", {"br0": ["2001:db8:1:2::1/64"]})
            self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "1", "tailscale_app_connector": "0"})
            self.shell("ts_lock; ts_start; ts_unlock")
            self.tick(19000)
            starts = self.helper_starts(lambda: self.entry("tailscale_config", "123456", "web_submit", "11111010001010", routes_wire("")))
            self.assertEqual(json.loads((self.web / "tailscale3_123456.json").read_text())["state"], "success")
            self.assertLessEqual(len(starts), 24, starts)
            # A new daemon was started, with one preference edit and no CLI.
            self.assertEqual((starts.count("udp-free"), starts.count("apply-prefs")), (1, 1))
            self.assertEqual(self.calls("tailscale"), [])
        finally:
            self.end_mock_daemon()

    def test_diagnostics_with_everything_to_show_start_at_most_seven_helper_processes(self):
        # As on a router in use: events, a service log, and the core's policy
        # rules in both families. Each passes the log's redaction once.
        self.applied_with_lan6()
        self.write("ip-rules.json", {"-4": self.TAILSCALE_RULES, "-6": self.TAILSCALE_RULES})
        (self.run / "events.log").write_text("2026-11-18T10:00:00Z 服务已停止，连接身份已保留\n")
        (self.run / "daemon.log").write_text("magicsock: started\n")
        starts = self.helper_starts(lambda: self.entry("tailscale_diagnostics", "000555"))
        self.assertGreaterEqual(len(starts), 5, starts)
        self.assertLessEqual(len(starts), 7, starts)

    def test_job_progress_is_published_without_the_helper(self):
        self.shell('ts_job_begin 000777 && ts_job_write running checking "正在检查：中文 消息" && '
                   'ts_job_log "第一行" && ts_job_log "第二行"')
        self.assertEqual(self.calls("tsks-helper"), [])
        job = json.loads((self.web / "tailscale3_000777.json").read_text())
        self.assertEqual((job["state"], job["phase"], job["message"]), ("running", "checking", "正在检查：中文 消息"))
        lines = (self.web / "tailscale3_000777.log").read_text().splitlines()
        self.assertEqual([line.split(" ", 1)[1] for line in lines], ["已接收操作请求", "第一行", "第二行"][-len(lines):])
        for name in ("tailscale3_000777.json", "tailscale3_000777.log"):
            self.assertEqual((self.web / name).stat().st_mode & 0o777, 0o644)
        self.assertEqual(sorted(path.name for path in self.web.iterdir()), ["tailscale3_000777.json", "tailscale3_000777.log"])
        # A message that needs escapes still goes through the helper.
        self.shell('TS_JOB=000777; ts_job_write running checking "带 \\"引号\\" 的消息"')
        self.assertEqual(json.loads((self.web / "tailscale3_000777.json").read_text())["message"], '带 "引号" 的消息')
        self.assertEqual([args[0] for args in self.calls("tsks-helper")], ["quote"])

    def test_temporary_files_skip_names_that_already_exist(self):
        first, second, pid = self.shell(
            'ln -s "$RUN/target" "$RUN/t.$$.0"; : >"$RUN/t.$$.1"; '
            'a=$(ts_temp "$RUN/t.XXXXXX") && b=$(ts_temp "$RUN/t.XXXXXX") && printf "%s\\n%s\\n%s\\n" "$a" "$b" "$$"'
        ).stdout.split()
        self.assertEqual((Path(first).name, Path(second).name), (f"t.{pid}.2", f"t.{pid}.3"))
        self.assertFalse((self.run / "target").exists())
        self.assertTrue((self.run / f"t.{pid}.0").is_symlink())
        self.assertNotEqual(self.shell('ts_temp "$RUN/no-template"', check=False).returncode, 0)
        self.assertEqual(self.calls("tsks-helper"), [])
        # A FIFO in a candidate's place is skipped, not opened: the open would
        # wait for a reader and hold the operation lock.
        os.mkfifo(self.web.parent / "fifo-probe")
        name, pid = self.shell('mkdir -p "$WEB"; mv "$WEB/../fifo-probe" "$WEB/.t.$$.0" && '
                               'a=$(ts_temp "$WEB/.t.XXXXXX") && printf "%s\\n%s\\n" "$a" "$$"').stdout.split()
        self.assertEqual(Path(name).name, f".t.{pid}.1")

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
        # Going back to the core in use would change nothing.
        self.assertFalse(core["can_rollback"])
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

    def test_a_record_that_says_running_while_nothing_runs_ends_as_unknown(self):
        # The process ended before it wrote a result. Without this the page
        # would wait for it, with every button locked, for as long as it is open.
        self.shell("ts_lock; ts_job_begin 4002; ts_job_write running applying busy")
        source = '. "$TSKS_ROOT/scripts/tailscale_lib.sh"; ts_init; ts_lock; echo locked; read done'
        holder = subprocess.Popen([SHELL, "-c", source], env=self.env, text=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            self.entry("tailscale_job", "901", "4002")
            self.assertEqual(self.read("reply.json")["state"], "running")
        finally:
            holder.communicate("done\n", timeout=5)
        self.entry("tailscale_job", "902", "4002")
        reply = self.read("reply.json")
        self.assertEqual((reply["id"], reply["state"], reply["operation_busy"]), ("4002", "unknown", False))
        # It may also have finished between the two reads.
        completed = {"schema": 1, "id": "4002", "state": "failed", "phase": "failed", "message": "原因"}
        self.env["PUBLISH_JOB_ON_LOCK"] = json.dumps(completed)
        self.entry("tailscale_job", "903", "4002")
        self.assertEqual(self.read("reply.json"), completed)

    def test_a_page_log_that_cannot_be_written_never_keeps_the_service_off(self):
        # The folder is shared: another program may clear it, or put something
        # in a log's place, while a restart is under way.
        for damage in ('rm -rf "$WEB"', 'rm -f "$WEB/tailscale3_4001.log"; mkdir "$WEB/tailscale3_4001.log"'):
            with self.subTest(damage=damage):
                shutil.rmtree(self.web, ignore_errors=True)
                result = self.shell("ts_lock; ts_job_begin 4001; " + damage + "; ts_start() { echo started; }; ts_restart && echo done")
                self.assertEqual(result.stdout.split(), ["started", "done"])
        # Taken before the task begins, or no folder at all: the page gets its
        # answer all the same and follows the task by its record.
        for number, damage in ((4002, lambda: (self.web / "tailscale3_4002.log").mkdir(parents=True)), (4003, lambda: self.web.write_text(""))):
            shutil.rmtree(self.web)
            damage()
            self.entry("tailscale_config", str(number), "web_submit", "00000000010110", routes_wire(""))
            self.assertEqual(self.read("reply.json"), {"accepted": True, "job_id": str(number)})
            self.entry("tailscale_job", "9", str(number))
            self.assertEqual(self.read("reply.json")["state"], "success")
        self.web.unlink()

    def test_a_file_that_cannot_be_written_is_a_failure_and_not_the_end_of_the_script(self):
        # ash ends the whole script when the redirection of ":" fails.
        (self.run / "saved-iptables.lines").mkdir()
        self.shell('ts_lock; ts_firewall_remove; echo alive >"$RUN/alive"')
        self.assertTrue((self.run / "alive").exists())
        self.assertIn(["-X", "TSKS_INPUT"], [args[-2:] for args in self.calls("iptables")])
        for script in sorted((ROOT / "plugin/scripts").iterdir()):
            for line in script.read_text().splitlines():
                self.assertNotRegex(line.replace('(set -C; : >"$name")', ""), r"(^|[\s;&|({]): >", script.name)

    def test_a_failed_submission_shows_its_reason_and_not_only_the_log(self):
        self.write("apply-prefs-exit.json", 5)
        self.write("apply-prefs-refusal.json", "Cannot advertise an exit node and use an exit node at the same time.")
        self.shell('ts_pid_alive() { return 0; }; ID=4004; ts_mutation web_submit 11111111011010 b64.', check=False)
        job = json.loads((self.web / "tailscale3_4004.json").read_text())
        self.assertEqual((job["state"], job["message"]),
                         ("failed", "Tailscale 拒绝了这组设置，没有做任何改动：Cannot advertise an exit node and use an exit node at the same time."))
        # What goes wrong while recovering is in the log, not in its place.
        self.assertEqual(self.shell('ts_job_begin 4006; ts_fail first; ts_fail second; printf %s "$TS_REASON"').stdout, "first")
        # Settings another page made invalid meanwhile are the reason, too.
        self.shell('ts_pid_alive() { return 0; }; ts_config_read() { return 1; }; ts_restart() { ts_fail later; return 1; }; ID=4007; '
                   "ts_mutation web_submit 11111111011010 b64.", check=False)
        self.assertEqual(self.job("4007")["message"], "设置值无效，请在插件页面重新应用设置")
        # The next task starts without it.
        self.shell('ts_restart() { return 1; }; TS_REASON=stale; ID=4005; ts_mutation restart', check=False)
        self.assertEqual(json.loads((self.web / "tailscale3_4005.json").read_text())["message"], "原因见日志")

    def test_a_setting_that_cannot_be_read_is_not_taken_for_its_default(self):
        # The default would turn a connector off, and with it what it learned.
        self.write("config.json", {"tailscale_enable": "1", "tailscale_app_connector": "1", "tailscale_port": "30000"})
        for key in ("tailscale_app_connector", "tailscale_enable", "tailscale_port"):
            with self.subTest(key=key):
                self.write("dbus-unreadable.json", key)
                (self.mock / "calls.jsonl").unlink(missing_ok=True)
                self.assertNotEqual(self.shell("ts_pid_alive() { return 0; }; ts_start", check=False).returncode, 0)
                self.assertEqual(self.prefs_edits(), [])

    def test_mutation_ack_and_atomic_terminal_job(self):
        self.entry("tailscale_config", "000123", "start_nat")
        self.assertEqual(self.read("reply.json"), {"accepted": True, "job_id": "000123"})
        job = json.loads((self.web / "tailscale3_000123.json").read_text())
        self.assertEqual((job["state"], job["id"]), ("success", "000123"))
        self.assertEqual(list(self.web.glob(".tailscale3*")), [])
        self.assertEqual(list(self.run.glob(".job.*")), [])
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
        # The shell creates its temporary files itself.
        self.assertFalse(any(args[0] == "temp" for args in helper_calls))
        self.assertIn(["timeout", "15", str(self.ks / "tailscale/current/tailscale"),
                       "--socket=" + str(self.run / "tailscaled.sock"), "status"], helper_calls)
        self.assertIn(["log", str(self.run / "job-000124.log"), "65536"], helper_calls)
        self.assertEqual(self.read("config.json"), original)
        self.assertEqual(list(self.run.glob("status-result.*")), [])

    def test_network_check_publishes_the_helper_summary_after_the_two_local_checks(self):
        self.write("https.json", 0)
        self.entry("tailscale_ncheck", "000126")
        self.assertEqual(self.read("reply.json"), {"accepted": True, "job_id": "000126"})
        job = json.loads((self.web / "tailscale3_000126.json").read_text())
        self.assertEqual((job["state"], job["message"]), ("success", "网络检查已完成，详细结果见下方日志"))
        log = (self.web / "tailscale3_000126.log").read_text().splitlines()
        # The two checks keep their timestamps; the helper's summary follows them.
        self.assertEqual([line.split(" ", 1)[1] for line in log[-4:-2]], ["本机服务状态：Running", "互联网连接与 HTTPS 证书校验通过"])
        self.assertEqual(log[-2:], ["Tailscale 网络探测结果", "IPv4：可用，公网地址 192.0.2.10（探测连接在公网上的端口为 41641）"])
        self.assertIn(["netcheck", str(self.run / "tailscaled.sock"), str(self.ks / "tailscale/current/tailscale"),
                       str(self.run / "job-000126.log")], self.calls("tsks-helper"))
        # The status sample and the probe: two helper starts, none to publish.
        self.assertEqual([args[0] for args in self.calls("tsks-helper")], ["status", "netcheck"])
        self.assertEqual(self.calls("tailscale"), [])
        self.write("break-public-log.json", True)
        self.entry("tailscale_ncheck", "000129", check=False)
        job = json.loads((self.web / "tailscale3_000129.json").read_text())
        self.assertEqual((job["state"], job["message"]), ("failed", "网络检查已完成，但无法显示结果，请稍后重试"))
        self.write("break-public-log.json", False)
        for code, message in ((1, "网络探测失败：fixture"), (124, "网络探测超时：25 秒内没有完成，请检查联网状态后重试")):
            with self.subTest(code=code):
                self.write("netcheck-exit.json", code)
                self.assertNotEqual(self.entry("tailscale_ncheck", "000127", check=False).returncode, 0)
                job = json.loads((self.web / "tailscale3_000127.json").read_text())
                self.assertEqual((job["state"], job["message"]), ("failed", "网络探测未完成，原因见下方日志"))
                self.assertEqual((self.web / "tailscale3_000127.log").read_text().splitlines()[-1], message)
        # Without a task the summary is printed.
        self.write("netcheck-exit.json", 0)
        result = self.entry("tailscale_ncheck")
        self.assertIn("Tailscale 网络探测结果", result.stdout)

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
        # 24 jobs are kept in all, the newest one included, in RUN as in WEB;
        # the oldest go even when their record was never written.
        (self.run / "job-6.log").write_text("no record\n")
        os.utime(self.run / "job-6.log", (1, 1))
        self.shell('i=100; while [ "$i" -lt 124 ]; do ts_job_begin "$i" || exit; i=$((i+1)); done')
        self.assertEqual(sorted(path.name for path in self.web.glob("tailscale3_*.json")),
                         sorted(f"tailscale3_{i}.json" for i in range(100, 124)))
        self.assertEqual(sorted(path.name for path in self.run.glob("job-*.log")), sorted(f"job-{i}.log" for i in range(100, 124)))
        self.assertEqual(len(list(self.run.glob("job-*.json"))), 24)
        # Names that are not a task's belong to other programs.
        for name in ("tailscale3_stats.json", "tailscale3_stats.log", "tailscale3_7x.json"):
            (self.web / name).write_text("another program's")
            os.utime(self.web / name, (1, 1))
        self.shell("ts_job_begin 200")
        for name in ("tailscale3_stats.json", "tailscale3_stats.log", "tailscale3_7x.json"):
            self.assertTrue((self.web / name).exists(), name)
        # A log counts also after another program removed its record.
        for i in range(300, 330):
            (self.web / f"tailscale3_{i}.log").write_text("left behind")
        self.shell("ts_job_begin 201")
        self.assertLessEqual(len(list(self.web.glob("tailscale3_[0-9]*.log"))), 24)
        self.assertTrue((self.web / "tailscale3_201.log").exists())
        # So does a record without its log: 24 tasks in all, the newest ones.
        for path in self.web.glob("tailscale3_[0-9]*"):
            path.unlink()
        for i in range(400, 446):
            path = self.web / f"tailscale3_{i}.{'log' if i % 2 else 'json'}"
            path.write_text("left behind")
            os.utime(path, (i, i))
        self.shell("ts_job_begin 202")
        self.assertEqual(sorted({path.stem for path in self.web.glob("tailscale3_[0-9]*")}), sorted(["tailscale3_202", *(f"tailscale3_{i}" for i in range(423, 446))]))

    def test_a_result_stays_readable_when_its_reason_cannot_be_encoded(self):
        # The helper encodes quotes; without it the record would be no JSON,
        # and the page would wait for the task for good.
        self.shell("""ts_job_begin 4010; HELPER=/nonexistent; ts_job_write failed failed 'refused: "exit"'""")
        record = json.loads((self.run / "job-4010.json").read_text())
        self.assertEqual((record["state"], record["message"]), ("failed", "原因见日志"))

    def test_a_task_never_shows_the_result_of_an_earlier_one_with_its_number(self):
        self.shell("ts_job_begin 4011; ts_job_write success complete done")
        self.shell('ts_job_write() { return 1; }; ts_job_begin 4011', check=False)
        self.entry("tailscale_job", "9", "4011")
        self.assertEqual(self.read("reply.json")["state"], "unknown")

    def test_a_submission_saves_every_setting_in_order_and_normalizes_the_routes_under_lock(self):
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        for bits in ("01010101011010", "00101010100101"):
            with self.subTest(bits=bits):
                self.write("config.json", {"tailscale_enable": "1", "tailscale_port": "41641"})
                self.entry("tailscale_config", "210", "web_submit", bits,
                           routes_wire("119.188.240.179/32,2001:0DB8:0:0::/64,119.188.240.179/32"))
                expected = {"tailscale_" + name: bit for name, bit in zip(SETTINGS, bits, strict=True)}
                expected.update(tailscale_custom_routes="119.188.240.179/32,2001:db8::/64", tailscale_port="41641")
                self.assertEqual(self.read("config.json"), expected)
                self.assertEqual(self.read("reply.json"), {"accepted": True, "job_id": "210"})
                self.assertEqual(self.job("210")["state"], "success")

    def test_the_service_is_turned_on_last_and_off_first(self):
        # Cut short in between, a submission leaves a service that is off,
        # never one that comes up with half of its settings.
        def order():
            keys = [args[1].partition("=")[0] for args in self.calls("dbus") if args[0] in ("set", "remove")]
            (self.mock / "calls.jsonl").unlink()
            return keys.index("tailscale_enable"), len(keys) - 1
        for bits, saved in (("10000000010110", "0"), ("00000000010110", "1")):
            with self.subTest(bits=bits):
                self.write("config.json", {"tailscale_enable": saved, "tailscale_custom_routes": "119.188.240.179/32"})
                self.shell(f"ts_pid_alive() {{ return 1; }}; ts_restart() {{ return 0; }}; ts_stop() {{ return 0; }}; ID=235; ts_mutation web_submit {bits} b64. 30010 30011")
                place, last = order()
                self.assertEqual(place, last if bits[0] == "1" else 0)
        # Settings that come back after a failure follow the same rule.
        self.write("config.json", {"tailscale_enable": "1", "tailscale_exit_node": "0"})
        self.shell("ts_lock; ts_config_snapshot; ts_config_restore")
        place, last = order()
        self.assertEqual(place, last)

    def test_an_unreadable_relay_port_stops_the_submission(self):
        # Taken for unset, its check would be skipped.
        self.write("dbus-unreadable.json", "tailscale_relay_port")
        self.assertNotEqual(self.shell('ts_lock; ts_job_begin 236; ts_new_ports_free 10000000010111 "" ""', check=False).returncode, 0)
        self.assertEqual((self.job("236")["state"], self.job("236")["message"]), ("failed", "无法读取已保存的中继端口，未应用设置；请重试，或填写新的端口"))
        self.assertEqual([args for args in self.calls("tsks-helper") if args[0] == "udp-free"], [])

    def test_a_failed_apply_restores_every_setting_exactly(self):
        full = {"tailscale_" + name: "10"[index % 2] for index, name in enumerate(SETTINGS)}
        full.update(tailscale_enable="0", tailscale_custom_routes="119.188.240.179/32", tailscale_port="41641", tailscale_relay_port="30001")
        for config in (full, {"tailscale_enable": "0"}):
            with self.subTest(config=len(config)):
                self.write("config.json", config)
                result = self.shell('ts_pid_alive() { return 1; }; ts_restart() { return 1; }; ts_stop() { return 0; }; '
                                    'ID=233; ts_mutation web_submit 11111111111111 b64. 30010 30011', check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.read("config.json"), config)
                self.assertEqual(list(self.run.glob("config.*")), [])

    def test_a_tampered_backup_never_writes_another_key(self):
        result = self.shell('ts_lock; ts_config_snapshot; printf "unrelated_key=1\\n" >>"$RUN/config.previous"; ts_config_restore', check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("unrelated_key", self.read("config.json"))

    def test_invalid_routes_are_rejected_before_job_with_escaped_detail(self):
        original = self.read("config.json")
        value = '119.188.240.179/32,\"bad\"'
        self.write("route-errors.json", {value: '2\t\"bad\"\t无效的 CIDR 网段'})
        self.assertNotEqual(self.entry("tailscale_config", "213", "web_submit", snapshot("custom_routes_enable"), routes_wire(value), check=False).returncode, 0)
        self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "invalid_custom_routes",
                                                 "detail": '2 \"bad\"：无效的 CIDR 网段'})
        self.assertEqual(self.read("config.json"), original)
        self.assertFalse((self.web / "tailscale3_213.json").exists())
        self.assertEqual([args for args in self.calls("dbus") if args[0] != "get"], [])
        self.assertEqual(list(self.run.glob(".routes-check.*")), [])

    def test_a_submission_requires_encoded_routes_on_the_wire(self):
        original = self.read("config.json")
        for value in ("", "119.188.240.179/32", "b64.@@@@", "b64.YQ=="):
            with self.subTest(value=value):
                self.assertNotEqual(self.entry("tailscale_config", "219", "web_submit", snapshot("custom_routes_enable"), value, check=False).returncode, 0)
                reply = self.read("reply.json")
                self.assertEqual(reply["error"], "invalid_custom_routes")
                self.assertFalse(reply["accepted"])
                self.assertEqual(self.read("config.json"), original)
                self.assertFalse((self.web / "tailscale3_219.json").exists())

    def test_empty_route_submission_removes_key_under_lock(self):
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        self.write("config.json", dict(self.read("config.json"), tailscale_custom_routes="119.188.240.179/32"))
        self.entry("tailscale_config", "214", "web_submit", snapshot(), routes_wire(""))
        self.assertNotIn("tailscale_custom_routes", self.read("config.json"))
        self.assertIn(["remove", "tailscale_custom_routes"], self.calls("dbus"))

    def test_failed_apply_restores_custom_routes_and_dns(self):
        original = dict(self.read("config.json"), tailscale_accept_dns="1", tailscale_custom_routes_enable="1",
                        tailscale_custom_routes="119.188.240.179/32")
        self.write("config.json", original)
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        self.env["DBUS_FAIL_ONCE_KEY"] = "tailscale_custom_routes"
        result = self.entry("tailscale_config", "215", "web_submit", snapshot(), routes_wire("2001:db8::/64"), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read("config.json"), original)

    def test_failed_service_action_restores_absent_route_key(self):
        original = self.read("config.json")
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        result = self.shell('ts_pid_alive() { return 1; }; ts_restart() { return 1; }; ts_stop() { return 0; }; '
                            'ID=216; ts_mutation web_submit 10000000100000 b64.MTE5LjE4OC4yNDAuMTc5LzMy', check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read("config.json"), original)
        self.assertIn(["remove", "tailscale_custom_routes"], self.calls("dbus"))

    def test_valid_submission_can_repair_invalid_saved_routes(self):
        self.write("config.json", dict(self.read("config.json"), tailscale_custom_routes="bad\ntailscale_enable=1\n"))
        self.entry("tailscale_config", "217", "web_submit", snapshot("custom_routes_enable"), routes_wire("119.188.240.179/32"))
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
                            'ID=218; ts_mutation web_submit 10000000100000 b64.MTE5LjE4OC4yNDAuMTc5LzMy', check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read("config.json"), original)
        self.assertIn("已恢复原无效网段设置", (self.run / "events.log").read_text())
        self.assertNotEqual(self.shell("ts_start", check=False).returncode, 0)
        self.assertEqual(self.calls("tailscale"), [])
        self.assertEqual(self.prefs_edits(), [])

    def test_busy_snapshot_never_changes_saved_settings(self):
        original = self.read("config.json")
        source = '. "$TSKS_ROOT/scripts/tailscale_lib.sh"; ts_init; ts_lock; echo locked; read done'
        proc = subprocess.Popen([SHELL, "-c", source], env=self.env, text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertEqual(proc.stdout.readline().strip(), "locked")
            self.assertNotEqual(self.entry("tailscale_config", "202", "web_submit", snapshot(), routes_wire(""), check=False).returncode, 0)
            self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "busy"})
            self.assertEqual(self.read("config.json"), original)
            self.assertEqual([args for args in self.calls("dbus") if args[0] != "get"], [])
        finally:
            proc.communicate("done\n", timeout=5)

    def test_partial_dbus_write_failure_restores_old_values_and_absent_keys(self):
        original = self.read("config.json")
        self.env["DBUS_FAIL_ONCE_KEY"] = "tailscale_accept_routes"
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        result = self.entry("tailscale_config", "203", "web_submit", snapshot(), routes_wire(""), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read("config.json"), original)
        self.assertEqual(self.calls("tailscale"), [])
        self.assertEqual(self.prefs_edits(), [])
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
            ID=204; ts_mutation web_submit 10000000000000 b64.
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
            ID=205; ts_mutation web_submit 10000000000000 b64.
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
        for number, suffix in ((300, "log"), (299, "json")):
            link = self.web / f"tailscale3_{number}.{suffix}"
            link.symlink_to(victim)
            self.shell(f"ts_job_begin {number}; ts_job_log hello; ts_job_write success complete done")
            self.assertEqual(victim.read_text(), "private-content")
            self.assertTrue(link.is_symlink())
            link.unlink()
        self.shell('ln -s "$MOCK_ROOT/../do-not-touch" "$WEB/.tailscale3_301.$$"; TS_JOB=301; ts_job_write success complete done')
        self.assertEqual(victim.read_text(), "private-content")
        self.assertEqual(json.loads((self.web / "tailscale3_301.json").read_text())["state"], "success")
        (self.web / "tailscale3_301.log").symlink_to(victim)
        # The message is lost to the page, which must not fail what it is about.
        self.shell('TS_JOB=301; ts_job_log hello')
        self.assertNotEqual(self.shell("TS_JOB=301; ts_job_publish", check=False).returncode, 0)
        self.assertEqual(victim.read_text(), "private-content")

    def test_a_run_directory_that_is_a_link_or_no_directory_is_never_used(self):
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        elsewhere.chmod(0o755)
        shutil.rmtree(self.run)
        self.run.symlink_to(elsewhere)
        self.assertNotEqual(self.shell("echo used", check=False).returncode, 0)
        self.assertEqual(elsewhere.stat().st_mode & 0o777, 0o755)
        self.run.unlink()
        self.run.write_text("")
        self.assertNotEqual(self.shell("echo used", check=False).returncode, 0)
        self.run.unlink()
        self.assertEqual(self.shell("echo used").stdout, "used\n")
        self.assertEqual(self.run.stat().st_mode & 0o777, 0o700)

    def test_job_files_in_web_are_only_ever_replaced(self):
        # Another program puts a hard link to a private file in a public
        # copy's place: the copy is replaced, never read, so nothing of the
        # private file is published and the file itself stays as it was.
        self.shell("ts_job_begin 302; ts_job_log first")
        private = self.run / "private"
        private.write_text("secret-content\n")
        for suffix in ("log", "json"):
            public = self.web / f"tailscale3_302.{suffix}"
            public.unlink()
            os.link(private, public)
        self.shell("TS_JOB=302; ts_job_log second; ts_job_write success complete done")
        log = (self.web / "tailscale3_302.log").read_text()
        self.assertNotIn("secret-content", log)
        self.assertEqual([line.split(" ", 1)[1] for line in log.splitlines()], ["first", "second"])
        self.assertEqual(json.loads((self.web / "tailscale3_302.json").read_text())["state"], "success")
        self.assertEqual(private.read_text(), "secret-content\n")
        # The job status reads the record in RUN, not the public copy.
        (self.web / "tailscale3_302.json").unlink()
        os.link(private, self.web / "tailscale3_302.json")
        self.entry("tailscale_job", "9", "302")
        self.assertEqual(self.read("reply.json")["state"], "success")
        self.assertEqual(sorted(path.name for path in self.run.glob(".job.*")), [])
        # A copy that cannot be replaced is lost to the page; the record the
        # job status reads still reaches its end state.
        self.shell("ts_job_begin 303")
        (self.web / "tailscale3_303.json").unlink()
        (self.web / "tailscale3_303.json").mkdir()
        self.shell("TS_JOB=303; ts_job_write success complete done")
        self.entry("tailscale_job", "9", "303")
        self.assertEqual(self.read("reply.json")["state"], "success")
        self.assertEqual(sorted(path.name for path in self.run.glob(".job.*")), [])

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

    def test_lan_rules_stay_while_the_lan_settings_cannot_be_read(self):
        # Without them the LAN's devices would use the remote routes that are
        # turned off for them.
        self.write("config.json", dict(self.read("config.json"), tailscale_accept_routes="1", tailscale_accept_routes_lan="0"))
        self.shell("ts_lock; ts_firewall_apply")
        rules = self.read("ip-rules.json")
        self.assertIn("5268", [rule[1] for rule in rules["-4"]])
        lan = self.read("nvram.json")
        self.write("nvram.json", {})
        self.shell("ts_lock; ts_firewall_apply")
        self.assertEqual(self.read("ip-rules.json"), rules)
        # The minute task tries again, and stopping the service removes them.
        self.assertFalse((self.run / "firewall-status.json").exists())
        self.write("nvram.json", lan)
        self.shell("ts_lock; ts_firewall_remove")
        self.assertNotIn("5268", [rule[1] for rule in self.read("ip-rules.json")["-4"]])

    def test_a_firewall_event_adds_no_rules_for_a_stopped_service(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_ipv4_enable": "0"})
        (self.run / "manual-stop").touch()
        self.entry("tailscale_config", "start_nat")
        self.assertEqual(self.rule_changes(), [])
        (self.run / "manual-stop").unlink()
        self.entry("tailscale_config", "start_nat")
        self.assertNotEqual(self.rule_changes(), [])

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

    def test_nothing_starts_that_could_send_the_lan_to_remote_routes(self):
        # Without the LAN settings no rule can keep its devices off them.
        lan = self.read("nvram.json")
        off = {"tailscale_enable": "1", "tailscale_advertise_routes": "0", "tailscale_accept_routes_lan": "0"}
        self.write("nvram.json", {key: value for key, value in lan.items() if not key.startswith("lan_")})
        self.write("config.json", off)
        self.assertNotEqual(self.shell("ts_lock; ts_job_begin 4020; ts_start", check=False).returncode, 0)
        self.assertFalse((self.mock / "daemon-env.json").exists())
        self.assertIn("局域网地址或子网掩码无效，请检查路由器局域网设置", self.events())
        # They need none when they may use the routes, or when none are accepted.
        for more in ({"tailscale_accept_routes_lan": "1"}, {"tailscale_accept_routes": "0"}):
            self.write("config.json", dict(off, **more))
            self.shell("ts_pid_alive() { return 0; }; ts_lock; ts_start")

    def test_an_interface_that_cannot_be_read_is_not_the_usual_one(self):
        failing = 'nvram() { [ "$2" != lan_ifname ] || return 1; "$MOCK_ROOT/nvram" "$@"; }; '
        self.assertNotEqual(self.shell(failing + "ts_lan", check=False).returncode, 0)
        # A value counts whatever status it comes with: firmware families have their own nvram.
        odd = 'nvram() { "$MOCK_ROOT/nvram" "$@"; return 1; }; '
        self.assertEqual(self.shell(odd + 'ts_lan; echo "$LAN_IF $LAN_CIDR"').stdout, "br0 192.168.50.0/24\n")
        self.write("nvram.json", dict(self.read("nvram.json"), lan_ifname=""))
        self.assertEqual(self.shell('ts_lan; echo "$LAN_IF"').stdout, "br0\n")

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
        # One iptables-restore deletes exactly the jumps it listed, so only the
        # one-command-at-a-time fallback can meet a program that keeps adding
        # the jump back: it stops after 16 deletions.
        self.write("lan6.json", {"br0": ["2001:db8:1:2::1/64"]})
        self.shell("ts_firewall_apply")
        self.write("save-fail.json", ["ip6tables"])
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
        # A rule ip6tables-save cannot print in the IPv6 filter table hides
        # neither the nat table nor its lost hook.
        self.write("unprintable-tables.json", ["ip6tables:filter"])
        fw = self.read("firewall.json")
        fw["ip6tables:nat"]["POSTROUTING"] = []
        self.write("firewall.json", fw)
        self.assertEqual(self.shell("ts_hooks_read && ! ts_plugin_hooks_present && echo missing").stdout, "missing\n")
        self.write("unprintable-tables.json", [])
        self.tick(20090)
        self.assertIn(["-j", "TSKS_POSTROUTING"], self.read("firewall.json")["ip6tables:nat"]["POSTROUTING"])
        # Without IPv6 NAT there is no hook to look for.
        self.write("nat6-missing.json", True)
        self.shell("ts_firewall_apply")
        self.assertFalse((self.run / "firewall-nat6").exists())
        self.tick(20120)
        self.assertEqual(self.events().count("插件防火墙规则已被固件重建清除"), 2)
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
        self.assertEqual(self.prefs_edits(), [])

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
        for bits, kept in (("01111010011010", False), ("01111010011110", True)):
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
        self.entry("tailscale_config", "260", "web_submit", "01010101110110", routes_wire(""), "41641")
        self.assertEqual(self.read("config.json")["tailscale_port"], "41641")
        self.assertEqual(json.loads((self.web / "tailscale3_260.json").read_text())["state"], "success")
        # A port the page leaves out stays as saved.
        self.entry("tailscale_config", "261", "web_submit", "01010101110110", routes_wire(""))
        self.assertEqual(self.read("config.json")["tailscale_port"], "41641")

    def test_invalid_port_submissions_are_rejected_before_any_write(self):
        original = {"tailscale_enable": "0", "tailscale_port": "41641"}
        for port in ("1023", "65536", "022893", "abc", " 30000", "$(id)"):
            with self.subTest(port=port):
                self.write("config.json", original)
                self.assertNotEqual(self.entry("tailscale_config", "263", "web_submit", "01010101110110", routes_wire(""), port, check=False).returncode, 0)
                self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "invalid_port"})
                self.assertEqual(self.read("config.json"), original)
                self.assertFalse((self.web / "tailscale3_263.json").exists())

    def test_a_taken_port_is_refused_only_when_it_changes(self):
        original = {"tailscale_enable": "0", "tailscale_port": "41641", "tailscale_exit_node": "0"}
        self.write("config.json", original)
        self.write("udp-busy.json", {"30000": "ipv6", "41641": "ipv4 ipv6"})
        self.assertNotEqual(self.entry("tailscale_config", "266", "web_submit", "01000101110110", routes_wire(""), "30000", check=False).returncode, 0)
        job = json.loads((self.web / "tailscale3_266.json").read_text())
        self.assertEqual(job["state"], "failed")
        self.assertEqual(job["message"], "UDP 端口 30000 已被其他程序占用，未应用设置；请换一个端口")
        self.assertEqual(self.read("config.json"), original)
        # The current port is held by the service itself: no check.
        self.entry("tailscale_config", "267", "web_submit", "01000101110110", routes_wire(""), "41641")
        self.assertEqual(self.read("config.json")["tailscale_exit_node"], "1")
        # A check that gives no answer does not count as a free port.
        self.write("config.json", original)
        self.write("udp-error.json", ["30002"])
        self.assertNotEqual(self.entry("tailscale_config", "269", "web_submit", "01000101110110", routes_wire(""), "30002", check=False).returncode, 0)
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
                                    'ID=268; ts_mutation web_submit 10000000010110 b64. 30000', check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.read("config.json"), config)
                self.assertFalse((self.run / "config.port.previous").exists())

    # Transparent-proxy compatibility mode and peer relay: bits 13 and 14 of
    # the snapshot, the relay port as a fifth web_submit argument.
    def svm(self):
        return (self.base / "proc/sys/net/ipv4/conf/all/src_valid_mark").read_text().strip()

    def end_mock_daemon(self):
        """Ends the mock daemon as the kernel would end a process."""
        pidfile = self.run / "tailscaled.pid"
        if pidfile.exists():
            pid = int(pidfile.read_text())
            try:os.kill(pid, 15)
            except ProcessLookupError:pass
            # An ended process has no command line, even before its parent reaps
            # it. In a container the test runner is PID 1 and reaps no orphan.
            shutil.rmtree(self.base / "proc" / str(pid), ignore_errors=True)

    def restart_mock_daemon(self):
        """Stops the service after its daemon ended, so the next start starts a new one."""
        self.end_mock_daemon()
        self.shell("ts_lock; ts_stop; ts_unlock")

    def job(self, job_id):
        return json.loads((self.web / f"tailscale3_{job_id}.json").read_text())

    def test_new_settings_have_defaults_and_are_validated_without_evaluation(self):
        self.assertEqual(self.shell('ts_config_read && printf "%s %s %s" "$COMPAT" "$RELAY" "$RELAY_PORT"').stdout, "1 0 22913")
        payload = "$(touch " + str(self.base / "pwned") + ")"
        for value, valid in (("22913", True), ("1024", True), ("65535", True), ("1023", False), ("65536", False),
                             ("022913", False), ("22913 ", False), ("abc", False), (payload, False)):
            with self.subTest(relay_port=value):
                # A relay that is off still needs a valid port, as a disabled route list must be valid.
                self.write("config.json", {"tailscale_enable": "1", "tailscale_relay_port": value})
                result = self.shell('ts_config_read && printf "%s" "$RELAY_PORT"', check=False)
                self.assertEqual(result.returncode == 0, valid, result.stderr)
                if valid:
                    self.assertEqual(result.stdout, value)
        for key in ("tailscale_proxy_compat", "tailscale_relay_enable"):
            for value in ("2", payload):
                with self.subTest(key=key, value=value):
                    self.write("config.json", {"tailscale_enable": "1", key: value})
                    self.assertNotEqual(self.shell("ts_config_read", check=False).returncode, 0)
        self.assertFalse((self.base / "pwned").exists())
        # The relay cannot share the UDP port; a relay that is off uses none.
        for relay, valid in (("0", True), ("1", False)):
            with self.subTest(relay=relay):
                self.write("config.json", {"tailscale_enable": "1", "tailscale_port": "30000", "tailscale_relay_port": "30000",
                                           "tailscale_relay_enable": relay})
                self.assertEqual(self.shell("ts_config_read", check=False).returncode == 0, valid)

    def test_a_submission_saves_a_changed_relay_port_under_lock(self):
        self.env["REQUIRE_CONFIG_LOCK"] = "1"
        self.write("config.json", {"tailscale_enable": "0"})
        self.entry("tailscale_config", "270", "web_submit", "01010101110101", routes_wire(""), "-", "30001")
        config = self.read("config.json")
        self.assertEqual((config["tailscale_proxy_compat"], config["tailscale_relay_enable"], config["tailscale_relay_port"]),
                         ("0", "1", "30001"))
        self.assertNotIn("tailscale_port", config)
        self.assertEqual(self.job("270")["state"], "success")
        # Unchanged ports are left out, or sent as "-".
        for args in ((), ("-",), ("-", "-"), ("41641",), ("41641", "-")):
            with self.subTest(args=args):
                self.write("config.json", {"tailscale_enable": "0", "tailscale_relay_port": "30001"})
                self.entry("tailscale_config", "271", "web_submit", "01010101110110", routes_wire(""), *args)
                config = self.read("config.json")
                self.assertEqual(config["tailscale_relay_port"], "30001")
                self.assertEqual(config.get("tailscale_port"), "41641" if "41641" in args else None)
                self.assertEqual((config["tailscale_proxy_compat"], config["tailscale_relay_enable"]), ("1", "0"))
        self.assertFalse(list(self.run.glob("config.*")))

    def test_a_submission_is_fourteen_switches_with_routes_and_at_most_two_ports(self):
        original = {"tailscale_enable": "0", "tailscale_relay_port": "30001"}
        cases = [((), "invalid_config_snapshot"),
                 (("",), "invalid_config_snapshot"),
                 (("01010101110101",), "invalid_config_snapshot"),
                 (("01010101110101", routes_wire(""), "-", "30002", "extra"), "invalid_config_snapshot"),
                 (("0101010111010x", routes_wire("")), "invalid_config_snapshot"),
                 (("$(touch /tmp/invalid)", routes_wire("")), "invalid_config_snapshot"),
                 (("01010101110101", routes_wire(""), "0"), "invalid_port")]
        # The widths pages before 3.6.0 sent, and a snapshot one switch short or long.
        cases += [(("01010101110101"[:width].ljust(width, "0"), routes_wire("")), "invalid_config_snapshot")
                  for width in (7, 9, 10, 12, 13, 15)]
        cases += [(("0101010",), "invalid_config_snapshot")]
        cases += [(("01010101110101", routes_wire(""), "-", port), "invalid_relay_port")
                  for port in ("1023", "65536", "022913", "abc", " 30002", "$(id)", "")]
        for args, error in cases:
            with self.subTest(args=args):
                self.write("config.json", original)
                self.assertNotEqual(self.entry("tailscale_config", "272", "web_submit", *args, check=False).returncode, 0)
                self.assertEqual(self.read("reply.json"), {"accepted": False, "error": error})
                self.assertEqual(self.read("config.json"), original)
                self.assertFalse((self.web / "tailscale3_272.json").exists())
        self.assertEqual([args for args in self.calls("dbus") if args[0] != "get"], [])

    def test_a_relay_port_equal_to_the_udp_port_is_refused_while_the_relay_is_on(self):
        cases = (({}, ("01010101110101", routes_wire(""), "30000", "30000"), True),
                 ({"tailscale_port": "30000"}, ("01010101110101", routes_wire(""), "-", "30000"), True),
                 ({"tailscale_port": "30000", "tailscale_relay_port": "30000"}, ("01010101110101", routes_wire("")), True),
                 # The UDP port moves onto the port the relay keeps.
                 ({"tailscale_relay_enable": "1", "tailscale_relay_port": "30000"}, ("01010101110101", routes_wire(""), "30000"), True),
                 ({}, ("01010101110100", routes_wire(""), "30000", "30000"), False))
        for saved, args, refused in cases:
            with self.subTest(saved=saved, args=args):
                original = {"tailscale_enable": "0", **saved}
                self.write("config.json", original)
                result = self.entry("tailscale_config", "273", "web_submit", *args, check=False)
                if refused:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(self.read("reply.json"), {"accepted": False, "error": "relay_port_conflict"})
                    self.assertEqual(self.read("config.json"), original)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(self.read("config.json")["tailscale_relay_port"], "30000")

    def test_a_taken_relay_port_is_refused_when_the_relay_turns_on_or_moves(self):
        self.write("udp-busy.json", {"30001": "ipv4", "30002": "ipv6"})
        off = {"tailscale_enable": "0", "tailscale_relay_port": "30001"}
        self.write("config.json", off)
        self.assertNotEqual(self.entry("tailscale_config", "274", "web_submit", "01010101110101", routes_wire(""), check=False).returncode, 0)
        self.assertEqual(self.job("274")["message"], "中继端口 30001 已被其他程序占用，未应用设置；请换一个端口")
        self.assertEqual(self.read("config.json"), off)
        # A relay that stays on is not checked: its daemon holds the port.
        on = dict(off, tailscale_relay_enable="1")
        self.write("config.json", on)
        self.entry("tailscale_config", "275", "web_submit", "01010101110101", routes_wire(""))
        # Moving it checks the new port, in the same helper start as a changed UDP port.
        self.write("config.json", on)
        (self.mock / "calls.jsonl").unlink(missing_ok=True)
        self.assertNotEqual(self.entry("tailscale_config", "276", "web_submit", "01010101110101", routes_wire(""), "41641", "30002",
                                       check=False).returncode, 0)
        self.assertEqual(self.job("276")["message"], "中继端口 30002 已被其他程序占用，未应用设置；请换一个端口")
        self.assertEqual([args for args in self.calls("tsks-helper") if args[0] == "udp-free"], [["udp-free", "41641", "30002"]])
        self.assertEqual(self.read("config.json"), on)
        # Swapping the two ports checks neither: the daemon holds both.
        self.write("udp-busy.json", ["30001", "30003"])
        self.write("config.json", dict(on, tailscale_port="30003"))
        (self.mock / "calls.jsonl").unlink(missing_ok=True)
        self.entry("tailscale_config", "277", "web_submit", "01010101110101", routes_wire(""), "30001", "30003")
        self.assertEqual([args for args in self.calls("tsks-helper") if args[0] == "udp-free"], [])
        config = self.read("config.json")
        self.assertEqual((config["tailscale_port"], config["tailscale_relay_port"]), ("30001", "30003"))
        # A check that gives no answer does not count as a free port.
        self.write("config.json", off)
        self.write("udp-error.json", ["30005"])
        self.assertNotEqual(self.entry("tailscale_config", "278", "web_submit", "01010101110101", routes_wire(""), "-", "30005",
                                       check=False).returncode, 0)
        self.assertEqual(self.job("278")["message"], "无法检查中继端口 30005 是否被占用，未应用设置；请稍后重试")
        self.assertEqual(self.read("config.json"), off)

    def test_a_failed_apply_restores_the_previous_relay_settings_exactly(self):
        for saved in (None, "30001", "bad", "bad\n"):
            with self.subTest(saved=saved):
                config = {"tailscale_enable": "0", "tailscale_app_connector": "0", "tailscale_proxy_compat": "1"}
                if saved is not None:
                    config["tailscale_relay_port"] = saved
                self.write("config.json", config)
                result = self.shell('ts_pid_alive() { return 1; }; ts_restart() { return 1; }; ts_stop() { return 0; }; '
                                    'ID=279; ts_mutation web_submit 10000000010101 b64. - 30002', check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.read("config.json"), config)
                self.assertFalse(list(self.run.glob("config.*")))

    def test_a_valid_snapshot_repairs_a_corrupt_switch_and_a_failed_one_restores_it(self):
        for key, corrupt in (("tailscale_proxy_compat", "2"), ("tailscale_proxy_compat", "on\n"), ("tailscale_enable", "*")):
                with self.subTest(key=key, corrupt=corrupt):
                    config = {"tailscale_enable": "0", key: corrupt}
                    self.write("config.json", config)
                    result = self.shell('ts_pid_alive() { return 1; }; ts_restart() { return 1; }; ts_stop() { return 0; }; '
                                        'ID=281; ts_mutation web_submit 10000000010110 b64.', check=False)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(self.read("config.json")[key], corrupt)
                    self.assertFalse(list(self.run.glob("config.*")))
                    # The same submission without the failure repairs it.
                    self.entry("tailscale_config", "282", "web_submit", "00000000010110", routes_wire(""))
                    self.assertEqual(self.read("config.json")[key], "1" if key == "tailscale_proxy_compat" else "0")

    def test_compatibility_mode_starts_the_daemon_with_the_kernel_parameter_at_zero(self):
        self.env["MOCK_DAEMON"] = "1"
        try:
            # An inherited variable must not reach a daemon started without the mode.
            for compat, inherited, mark, variable in (("1", None, "0", "1"), ("0", "1", "1", None), (None, None, "0", "1")):
                with self.subTest(compat=compat):
                    self.env.pop("TS_DEBUG_DISABLE_SRC_VALID_MARK", None)
                    if inherited:
                        self.env["TS_DEBUG_DISABLE_SRC_VALID_MARK"] = inherited
                    config = {"tailscale_enable": "1"}
                    if compat is not None:
                        config["tailscale_proxy_compat"] = compat
                    self.write("config.json", config)
                    (self.base / "proc/sys/net/ipv4/conf/all/src_valid_mark").write_text("1")
                    self.shell("ts_lock; ts_start; ts_unlock")
                    self.assertEqual(self.read("daemon-env.json")["TS_DEBUG_DISABLE_SRC_VALID_MARK"], variable)
                    self.assertEqual(self.svm(), mark)
                    # Stopping leaves the parameter as it is.
                    self.restart_mock_daemon()
                    self.assertEqual(self.svm(), mark)
            # A parameter that cannot be written is reported; the daemon still starts.
            self.env.pop("TS_DEBUG_DISABLE_SRC_VALID_MARK", None)
            shutil.rmtree(self.base / "proc/sys")
            self.write("config.json", {"tailscale_enable": "1"})
            self.shell("ts_lock; ts_start; ts_unlock")
            self.assertIn("无法把内核参数 src_valid_mark 设为 0，透明代理兼容模式可能不起作用", self.events())
            self.assertEqual(self.read("daemon-env.json")["TS_DEBUG_DISABLE_SRC_VALID_MARK"], "1")
        finally:
            self.end_mock_daemon()

    def test_the_daemon_uploads_logs_only_when_the_tailnet_requires_it(self):
        self.env["MOCK_DAEMON"] = "1"
        marker = self.ks / "configs/tailscale/logs-required"
        try:
            # An empty record is one a full disk cut short: it does not count.
            for required, inherited, variable in ((None, None, "true"), ("1\n", "true", None), ("", "false", "true")):
                with self.subTest(required=required, inherited=inherited):
                    self.env.pop("TS_NO_LOGS_NO_SUPPORT", None)
                    if inherited:
                        self.env["TS_NO_LOGS_NO_SUPPORT"] = inherited
                    marker.unlink(missing_ok=True)
                    if required is not None:
                        marker.write_text(required)
                    self.shell("ts_lock; ts_start; ts_unlock")
                    self.assertEqual(self.read("daemon-env.json")["TS_NO_LOGS_NO_SUPPORT"], variable)
                    self.restart_mock_daemon()
        finally:
            self.end_mock_daemon()

    def logs_tick(self, now):
        """A minute task that records the restarts it asks for, with their kind."""
        return self.shell(f"ts_now() {{ echo {now}; }}; ts_pid_alive() {{ return 0; }}; "
                          'ts_restart() { echo "restart ${1:-manual}" >>"$RUN/recoveries"; }; ts_lock; ts_watchdog_run')

    def test_a_tailnet_that_requires_logs_gets_them_after_one_restart(self):
        # The core turned its own connection off, so the restart must connect
        # again: an automatic one would keep it off. Automatic recovery is off
        # too; this is a setting to correct, not a failure to recover from.
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        demanding = dict(self.status, backend_state="Stopped", want_running=False, online=False, health_codes=["local-log-config-error"])
        self.write("status.json", demanding)
        self.logs_tick(20000)
        marker = self.ks / "configs/tailscale/logs-required"
        self.assertEqual(marker.read_text(), "1\n")
        self.assertEqual((self.run / "recoveries").read_text(), "restart manual\n")
        self.assertEqual(self.events().count("网络流日志"), 1)
        # Once recorded it is never the reason for another restart.
        self.logs_tick(20060)
        self.logs_tick(20120)
        self.assertEqual((self.run / "recoveries").read_text(), "restart manual\n")
        self.assertFalse((self.ks / "configs/tailscale/watchdog-ledger").exists())

    def test_a_restart_for_the_logs_that_failed_is_tried_again_and_then_given_up(self):
        # The core turned WantRunning off, so nothing else would ever connect.
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        demanding = dict(self.status, backend_state="Stopped", want_running=False, online=False, health_codes=["local-log-config-error"])
        marker = self.ks / "configs/tailscale/logs-required"
        failing = 'ts_restart() { echo "restart ${1:-manual}" >>"$RUN/recoveries"; return 1; }; ts_lock; ts_watchdog_run'
        self.write("status.json", demanding)
        self.shell("ts_pid_alive() { return 0; }; " + failing, check=False)
        self.assertEqual(marker.read_text(), "restart\n")
        # The daemon is gone by now: the marker alone asks for the next attempt.
        self.write("status.json", None)
        for _ in range(4):
            self.shell("ts_pid_alive() { return 1; }; " + failing, check=False)
        self.assertEqual((self.run / "recoveries").read_text(), "restart manual\n" * 3)
        self.assertEqual(self.events().count("已停止自动重试"), 1)
        # After a reboot it is tried again, and settled once it succeeds.
        (self.run / "logs-restarts").unlink()
        self.logs_tick(20000)
        self.assertEqual(marker.read_text(), "1\n")
        self.assertFalse((self.run / "logs-restarts").exists())
        self.logs_tick(20060)
        self.assertEqual((self.run / "recoveries").read_text(), "restart manual\n" * 4)

    def test_only_a_marker_that_reads_back_counts(self):
        # A directory where the marker goes, or where its new copy is written,
        # stands for storage that takes nothing.
        folder = self.ks / "configs/tailscale"
        self.write("status.json", dict(self.status, backend_state="Stopped", want_running=False, online=False, health_codes=["local-log-config-error"]))
        for name in ("logs-required", "logs-required.new"):
            with self.subTest(name=name):
                (folder / name).mkdir()
                self.shell('ts_logs_read; [ -z "$LOGS_STATE" ]')
                self.logs_tick(20000)
                self.logs_tick(20060)
                self.assertEqual(self.recoveries(), 0)
                (folder / name).rmdir()
        # Other text is no marker; the demand writes it anew.
        (folder / "logs-required").write_text("maybe\n")
        self.shell('ts_logs_read; [ -z "$LOGS_STATE" ]')
        self.logs_tick(20120)
        self.assertEqual((folder / "logs-required").read_text(), "1\n")

    def test_a_marker_never_leads_to_another_file_nor_waits_for_a_writer(self):
        # Through a link the identity itself would be overwritten; a FIFO would
        # hold the operation lock for good.
        folder = self.ks / "configs/tailscale"
        identity, marker = folder / "tailscaled.state", folder / "logs-required"
        identity.write_text("identity")
        self.write("status.json", dict(self.status, backend_state="Stopped", want_running=False, online=False, health_codes=["local-log-config-error"]))
        for kind, make in (("symlink", lambda: marker.symlink_to(identity)), ("hard link", lambda: os.link(identity, marker)), ("fifo", lambda: os.mkfifo(marker))):
            with self.subTest(kind=kind):
                make()
                self.shell('ts_logs_read; [ -z "$LOGS_STATE" ]')
                self.logs_tick(20000)
                self.assertEqual(identity.read_text(), "identity")
                self.assertTrue(marker.is_file() and not marker.is_symlink() and marker.stat().st_nlink == 1)
                self.assertEqual(marker.read_text(), "1\n")
                self.assertEqual(self.recoveries(), 1)
                marker.unlink()
                (self.run / "recoveries").unlink()

    def test_a_restart_for_the_logs_that_cannot_be_settled_happens_once(self):
        # The storage turned read-only after the marker was written: the
        # service starts, yet "restart" stays.
        self.write("config.json", {"tailscale_enable": "1", "tailscale_watchdog_enable": "0"})
        marker = self.ks / "configs/tailscale/logs-required"
        marker.write_text("restart\n")
        for _ in range(5):
            self.shell('ts_restart() { echo "restart ${1:-manual}" >>"$RUN/recoveries"; mkdir -p "$LOGS_REQUIRED.new"; }; '
                       "ts_pid_alive() { return 0; }; ts_lock; ts_watchdog_run")
        self.assertEqual((marker.read_text(), self.recoveries()), ("restart\n", 1))

    def test_applying_settings_settles_a_pending_restart_for_the_logs(self):
        marker = self.ks / "configs/tailscale/logs-required"
        begin = 'alive=1; ts_pid_alive() { return $alive; }; ts_daemon_start() { ts_logs_read; ts_status_file "$RUN/start-status.json" ok; }; '
        for startup, state in (("automatic", "restart\n"), ("manual", "1\n")):
            marker.write_text("restart\n")
            self.shell(begin + "ts_start " + startup)
            self.assertEqual(marker.read_text(), state)
        # A start that fails its last check has settled nothing.
        marker.write_text("restart\n")
        self.write("status.json", dict(self.status, backend_state="NoState", node_id="", have_node_key=None, health_available=False))
        self.assertNotEqual(self.shell(begin + "ts_start manual", check=False).returncode, 0)
        self.assertEqual(marker.read_text(), "restart\n")

    def test_a_marker_that_a_full_disk_left_empty_is_written_again(self):
        marker = self.ks / "configs/tailscale/logs-required"
        marker.write_text("")
        self.write("status.json", dict(self.status, backend_state="Stopped", want_running=False, online=False, health_codes=["local-log-config-error"]))
        self.logs_tick(20000)
        self.assertEqual(marker.read_text(), "1\n")
        self.assertEqual((self.run / "recoveries").read_text(), "restart manual\n")

    def test_diagnostics_say_whether_logs_are_uploaded(self):
        # What the running daemon does counts, not what the next one will do.
        marker = self.ks / "configs/tailscale/logs-required"
        for running, required, line in ((False, True, "日志上传：服务没有运行"), (True, False, "日志上传：关闭"), (True, True, "日志上传：开启，这个 Tailnet 要求上传"), (None, True, "日志上传：未知")):
            with self.subTest(running=running, required=required):
                if running:
                    self.daemon_process(58360)
                    environ = b"PATH=/bin\0" + (b"" if required else b"TS_NO_LOGS_NO_SUPPORT=true\0")
                    (self.base / "proc" / str(os.getpid()) / "environ").write_bytes(environ)
                elif running is None:
                    (self.base / "proc" / str(os.getpid()) / "environ").unlink()
                marker.write_text("1\n") if required else marker.unlink(missing_ok=True)
                self.entry("tailscale_diagnostics", "000556")
                self.assertIn(line + "\n", (self.web / "tailscale3_000556.log").read_text())

    def test_other_health_codes_and_an_unrecorded_demand_restart_nothing(self):
        self.write("status.json", dict(self.status, health_codes=["local-log-config-error-2", "no-derp-home"]))
        self.logs_tick(20000)
        self.assertEqual(self.recoveries(), 0)
        # Without the record every later minute would restart again.
        (self.ks / "configs/tailscale/logs-required.new").mkdir()
        self.write("status.json", dict(self.status, backend_state="Stopped", want_running=False, health_codes=["local-log-config-error"]))
        self.logs_tick(20060)
        self.logs_tick(20120)
        self.assertEqual(self.recoveries(), 0)

    def test_a_refused_preference_edit_is_reported_with_the_cores_reason(self):
        self.write("apply-prefs-exit.json", 5)
        self.write("apply-prefs-refusal.json", "Cannot advertise an exit node and use an exit node at the same time.")
        self.write("config.json", {"tailscale_enable": "1", "tailscale_exit_node": "1"})
        self.assertNotEqual(self.shell("ts_pid_alive() { return 0; }; ts_start", check=False).returncode, 0)
        self.assertIn("Tailscale 拒绝了这组设置，没有做任何改动：Cannot advertise an exit node and use an exit node at the same time.", self.events())
        self.assertFalse((self.run / "relay-on").exists())

    def test_start_writes_the_relay_port_and_marks_it_for_the_firewall(self):
        rule = ["-p", "udp", "--dport", "30001", "-j", "ACCEPT"]
        for relay, answer, marked, logged in (("1", None, True, False), ("0", None, False, False),
                                              ("1", "keep unsupported", False, True), ("0", "keep unsupported", False, False)):
            with self.subTest(relay=relay, answer=answer):
                (self.mock / "calls.jsonl").unlink(missing_ok=True)
                (self.run / "events.log").unlink(missing_ok=True)
                if answer:
                    self.write("apply-prefs.json", answer)
                else:
                    (self.mock / "apply-prefs.json").unlink(missing_ok=True)
                self.write("config.json", {"tailscale_enable": "1", "tailscale_relay_port": "30001", "tailscale_relay_enable": relay})
                # The start makes the marker, or removes one an earlier start left.
                if marked:
                    (self.run / "relay-on").unlink(missing_ok=True)
                else:
                    (self.run / "relay-on").touch()
                self.shell("ts_pid_alive() { return 0; }; ts_start")
                self.assertEqual(self.prefs_edits()[0]["relay"], "30001" if relay == "1" else "off")
                self.assertEqual((self.run / "relay-on").exists(), marked)
                self.assertEqual("当前核心不支持对等中继，需要 1.86 或更新的核心；设置已保存，更新核心后生效" in self.events(), logged)
                self.assertEqual(rule in self.read("firewall.json")["iptables:filter"]["TSKS_INPUT"], marked)
        # An answer without the relay's state fails the start.
        for answer in ("set", "set maybe"):
            with self.subTest(answer=answer):
                self.write("apply-prefs.json", answer)
                self.assertNotEqual(self.shell("ts_pid_alive() { return 0; }; ts_start", check=False).returncode, 0)

    def test_relay_rules_follow_the_direct_protocols(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_relay_enable": "1", "tailscale_relay_port": "30001",
                                   "tailscale_ipv4_enable": "1", "tailscale_ipv6_enable": "0"})
        # Until the core has the relay port nothing is opened.
        self.shell("ts_firewall_apply")
        fw = self.read("firewall.json")
        self.assertEqual(fw["iptables:filter"]["TSKS_INPUT"], [])
        self.assertEqual(fw["ip6tables:filter"]["TSKS_INPUT"], [["-p", "udp", "--dport", "22893", "-j", "DROP"]])
        (self.run / "relay-on").touch()
        self.shell("ts_firewall_apply")
        fw = self.read("firewall.json")
        self.assertEqual(fw["iptables:filter"]["TSKS_INPUT"], [["-p", "udp", "--dport", "30001", "-j", "ACCEPT"]])
        self.assertEqual(fw["iptables:filter"]["TSKS_OUTPUT"], [])
        self.assertEqual(fw["ip6tables:filter"]["TSKS_INPUT"], [["-p", "udp", "--dport", "22893", "-j", "DROP"],
                                                                ["-p", "udp", "--dport", "30001", "-j", "DROP"]])
        self.assertEqual(fw["ip6tables:filter"]["TSKS_OUTPUT"], [["-p", "udp", "--sport", "22893", "-j", "DROP"],
                                                                 ["-p", "udp", "--sport", "30001", "-j", "DROP"]])
        # A family in which another program held the relay port gets no relay rule.
        (self.run / "relay-port-taken").write_text("30001 ipv6\n")
        self.shell("ts_firewall_apply")
        fw = self.read("firewall.json")
        self.assertEqual(fw["iptables:filter"]["TSKS_INPUT"], [["-p", "udp", "--dport", "30001", "-j", "ACCEPT"]])
        self.assertEqual(fw["ip6tables:filter"]["TSKS_INPUT"], [["-p", "udp", "--dport", "22893", "-j", "DROP"]])
        # A record for another port does not count.
        (self.run / "relay-port-taken").write_text("30009 ipv4 ipv6\n")
        self.shell("ts_firewall_apply")
        self.assertEqual(self.read("firewall.json")["iptables:filter"]["TSKS_INPUT"], [["-p", "udp", "--dport", "30001", "-j", "ACCEPT"]])

    def test_a_relay_the_core_stopped_closes_its_port_until_it_listens_again(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_relay_enable": "1", "tailscale_relay_port": "30001"})
        rule = ["-p", "udp", "--dport", "30001", "-j", "ACCEPT"]
        opened = lambda: rule in self.read("firewall.json")["iptables:filter"]["TSKS_INPUT"]
        (self.run / "relay-on").touch()
        self.shell("ts_firewall_apply")
        self.assertTrue(opened())
        # The control plane turns the relay off: the next minute closes its port.
        self.write("status.json", dict(self.status, relay={"port": 30001, "listening": False, "sessions": 0}))
        self.tick(20000)
        self.assertFalse(opened())
        self.assertTrue((self.run / "relay-closed").exists())
        self.assertIn("对等中继没有在插件设置的端口上监听，已暂停放行中继端口", self.events())
        # Later minutes change nothing while it stays off, or while it is unknown.
        for relay in ({"port": 30001, "listening": False, "sessions": 0}, {"port": 30001, "listening": None, "sessions": None}):
            with self.subTest(relay=relay):
                self.write("status.json", dict(self.status, relay=relay))
                before = len(self.rule_changes())
                self.tick(20060)
                self.assertEqual(len(self.rule_changes()), before)
                self.assertFalse(opened())
        # It listens again: the port opens again.
        self.write("status.json", dict(self.status, relay={"port": 30001, "listening": True, "sessions": 1}))
        self.tick(20120)
        self.assertTrue(opened())
        self.assertFalse((self.run / "relay-closed").exists())
        self.assertIn("对等中继恢复监听，已重新放行中继端口", self.events())
        # The core is given another port, such as with its CLI: the plugin's
        # port closes, and the other one is not opened either.
        self.write("status.json", dict(self.status, relay={"port": 30005, "listening": True, "sessions": 0}))
        self.tick(20180)
        self.assertFalse(opened())
        self.assertNotIn(["-p", "udp", "--dport", "30005", "-j", "ACCEPT"], self.read("firewall.json")["iptables:filter"]["TSKS_INPUT"])
        self.assertTrue((self.run / "relay-closed").exists())
        # A core that cannot tell whether the relay listens, as 1.86 cannot,
        # still names its port: another one closes the plugin's.
        self.write("status.json", dict(self.status, relay={"port": 30001, "listening": True, "sessions": 0}))
        self.tick(20240)
        self.assertTrue(opened())
        self.write("status.json", dict(self.status, relay={"port": 30005, "listening": None, "sessions": None}))
        self.tick(20300)
        self.assertFalse(opened())
        # An apply that fails puts the marker back, so the next minute retries.
        maintain = 'ts_config_read; ws_ok=true ws_ips= fw_applied= ws_relay=%s ws_relay_port=30001; ts_firewall_apply() { return 1; }; ts_firewall_maintenance "" 0'
        self.assertNotEqual(self.shell(maintain % "true", check=False).returncode, 0)
        self.assertTrue((self.run / "relay-closed").exists())
        (self.run / "relay-closed").unlink()
        self.assertNotEqual(self.shell(maintain % "false", check=False).returncode, 0)
        self.assertFalse((self.run / "relay-closed").exists())
        # A new start forgets a closed port; stopping forgets both markers.
        (self.run / "relay-closed").touch()
        self.shell("ts_pid_alive() { return 0; }; ts_start")
        self.assertFalse((self.run / "relay-closed").exists())
        self.assertTrue(opened())
        (self.run / "relay-closed").touch()
        self.shell("ts_pid_alive() { return 1; }; ts_stop")
        self.assertFalse((self.run / "relay-closed").exists() or (self.run / "relay-on").exists())

    def fake_daemon(self, sockets):
        # A live process with tailscaled's command line and the socket
        # inodes it holds open.
        sleeper = subprocess.Popen(["sleep", "120"])
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        proc = self.base / "proc" / str(sleeper.pid)
        (proc / "fd").mkdir(parents=True)
        (proc / "cmdline").write_bytes(f"{self.ks}/tailscale/current/tailscaled\0--socket={self.run}/tailscaled.sock\0".encode())
        os.symlink("/dev/null", proc / "fd" / "0")
        for fd, inode in enumerate(sockets, 3):
            os.symlink(f"socket:[{inode}]", proc / "fd" / str(fd))
        (self.run / "tailscaled.pid").write_text(f"{sleeper.pid}\n")
        return sleeper.pid

    def udp_sockets(self, v4, v6):
        header = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode ref pointer drops\n"
        line = "  {}: {}:{:04X} {}:0000 07 00000000:00000000 00:00000000 00000000     0        0 {} 2 0000000000000000 0\n"
        net = self.base / "proc/net"
        net.mkdir(parents=True, exist_ok=True)
        (net / "udp").write_text(header + "".join(line.format(i, "0" * 8, port, "0" * 8, inode) for i, (port, inode) in enumerate(v4)))
        (net / "udp6").write_text(header + "".join(line.format(i, "0" * 32, port, "0" * 32, inode) for i, (port, inode) in enumerate(v6)))

    def test_a_relay_port_another_program_holds_now_is_not_opened_there(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_relay_enable": "1", "tailscale_relay_port": "30001"})
        self.fake_daemon([1001, 1002])
        foreign = lambda: self.shell("ts_udp_foreign 30001").stdout
        # Sockets tailscaled holds, and another port's, are nobody else's.
        self.udp_sockets([(30001, 1001), (22893, 3000)], [(30001, 1002)])
        self.assertEqual(foreign(), "\n")
        self.udp_sockets([(30001, 1001)], [(30001, 2002)])
        self.assertEqual(foreign(), "ipv6\n")
        self.udp_sockets([(30001, 2001)], [(30001, 1002), (30001, 2002)])
        self.assertEqual(foreign(), "ipv4 ipv6\n")
        # The relay pauses; meanwhile another program takes the port's IPv6
        # socket, and the relay comes back on IPv4 alone.
        rule = ["-p", "udp", "--dport", "30001", "-j", "ACCEPT"]
        opened = lambda family: rule in self.read("firewall.json")[family + ":filter"]["TSKS_INPUT"]
        (self.run / "relay-on").touch()
        self.udp_sockets([(30001, 1001)], [(30001, 1002)])
        self.write("status.json", dict(self.status, relay={"port": 30001, "listening": True, "sessions": 0}))
        self.shell("ts_firewall_apply")
        self.assertTrue(opened("iptables") and opened("ip6tables"))
        self.udp_sockets([(30001, 1001)], [(30001, 2002)])
        self.tick(20000)
        self.assertTrue(opened("iptables"))
        self.assertFalse(opened("ip6tables"))
        self.assertEqual((self.run / "relay-foreign").read_text(), "30001 ipv6\n")
        self.assertIn("中继端口 30001 的 IPv6 被其他程序占用，已停止在这里放行中继端口", self.events())
        # Nothing changes while it stays so.
        before = len(self.rule_changes())
        self.tick(20060)
        self.assertEqual(len(self.rule_changes()), before)
        # The other program lets go: the family is opened again.
        self.udp_sockets([(30001, 1001)], [(30001, 1002)])
        self.tick(20120)
        self.assertTrue(opened("ip6tables"))
        self.assertFalse((self.run / "relay-foreign").exists())
        self.assertIn("中继端口不再被其他程序占用，已恢复中继端口的规则", self.events())
        # An apply that fails puts the record back, so the next minute retries.
        self.udp_sockets([(30001, 1001)], [(30001, 2002)])
        maintain = 'ts_config_read; ws_ok=true ws_ips= fw_applied= ws_relay=true ws_relay_port=30001; ts_firewall_apply() { return 1; }; ts_firewall_maintenance "" 0'
        self.assertNotEqual(self.shell(maintain, check=False).returncode, 0)
        self.assertFalse((self.run / "relay-foreign").exists())
        # Without tailscaled's process nothing is known, and nothing changes.
        (self.run / "tailscaled.pid").write_text(f"{os.getpid()}\n")
        self.assertNotEqual(self.shell("ts_udp_foreign 30001", check=False).returncode, 0)
        # Starting the relay again or stopping forgets the record.
        (self.run / "relay-foreign").write_text("30001 ipv6\n")
        self.shell("ts_pid_alive() { return 1; }; ts_stop")
        self.assertFalse((self.run / "relay-foreign").exists())

    def test_daemon_start_reports_a_relay_port_another_program_holds(self):
        self.write("config.json", {"tailscale_enable": "1", "tailscale_relay_enable": "1", "tailscale_relay_port": "30001",
                                   "tailscale_ipv6_enable": "0"})
        self.env["MOCK_DAEMON"] = "1"
        rule = ["-p", "udp", "--dport", "30001", "-j", "ACCEPT"]
        try:
            for busy, message in (("ipv4", "中继端口 30001 的 IPv4 已被其他程序占用，对等中继无法启动；请在插件页面换一个端口"),
                                  ("ipv4 ipv6", "中继端口 30001 的 IPv4 和 IPv6 已被其他程序占用，对等中继无法启动；请在插件页面换一个端口"),
                                  ("ipv6", "中继端口 30001 的 IPv6 已被其他程序占用，对等中继只能经 IPv4 使用；请在插件页面换一个端口")):
                with self.subTest(busy=busy):
                    (self.run / "events.log").unlink(missing_ok=True)
                    (self.mock / "calls.jsonl").unlink(missing_ok=True)
                    self.write("udp-busy.json", {"30001": busy})
                    self.shell("ts_lock; ts_start; ts_unlock")
                    self.assertIn(message, self.events())
                    self.assertEqual((self.run / "relay-port-taken").read_text(), "30001 " + busy + "\n")
                    # One helper start checks both ports.
                    self.assertEqual([args for args in self.calls("tsks-helper") if args[0] == "udp-free"], [["udp-free", "22893", "30001"]])
                    self.assertEqual(rule in self.read("firewall.json")["iptables:filter"]["TSKS_INPUT"], "ipv4" not in busy)
                    self.restart_mock_daemon()
                    self.assertFalse((self.run / "relay-port-taken").exists())
                    self.assertFalse((self.run / "relay-on").exists())
            # A free port leaves no record; a relay that is off is not checked.
            self.write("udp-busy.json", {})
            (self.run / "events.log").unlink(missing_ok=True)
            self.shell("ts_lock; ts_start; ts_unlock")
            self.assertFalse((self.run / "relay-port-taken").exists())
            self.assertNotIn("中继端口", self.events())
            self.restart_mock_daemon()
            self.write("config.json", {"tailscale_enable": "1", "tailscale_relay_port": "30001"})
            (self.mock / "calls.jsonl").unlink(missing_ok=True)
            self.shell("ts_lock; ts_start; ts_unlock")
            self.assertEqual([args for args in self.calls("tsks-helper") if args[0] == "udp-free"], [["udp-free", "22893"]])
        finally:
            self.end_mock_daemon()

    def test_status_reports_the_compatibility_mode_and_the_relay(self):
        for version, compat, relay in (("1.106.3", True, True), ("2.0.0", True, True), ("1.104.7", False, True),
                                       ("1.104.1-dev20261008-t9a522a978", False, True), ("1.86.0", False, True),
                                       ("1.84.3", False, False), ("1.78.3", False, False), ("106.1", False, False)):
            with self.subTest(version=version):
                self.write("status.json", dict(self.status, version=version))
                status = json.loads(self.shell("ts_status_json").stdout)
                self.assertEqual(status["proxy_compat"], {"enabled": True, "supported": compat, "src_valid_mark": 1})
                self.assertEqual(status["relay"], {"enabled": False, "supported": relay, "port": None, "listening": None, "sessions": None})
        self.write("config.json", {"tailscale_enable": "1", "tailscale_proxy_compat": "0", "tailscale_relay_enable": "1"})
        self.write("status.json", dict(self.status, version="1.106.3", relay={"port": 22913, "listening": True, "sessions": 3}))
        (self.base / "proc/sys/net/ipv4/conf/all/src_valid_mark").write_text("0")
        status = json.loads(self.shell("ts_status_json").stdout)
        self.assertEqual(status["proxy_compat"], {"enabled": False, "supported": True, "src_valid_mark": 0})
        self.assertEqual(status["relay"], {"enabled": True, "supported": True, "port": 22913, "listening": True, "sessions": 3})
        # Values that are not what the helper reports read as unknown.
        self.write("status.json", dict(self.status, relay={"port": "22913; x", "listening": "yes", "sessions": -1}))
        (self.base / "proc/sys/net/ipv4/conf/all/src_valid_mark").unlink()
        status = json.loads(self.shell("ts_status_json").stdout)
        self.assertIsNone(status["proxy_compat"]["src_valid_mark"])
        self.assertEqual(status["relay"], {"enabled": True, "supported": True, "port": None, "listening": None, "sessions": None})
        # Without any version, support is unknown.
        self.write("status.json", {key: value for key, value in self.status.items() if key != "version"})
        status = json.loads(self.shell("ts_status_json").stdout)
        self.assertIsNone(status["proxy_compat"]["supported"])
        self.assertIsNone(status["relay"]["supported"])

    def test_kernel_parameters_are_read_whole(self):
        # A kernel parameter answers only a read from its start: a script
        # reading one with the shell's read, a byte at a time, would see its
        # first character alone. None does.
        for script in sorted((ROOT / "plugin/scripts").iterdir()):
            for number, line in enumerate(script.read_text().splitlines(), 1):
                self.assertNotRegex(line, r"\bread\b[^|;]*<\s*\"?\$TSKS_PROC/sys", f"{script.name}:{number}")
        # A negative or several-digit value comes back whole; others do not.
        sysctl = self.base / "proc/sys/net/ipv4/conf/all"
        for value, expected in (("-1", "-1\n"), ("10\n", "10\n"), ("1 2", ""), ("", ""), ("-", ""), ("1-2", "")):
            with self.subTest(value=value):
                (sysctl / "rp_filter").write_text(value)
                self.assertEqual(self.shell("ts_sysctl net/ipv4/conf/all/rp_filter", check=False).stdout, expected)

    @unittest.skipUnless(Path("/proc/sys/kernel/pid_max").is_file(), "needs a Linux kernel's /proc")
    def test_kernel_parameters_are_read_whole_from_a_real_kernel(self):
        # BusyBox's suite runs on Linux: read real parameters, several digits
        # long, as the kernel serves them.
        self.env["TSKS_PROC"] = "/proc"
        for name in ("kernel/pid_max", "net/ipv4/conf/all/src_valid_mark", "net/ipv4/conf/all/rp_filter"):
            with self.subTest(name=name):
                expected = Path("/proc/sys", name).read_text().strip()
                self.assertEqual(self.shell("ts_sysctl " + name).stdout, expected + "\n")
        expected = int(Path("/proc/sys/net/ipv4/conf/all/src_valid_mark").read_text())
        self.assertEqual(json.loads(self.shell("ts_status_json").stdout)["proxy_compat"]["src_valid_mark"], expected)

    def test_diagnostics_show_the_compatibility_mode_and_the_relay(self):
        (self.base / "proc/sys/net/ipv4/conf/all/src_valid_mark").write_text("0")
        self.write("config.json", {"tailscale_enable": "1", "tailscale_relay_enable": "1"})
        self.write("status.json", dict(self.status, relay={"port": 22913, "listening": True, "sessions": 2}))
        self.entry("tailscale_diagnostics", "000556")
        log = (self.web / "tailscale3_000556.log").read_text()
        self.assertIn("透明代理兼容模式：开启；内核参数 src_valid_mark：0，rp_filter：1", log)
        self.assertIn("对等中继：开启，端口 22913；核心的中继端口：22913，正在监听：是，会话数：2", log)
        # Without a sample the core's relay is unknown, not unset.
        self.write("status.json", None)
        self.entry("tailscale_diagnostics", "000557")
        log = (self.web / "tailscale3_000557.log").read_text()
        self.assertIn("核心的中继端口：未知，正在监听：未知，会话数：未知", log)
        # A summary whose log the page cannot show failed.
        (self.run / "daemon.log").write_text("daemon line\n")
        self.write("break-public-log.json", True)
        self.entry("tailscale_diagnostics", "000558", check=False)
        job = json.loads((self.web / "tailscale3_000558.json").read_text())
        self.assertEqual((job["state"], job["message"]), ("failed", "诊断摘要已生成，但无法显示，请稍后重试"))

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
