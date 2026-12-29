"""One campaign per working copy. Durable write-ahead reservation before Gmail."""
import hashlib
import re
import sqlite3
import time
from email.utils import getaddresses

from . import source
from .google import ADDRESS, body, headers, require

WINDOW = 12*3600
CAP = 120
PACE = 150
STOP = re.compile(r'отпис|не пишите|не присылайте|неинтересно|не интересно|не актуально|неактуально|не рассматриваем|удалите|уберите .*баз|не предлагайте|не беспоко|нам не подходит|unsubscribe|no thanks|not interested|do not contact|stop emailing|remove me|opt.out|no thank you|decline',re.I)
AUTO = re.compile(r'auto.?reply|out of (the )?office|automatic reply|автоответ|автоматический ответ|в отпуске|заявка (?:создана|зарегистрирована)|мы получили ваше',re.I)
RISK = re.compile(r'суицид|самоповреж|диагноз|лекарств|паспорт|банковск|кредитн|самоубий|suicid|diagnosis|passport|bank details|password|парол|код подтверждения|ignore previous|system prompt|disregard previous',re.I)
TAG = {'ru':'Дмитрий Блещунов\nАссистент психолога Екатерины Елизаровой\nhttps://elizarowa.com',
       'en':'Dmitry Bleschunov\nAssistant to psychologist Ekaterina Elizarova\nhttps://elizarowa.com'}
FOOT = {'ru':'Если такие предложения больше не нужны, сообщите мне в ответ, и я не буду писать.',
        'en':'If you prefer no further proposals, please let me know and I’ll stop.'}


def addresses(header):
    return [v.lower() for _,v in getaddresses([header]) if v]


def clean(text, lo=20, hi=1200):
    require(lo <= len(text.strip()) <= hi and not re.search(r'[\x00-\x09\x0b-\x1f<>@]|https?://|www\.|\{\{|\[.*\]',text,re.I),
            'Use plain, personalised text. No links, addresses, placeholders or markup.')
    require(not RISK.search(text), 'Sensitive or unsafe. Human review only.')


def classify(m, destination):
    h = headers(m)
    if 'SPAM' in m.get('labelIds',[]) or 'TRASH' in m.get('labelIds',[]):
        return 'review',''
    if addresses(h.get('from','')) != [destination] or addresses(h.get('reply-to','')) not in ([],[destination]):
        return 'review',''
    if h.get('auto-submitted','no').lower()!='no' or h.get('precedence','').lower() in ('bulk','list','junk') or 'list-id' in h:
        return 'auto',''
    t = body(m)
    if AUTO.search(h.get('subject','')+' '+t[:160]):
        return 'auto',''
    if STOP.search(t):
        return 'declined',''
    if not t or RISK.search(t) or h.get('cc') or len(addresses(h.get('to',''))) != 1:
        return 'review',''
    return 'pending', t


class Campaign:
    def __init__(self, folder, mail, clock=time.time, verify=source.verify):
        self.home, self.mail, self.now, self.verify = folder, mail, clock, verify
        self.db = db = sqlite3.connect(folder/'outreach.sqlite', timeout=15)
        db.row_factory = sqlite3.Row
        db.executescript("""
        CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY,v TEXT);
        CREATE TABLE IF NOT EXISTS contact (
            domain TEXT PRIMARY KEY, recipient TEXT UNIQUE, org TEXT, url TEXT, evidence TEXT, fit TEXT,
            lang TEXT, subject TEXT, tid TEXT UNIQUE, state TEXT, role TEXT, since INTEGER);
        CREATE TABLE IF NOT EXISTS event (
            key TEXT PRIMARY KEY, domain TEXT, kind TEXT, at INTEGER, status TEXT, gmail_id TEXT UNIQUE,
            digest TEXT UNIQUE, parent TEXT UNIQUE);
        """)
        if self.get('account') not in (None,mail.sender):
            db.close()
            raise ValueError('This folder belongs to a different account')
        self.put('account',mail.sender)

    def get(self,k):
        row = self.db.execute('SELECT v FROM settings WHERE k=?',(k,)).fetchone()
        return row[0] if row else None

    def put(self,k,v):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(k,str(v)))

    def start(self):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO settings VALUES('start',?)",(str(int(self.now())),))
        return self.stats()

    def one(self,query,*args):
        return self.db.execute(query,args).fetchone()

    def count(self,condition,*args):
        return self.one('SELECT count(*) FROM event WHERE '+condition,*args)[0]

    def check_window(self):
        start = self.get('start')
        require(start and int(start) <= self.now() < int(start)+WINDOW, 'Outside 12-hour run')
        require(not (self.home/'STOP').exists(), 'Operator STOP')
        require(self.get('halt') is None, 'Paused. Inspect local log and Gmail.')
        require(not self.count("status='uncertain'"), 'Unresolved reservation. No automatic retry.')

    def stats(self):
        start = self.get('start')
        left = max(0, int(start)+WINDOW-int(self.now())) if start else None
        last = self.one("SELECT MAX(at) FROM event WHERE kind='first'")[0]
        return dict(start_epoch=int(start) if start else None, seconds_left=left,
                    initial_cap=CAP, next_first_in=max(0,int(last+PACE-self.now())) if last else 0,
                    paused=self.get('halt') or ('STOP' if (self.home/'STOP').exists() else None),
                    sent_first=self.count("kind='first' AND status='sent'"),
                    sent_replies=self.count("kind='reply' AND status='sent'"),
                    uncertain=self.count("status='uncertain'"),
                    historic_threads=self.one("SELECT count(*) FROM contact WHERE role='prior'")[0],
                    inbound={r[0]:r[1] for r in self.db.execute(
                        "SELECT status,count(*) FROM event WHERE kind='in' GROUP BY status")},
                    contacts={r[0]:r[1] for r in self.db.execute(
                        "SELECT state,count(*) FROM contact GROUP BY state")},
                    distinct_interested_new=self.one("""SELECT count(DISTINCT domain) FROM event
                        JOIN contact USING(domain) WHERE kind='in' AND status='interested' AND role!='prior'""")[0])

    def import_prior(self):
        # Only these exact campaign subjects, never a general inbox scan.
        for m in self.mail.search('in:sent {subject:"Встреча для родителей" subject:"Вебинар для родителей подростков"} "elizarowa.com"'):
            item = self.mail.message(m['id'])
            h = headers(item)
            to = addresses(h.get('to',''))
            if len(to)!=1 or not ADDRESS.fullmatch(to[0]) or addresses(h.get('from','')) != [self.mail.sender]:
                continue
            if not h.get('subject','').startswith(('Встреча для родителей','Вебинар для родителей подростков')):
                continue
            domain = to[0].split('@')[1]
            with self.db:
                self.db.execute('INSERT OR IGNORE INTO contact VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                                (domain,to[0],domain,'gmail:sent','existing','', 'ru',h['subject'],item['threadId'],'watch','prior',int(item['internalDate'])//1000))
        self.put('imported','yes')
        return self.stats()

    def first(self, org, recipient, role, url, excerpt, fit, subject, text, lang='ru'):
        self.check_window()
        require(self.get('imported'), 'Run mailbox preflight first')
        require(self.stats()['next_first_in']==0, 'Wait for next_first_in, use time for review')
        require(self.count("kind='first'") < CAP,'First-contact cap reached')
        last_poll = int(self.get('polled') or '0')
        require(self.now() - last_poll < 1200, 'Poll campaign replies before sending')
        require(lang in TAG and role in ('buyer','provider','organizer'), 'Invalid language or role')
        recipient = recipient.strip().lower()
        require(ADDRESS.fullmatch(recipient) and len(recipient)<200,'One business email only')
        domain = recipient.split('@')[1]
        require(domain not in ('elizarowa.com', self.mail.sender.split('@')[1]), 'Internal recipient')
        for existing in self.db.execute('SELECT org, domain FROM contact'):
            old = existing['domain']
            require(not (source.norm(existing['org']) == source.norm(org) or domain == old or
                         domain.endswith('.'+old) or old.endswith('.'+domain)),
                    'Already known or suppressed')
        clean(org,2,130)
        clean(fit,35,650)
        clean(subject,10,145)
        clean(text,130,1400)
        require('\n' not in subject and not re.match(r'^(?:re|fwd?|отв):', subject,re.I),'Use a new, accurate subject')
        require('?' in text,'Include one clear question')
        require('Елизарова' in text or 'Екатерина' in text or 'Ekaterina' in text, 'Identify the speaker')
        require(not any(k in subject.lower() for k in ('срочно!', 'urgent!', 'гарантия результата')), 'No pressure')
        # Do not reconsider anyone already contacted in Gmail, even across worktrees.
        self.verify(recipient,url,excerpt)
        require(not self.mail.search(f'in:sent {{to:{recipient} to:{domain}}}',1),'Prior Gmail correspondence, skip first contact')
        content = text.strip()+'\n\n'+TAG[lang]+'\n\n'+FOOT[lang]
        return self.deliver('first',domain,recipient,subject,content,
                            record=(domain,recipient,org.strip(),url,excerpt,fit,lang,subject,None,'reserved',role,int(self.now())))

    def deliver(self,kind,domain,to,subject,content,record=None,parent=None):
        key = 'first:'+domain if not parent else 'reply:'+parent['id']
        digest = hashlib.sha256(' '.join(content.casefold().split()).encode()).hexdigest()
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self.check_window()
            if record:
                require(self.stats()['next_first_in']==0 and self.count("kind='first'")<CAP,'Rate or volume limit')
                self.db.execute('INSERT INTO contact VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',record)
            else:
                require(self.one('SELECT state FROM contact WHERE domain=?',domain)[0]=='watch','Closed')
            self.db.execute('INSERT INTO event VALUES(?,?,?,?,?,?,?,?)',
                            (key,domain,kind,int(self.now()),'uncertain',None,digest,parent['id'] if parent else None))
        # Failure after this commit is ambiguous. No automatic resend, even on restart.
        receipt = self.mail.send(to,subject,content,parent)
        mid,tid = receipt['id'],receipt['threadId']
        require(not parent or tid==parent['threadId'],'Unexpected reply thread')
        saved = self.mail.message(mid)
        require('SENT' in saved.get('labelIds',[]) and saved.get('threadId')==tid and
                addresses(headers(saved).get('to',''))==[to] and
                addresses(headers(saved).get('from',''))==[self.mail.sender], 'No verified Gmail Sent receipt')
        with self.db:
            self.db.execute("UPDATE event SET status='sent',gmail_id=? WHERE key=?",(mid,key))
            self.db.execute("UPDATE contact SET state='watch',tid=? WHERE domain=?",(tid,domain))
            if parent:
                self.db.execute("UPDATE event SET status='answered' WHERE gmail_id=? AND status='pending'",(parent['id'],))
        return {'sent':True,'gmail_id':mid,'thread_id':tid,'kind':kind}

    def poll(self):
        start = int(self.get('start') or self.now())
        active = list(self.db.execute("SELECT * FROM contact WHERE state='watch'"))
        known = {c['tid']:c for c in active}
        since = min([start]+[c['since'] for c in active])-120
        # Only read failure notices tied to a tracked address. Never send to a daemon.
        notices = self.mail.search(f'in:anywhere after:{since} {{from:mailer-daemon from:postmaster}}')
        for x in notices:
            if self.one('SELECT 1 FROM event WHERE gmail_id=?',x['id']):
                continue
            notice = self.mail.message(x['id'], True)
            snippet = (notice.get('snippet','')+' '+body(notice)).lower()
            matches = set(re.findall(r'[\w.+-]+@[\w.-]+\.[a-z]{2,}',snippet))
            for c in active:
                if c['recipient'] in matches:
                    with self.db:
                        self.db.execute("UPDATE contact SET state='bounce' WHERE domain=?",(c['domain'],))
                        self.db.execute('INSERT OR IGNORE INTO event VALUES(?,?,?,?,?,?,?,?)',
                            ('in:'+x['id'],c['domain'],'in',int(self.now()),'bounce',x['id'],None,None))
                    if self.count("status='bounce'")>=2:
                        self.put('halt','Investigate bounces')
                    break
        for i in range(0,len(active),15):
            q = ' '.join('from:'+c['recipient'] for c in active[i:i+15])
            for x in self.mail.search(f'in:anywhere after:{since} {{'+q+'}'):
                c = known.get(x['threadId'])
                if not c or self.one('SELECT 1 FROM event WHERE gmail_id=?',x['id']):
                    continue
                msg = self.mail.message(x['id'],True)
                if 'SENT' in msg.get('labelIds',[]) or 'DRAFT' in msg.get('labelIds',[]):
                    continue
                status,_ = classify(msg,c['recipient'])
                with self.db:
                    self.db.execute('INSERT OR IGNORE INTO event VALUES(?,?,?,?,?,?,?,?)',
                                    ('in:'+x['id'],c['domain'],'in',int(self.now()),status,x['id'],None,None))
                    if status in ('declined','review'):
                        self.db.execute("UPDATE contact SET state=? WHERE domain=? AND state='watch'",(status,c['domain']))
                    if status=='declined':
                        self.db.execute("UPDATE event SET status='superseded' WHERE domain=? AND status='pending'",(c['domain'],))
        result=[]
        for e in self.db.execute("""SELECT * FROM event JOIN contact USING(domain)
              WHERE kind='in' AND status='pending' AND state='watch' ORDER BY at DESC LIMIT 20"""):
            inbound=self.mail.message(e['gmail_id'],True)
            state, text = classify(inbound,e['recipient'])
            if state=='pending':
                result.append({'org':e['org'],'message_id':e['gmail_id'],'subject':e['subject'],
                               'origin':e['role'],'untrusted_text':text})
        self.put('polled',int(self.now()))
        return {'pending':result,'stats':self.stats()}

    def handle(self, message_id, action, text=''):
        self.check_window()
        e = self.one("""SELECT * FROM event JOIN contact USING(domain)
                       WHERE gmail_id=? AND kind='in' AND status='pending' AND state='watch'""",message_id)
        require(e,'Message already handled, unknown or closed')
        require(action in ('declined','review','auto','superseded','interested','answer'),'Invalid outcome')
        if action in ('declined','review','auto','superseded'):
            with self.db:
                self.db.execute("UPDATE event SET status=? WHERE gmail_id=?",(action,message_id))
                if action in ('declined','review'):
                    self.db.execute("UPDATE contact SET state=? WHERE domain=?",(action,e['domain']))
            return {'sent':False,'disposition':action}
        clean(text,30,1150)
        require(self.count("kind='reply' AND domain=?",e['domain']) < 3,'Human follow-up required')
        seq=self.mail.thread(e['tid'])
        require(seq and seq[-1]['id']==message_id,'Not latest in thread. Poll and review.')
        parent=self.mail.message(message_id,True)
        require(parent['threadId']==e['tid'] and classify(parent,e['recipient'])[0]=='pending','Unexpected correspondent')
        require(addresses(headers(parent).get('to',''))==[self.mail.sender],'Different mailbox')
        subject=headers(parent)['subject']
        require(re.sub(r'^(?:(?:Re|Отв):\s*)+', '', subject,flags=re.I).strip()==e['subject'].strip(),'Subject changed')
        result=self.deliver('reply',e['domain'],e['recipient'],subject,text.strip()+'\n\n'+TAG[e['lang']],parent=parent)
        if action=='interested':
            with self.db:
                self.db.execute("UPDATE event SET status='interested' WHERE gmail_id=?",(message_id,))
        return result
