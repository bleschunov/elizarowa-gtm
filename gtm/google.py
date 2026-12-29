"""A single Gmail identity. OAuth is interactive only in the local launcher."""
import base64
import json
import re
import sys
import time
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import make_msgid
from html import unescape
from urllib.parse import quote

import httpx

SCOPES = ["https://www.googleapis.com/auth/gmail." + s for s in ("readonly", "send")]
ROOT = "https://gmail.googleapis.com/gmail/v1/users/me/"
SERVICE = "elizarowa-gtm-v1"
ADDRESS = re.compile(r"[a-z0-9_+-]+(?:\.[a-z0-9_+-]+)*@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}", re.I)


def require(ok, why):
    if not ok:
        raise ValueError(why)


def mac_store():
    require(sys.platform == "darwin", "Use macOS Keychain for live sessions")
    from keyring.backends.macOS import Keyring
    return Keyring()


def credential(sender, client_file=None):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    old = mac_store().get_password(SERVICE, sender) if not client_file else None
    if old:
        c = Credentials.from_authorized_user_info(json.loads(old), scopes=SCOPES)
        if not c.valid:
            c.refresh(Request())
    else:
        require(client_file, "First launch needs a Google Desktop OAuth client JSON outside this repo")
        flow = InstalledAppFlow.from_client_secrets_file(
            client_file, scopes=SCOPES, autogenerate_code_verifier=True)
        require(flow.client_type == "installed", "Use a Desktop app OAuth client")
        c = flow.run_local_server(
            host="127.0.0.1", port=0, timeout_seconds=240, login_hint=sender,
            access_type="offline", prompt="consent", authorization_prompt_message="Open the Google sign-in window.",
            success_message="You can close this tab and return to the terminal.")
    require(c.refresh_token, "Refresh token missing. Reauthorize the Desktop client.")
    return c


def headers(msg):
    return {x['name'].lower(): x['value'] for x in msg.get('payload', {}).get('headers', [])}


def body(msg):
    """Only inline text, no downloads, links, attachments or quoted thread history."""
    found = {}
    def collect(p):
        if p.get('filename') or p.get('body', {}).get('attachmentId'):
            return
        typ = p.get('mimeType', '')
        data = p.get('body', {}).get('data', '')
        if typ in ('text/plain', 'text/html') and data and len(data) < 350000:
            found.setdefault(typ, base64.urlsafe_b64decode(data + '===').decode('utf-8','replace'))
        for child in p.get('parts', []):
            collect(child)
    collect(msg.get('payload', {}))
    text = found.get('text/plain', '')
    if not text and 'text/html' in found:
        html = re.split(r'<blockquote|<div[^>]*gmail_quote', found['text/html'], flags=re.I)[0]
        text = unescape(re.sub(r'<[^>]*>', ' ', html))
    return re.split(r'(?im)^\s*(?:>|On .{1,180} wrote:|От: |From: |-----Original Message)', text)[0].strip()[:3000]


def encoded(sender, recipient, subject, text, parent=None):
    require(ADDRESS.fullmatch(recipient) and ADDRESS.fullmatch(sender), "Invalid email")
    require(subject.strip() and '\r' not in subject and '\n' not in subject, 'Invalid subject')
    m = EmailMessage(policy=SMTP)
    m['From'], m['To'], m['Subject'] = sender, recipient, subject
    m['Message-ID'] = make_msgid(domain=sender.split('@')[1])
    if parent:
        h = headers(parent)
        mid = h.get('message-id','')
        require(re.fullmatch(r'<[^<>\s]+@[^<>\s]+>',mid), "Invalid parent Message-ID")
        m['In-Reply-To'] = mid
        refs = re.findall(r'<[^<>\s]+@[^<>\s]+>', h.get('references',''))
        m['References'] = ' '.join(refs[-10:] + [mid])
    m.set_content(text, charset="utf-8")
    request = {'raw': base64.urlsafe_b64encode(m.as_bytes()).decode('ascii')}
    if parent:
        request['threadId'] = parent['threadId']
    return request


class Gmail:
    def __init__(self, sender, credentials, client=None):
        self.sender, self.auth = sender, credentials
        self.client = client or httpx.Client(timeout=25, follow_redirects=False)
        actual = self.api('profile')['emailAddress'].lower()
        require(actual == sender, "Wrong Gmail account. Select the requested primary address.")

    def api(self, path, params=None, data=None):
        if not self.auth.valid:
            from google.auth.transport.requests import Request
            self.auth.refresh(Request())
        for delay in (0, 1, 3):
            if delay:
                time.sleep(delay)
            r = self.client.request('POST' if data else 'GET', ROOT + path, params=params,
                                    headers={'Authorization':'Bearer '+self.auth.token}, json=data)
            # Allow Gmail time to index a message after a successful POST.
            # Never repeat the send when the provider's result is ambiguous.
            if data or r.status_code != 404 or not path.startswith('messages/'):
                break
        require(r.is_success, 'Gmail HTTP '+str(r.status_code))
        return r.json()

    def search(self, query, maximum=500):
        params = {'q':query, 'maxResults':min(maximum, 100), 'includeSpamTrash':'true'}
        rows = []
        while True:
            page = self.api('messages', params)
            rows += page.get('messages', [])
            if 'nextPageToken' not in page or len(rows) >= maximum:
                return rows[:maximum]
            params['pageToken'] = page['nextPageToken']

    def message(self, mid, full=False):
        return self.api('messages/'+quote(mid,safe=''), {'format':'full' if full else 'metadata'})

    def thread(self, tid):
        return self.api('threads/'+quote(tid,safe=''), {'format':'metadata'}).get('messages',[])

    def send(self, to, subject, text, parent=None):
        return self.api('messages/send',data=encoded(self.sender,to,subject,text,parent))


def connect(sender, client_file=None):
    creds = credential(sender, client_file)
    google = Gmail(sender, creds)
    mac_store().set_password(SERVICE, sender, creds.to_json())
    return google
