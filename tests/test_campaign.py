import unittest
import tempfile
import base64
import contextlib
import io
from pathlib import Path
from email import policy, message_from_bytes
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import httpx

from gtm import source
from gtm.campaign import Campaign, WINDOW, PACE, classify
from gtm.google import Gmail, encoded
from gtm.report import report

EMAIL = "events@sample.example"
DOMAIN = "sample.example"
SUBJECT = "Практикум о школьной адаптации для родителей"
INVITE = 'Приглашаем спикеров, присылайте предложения для родительских вебинаров'
URL = "https://sample.example/speakers"
TEXT = ("Здравствуйте! Увидел, что вы приглашаете спикеров на встречи для родителей. "
        "Екатерина может разобрать два диалога об оценках после переезда. Подойдёт ли вам такая тема?")


def msg(mid, sender, to, text='', tid='thread1', sent=False, extra=None):
    headers={'From':sender,'To':to,'Subject':SUBJECT,'Message-ID':f'<{mid}@sample.example>'}
    headers.update(extra or {})
    return {'id':mid,'threadId':tid,'labelIds':['SENT'] if sent else ['INBOX'],
            'internalDate':'1700000040000','payload':{'mimeType':'text/plain',
            'headers':[{'name':k,'value':v} for k,v in headers.items()],
            'body':{'data':base64.urlsafe_b64encode(text.encode()).decode()}}}


class Mail:
    sender='manager@gmail.com'
    def __init__(self):
        self.all={}
        self.sent=[]
        self.old=[]
        self.bounces=[]
        self.lost=False
        self.dupe=False

    def search(self,q,maximum=500):
        if q.startswith('in:sent {subject:'):
            return self.old
        if q.startswith('in:sent'):
            return [1] if self.dupe else []
        if 'mailer-daemon' in q:
            return self.bounces
        return [v for v in self.all.values() if v.get('labelIds')==['INBOX']]

    def message(self,mid,full=False):
        return self.all[mid]

    def thread(self,tid):
        return [v for v in self.all.values() if v['threadId']==tid]

    def send(self,to,subject,text,parent):
        self.sent.append((to,subject,text,parent))
        if self.lost:
            raise TimeoutError
        mid='sent'+str(len(self.sent))
        item=msg(mid,self.sender,to,text,parent['threadId'] if parent else 'thread'+str(len(self.sent)), True)
        self.all[mid]=item
        return item


class TestCampaign(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.home=Path(td.name)
        self.mail=Mail()
        self.t=1700000000
        self.c=Campaign(self.home,self.mail,clock=lambda:self.t,verify=lambda *x:None)
        self.addCleanup(self.c.db.close)
        self.c.import_prior()
        self.c.start()
        self.c.poll()

    def first(self,to=EMAIL,org='Пример',text=TEXT):
        return self.c.first(org,to,'buyer',URL,INVITE,'Ищут спикеров по школьной адаптации для родителей',SUBJECT,text)

    def receive(self,text='Можно узнать подробности?',mid='reply1',**kwargs):
        self.mail.all[mid]=msg(mid,EMAIL,self.mail.sender,text,**kwargs)
        return self.c.poll()

    def test_success(self):
        r=self.first()
        self.assertEqual(r['gmail_id'],'sent1')
        self.assertEqual(self.c.stats()['sent_first'],1)
        self.assertIn('Дмитрий',self.mail.sent[0][2])
        self.assertEqual(len(self.receive()['pending']),1)
        self.assertEqual(len(self.c.poll()['pending']),1)
        self.c.handle('reply1','interested','Спасибо за интерес! Можем обсудить программу и удобные даты.')
        self.assertEqual(self.mail.sent[-1][3]['id'],'reply1')
        self.assertEqual(self.c.stats()['distinct_interested_new'],1)
        self.assertRaises(ValueError,self.c.handle,'reply1','answer',TEXT)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(report(self.home)['reply_verified'],1)
        self.assertNotIn('Спасибо за интерес',(self.home/'receipts.jsonl').read_text())

    def test_uncertain_never_retried(self):
        self.mail.lost=True
        self.assertRaises(TimeoutError,self.first)
        self.assertEqual(self.c.stats()['sent_first'],0)
        self.assertEqual(self.c.stats()['uncertain'],1)
        self.t+=250
        d=Campaign(self.home,self.mail,lambda:self.t,lambda *a:None)
        self.addCleanup(d.db.close)
        self.assertRaises(ValueError,d.check_window)
        self.assertRaises(ValueError,self.first)
        self.assertEqual(len(self.mail.sent),1)

    def test_no_receipt(self):
        self.mail.message=lambda *args: {'labelIds':['DRAFT']}
        self.assertRaises(ValueError,self.first)
        self.assertEqual(self.c.stats()['uncertain'],1)

    def test_wrong_gmail(self):
        self.mail.sender='other@gmail.com'
        self.assertRaises(ValueError,Campaign,self.home,self.mail)

    def test_limits(self):
        self.first()
        self.assertRaises(ValueError,self.first,'new@other.example','Other')
        self.t+=PACE
        self.assertRaises(ValueError,self.first,'other@sample.example')
        self.assertRaises(ValueError,self.first,'other@sample.example','Changed')
        self.t+=WINDOW
        self.assertEqual(self.c.start()['seconds_left'],0)
        self.assertRaises(ValueError,self.first,'new@other.example','Other')

    def test_120_distinct(self):
        for i in range(120):
            if i%6==0: self.c.poll()
            self.first(f'team@sample{i}.example',f'School {i}',TEXT+str(i))
            self.t+=PACE
        self.assertRaises(ValueError,self.first)
        self.assertEqual(self.c.stats()['sent_first'],120)
        self.assertEqual(len(self.mail.sent),120)

    def test_subdomain_and_org(self):
        self.first()
        self.t+=PACE
        self.assertRaises(ValueError,self.first,'a@learn.sample.example','Different',TEXT+' 1')
        self.assertRaises(ValueError,self.first,'b@other.example','ПРИМЕР',TEXT+' 2')
        self.assertEqual(len(self.mail.sent),1)

    def test_previous(self):
        self.mail.dupe=True
        self.assertRaises(ValueError,self.first)
        self.assertFalse(self.mail.sent)

    def test_historic(self):
        old=msg('old',self.mail.sender,EMAIL,sent=True,extra={'Subject':'Встреча для родителей в школе'})
        self.mail.all['old']=old
        self.mail.old=[old]
        self.c.import_prior()
        self.c.import_prior()
        self.assertEqual(self.c.stats()['historic_threads'],1)
        self.assertEqual(self.c.stats()['sent_first'],0)
        self.assertRaises(ValueError,self.first)

    def test_decline(self):
        self.first()
        self.assertFalse(self.receive('Просьба больше не пишите.')['pending'])
        self.assertRaises(ValueError,self.c.handle,'reply1','answer',TEXT)
        self.assertFalse(self.receive(mid='reply2')['pending'])

    def test_out_of_office(self):
        self.first()
        self.assertFalse(self.receive(extra={'Auto-Submitted':'auto-replied'})['pending'])
        self.assertEqual(len(self.mail.sent),1)

    def test_no_followup_or_new_thread(self):
        self.first()
        self.assertFalse(self.receive(tid='unrelated')['pending'])
        self.assertRaises(ValueError,self.c.handle,'sent1','answer',TEXT)
        self.assertRaises(ValueError,self.c.handle,'reply1','answer',TEXT)
        self.receive(mid='reply2')
        self.receive(mid='reply3')
        self.assertRaises(ValueError,self.c.handle,'reply2','answer',TEXT)

    def test_suppression_by_agent(self):
        self.first()
        self.receive()
        self.c.handle('reply1','declined')
        self.assertRaises(ValueError,self.c.handle,'reply1','answer',TEXT)
        self.assertEqual(len(self.mail.sent),1)

    def test_bounce(self):
        self.first()
        bounce=msg('dsn','mailer-daemon@googlemail.com',self.mail.sender, 'Failed for '+EMAIL,tid='error')
        self.mail.bounces=[bounce]
        self.mail.all['dsn']=bounce
        self.assertEqual(self.c.poll()['stats']['contacts']['bounce'],1)

    def test_review_only(self):
        for h in [{'From':'someone@other.example'},{'Reply-To':'other@sample.example'},{'Cc':'foo@example.org'}]:
            self.assertEqual(classify(msg('x',EMAIL,self.mail.sender,'test',extra=h),EMAIL),('review',''))
        self.first()
        self.assertFalse(self.receive('У нас есть диагноз...')['pending'])
        self.assertRaises(ValueError,self.c.handle,'reply1','answer',TEXT)

    def test_no_stale_inbox(self):
        self.t+=1260
        self.assertRaises(ValueError,self.first)
        self.c.poll()
        self.first()

    def test_stop(self):
        (self.home/'STOP').touch()
        self.assertRaises(ValueError,self.first)
        self.assertFalse(self.mail.sent)

    def test_injection(self):
        self.assertRaises(ValueError,self.first,'x@example.org\nBcc:other@example.com')
        self.assertRaises(ValueError,self.first,EMAIL,'Пример',TEXT+' https://example.org')
        self.assertRaises(ValueError,self.first,EMAIL,'Пример',TEXT+' [name]')
        self.assertFalse(self.mail.sent)


class TestProof(unittest.TestCase):
    def test_proof(self):
        html=f'<body>{INVITE} <a href="mailto:{EMAIL}">здесь</a></body>'
        source.verify(EMAIL,URL,INVITE,lambda p:source.visible(html))

    def test_reject(self):
        for content in ['Контакты '+EMAIL, INVITE, INVITE+' x'+EMAIL, '<script>'+INVITE+'</script> '+EMAIL,
                        INVITE+' '+('z'*800)+' '+EMAIL]:
            self.assertRaises(ValueError,source.verify,EMAIL,URL,INVITE,lambda p:source.visible(content))
        for bad in ['http://sample.example','https://127.0.0.1','https://sample.example.evil.org','https://evil.test@sample.example']:
            fn=Mock()
            self.assertRaises(ValueError,source.verify,EMAIL,bad,INVITE,fn)
            fn.assert_not_called()

    def test_ip(self):
        self.assertRaises(ValueError,source.download,urlsplit('https://127.0.0.1'))

    def test_reply_headers(self):
        parent=msg('abc',EMAIL,'owner@gmail.com')
        data=encoded('owner@gmail.com',EMAIL,SUBJECT,TEXT,parent)
        email=message_from_bytes(base64.urlsafe_b64decode(data['raw']),policy=policy.default)
        self.assertEqual(str(email['In-Reply-To']),'<abc@sample.example>')
        self.assertEqual(str(email['References']),'<abc@sample.example>')
        self.assertEqual(str(email['Subject']),SUBJECT)
        self.assertEqual(data['threadId'],'thread1')
        self.assertNotIn('Cc',email)
        self.assertNotIn('Bcc',email)

    def test_live_api_shape_mocked(self):
        def serve(r):
            self.assertEqual(r.headers['authorization'],'Bearer test')
            if r.url.path.endswith('profile'):
                return httpx.Response(200,json={'emailAddress':'x@gmail.com'})
            self.assertTrue(r.url.path.endswith('messages/send'))
            self.assertEqual(r.method,'POST')
            return httpx.Response(200,json={'threadId':'t','id':'m'})
        with httpx.Client(transport=httpx.MockTransport(serve)) as client:
            auth=SimpleNamespace(valid=True,token='test')
            self.assertRaises(ValueError,Gmail,'bad@gmail.com',auth,client)
            gmail=Gmail('x@gmail.com',auth,client)
            self.assertEqual(gmail.send(EMAIL,SUBJECT,TEXT)['id'],'m')


if __name__=='__main__':
    unittest.main()
