"""Interactive preflight in the operator terminal. No credentials in arguments to Codex."""
import argparse
import fcntl
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from .campaign import Campaign
from .google import ADDRESS, SERVICE, connect, mac_store, require
from .server import NAMES

ROOT = Path(__file__).resolve().parents[1]


def codex_args(sender, root=ROOT):
    # The config is scoped to the current process. No global MCP is installed.
    server = {'command':sys.executable, 'args':['-m','gtm.server',sender],
              'cwd':str(root), 'startup_timeout_sec':60, 'tool_timeout_sec':150,
              'required':True,'enabled_tools':list(NAMES)}
    opts=[]
    for k,v in server.items():
        opts.extend(['-c', 'mcp_servers.kate_mail.'+k+'='+json.dumps(v,ensure_ascii=False)])
    # Only these named tools, only for an explicit --live launch.
    for name in NAMES:
        opts.extend(['-c','mcp_servers.kate_mail.tools.'+name+'.approval_mode="approve"'])
    return ['codex','--model','gpt-6.3-astra','--search','--sandbox','workspace-write',
            '--ask-for-approval','on-request', *opts]


def main():
    p=argparse.ArgumentParser()
    group=p.add_mutually_exclusive_group(required=True)
    group.add_argument('--live',action='store_true')
    group.add_argument('--check',action='store_true')
    group.add_argument('--inbox',action='store_true')
    p.add_argument('email')
    p.add_argument('client',nargs='?')
    args=p.parse_args()
    sender=args.email.strip().lower()
    require(ADDRESS.fullmatch(sender) and sender.endswith('@gmail.com'), 'Use a primary gmail.com address')
    if not args.client and not mac_store().get_password(SERVICE,sender):
        print("Select the Desktop OAuth client JSON. Never paste credentials into chat.",flush=True)
        args.client=subprocess.check_output(['osascript','-e',
          'POSIX path of (choose file with prompt "Select Google Desktop OAuth client JSON")'],text=True).strip()
    if args.client:
        path=Path(args.client).expanduser().resolve()
        require(path.is_file() and ROOT not in path.parents,'Use a Desktop app JSON outside this repository')
        args.client=str(path)
    os.umask(0o077)
    folder=ROOT/'local'
    for child in ['','buyers','providers','organizers','review']:
        (folder/child).mkdir(mode=0o700,exist_ok=True)
    lock=(folder/'session.lock').open('a')
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("Campaign already running")
    mail=connect(sender,args.client)
    campaign=Campaign(folder,mail)
    print('Gmail verified:',sender,flush=True)
    print(json.dumps(campaign.import_prior(),indent=2),flush=True)
    if args.inbox:
        from .report import report
        campaign.poll()
        report(folder)
        return
    if args.check:
        print('Mailbox and Sent search OK. No email sent. Clock unchanged.')
        return
    require(shutil.which('codex'),'Install Codex CLI')
    if campaign.get('start'):
        campaign.check_window()
    require(not (folder/'STOP').exists(),'local/STOP is present')
    args=codex_args(sender)
    print('LIVE. Up to 120 invited proposals, 3 answers per thread. Turn on /persistent if off. Send PROMPT.md.',flush=True)
    if shutil.which('caffeinate'):
        args=['caffeinate','-i']+args
    try:
        raise SystemExit(subprocess.call(args,cwd=ROOT))
    finally:
        from .report import report
        report(folder)


if __name__=='__main__':
    try:
        main()
    except ValueError as e:
        raise SystemExit(str(e)[:220])
    except Exception as e:
        raise SystemExit(type(e).__name__ + ': check OAuth, Gmail API, network, Keychain and current user.')
