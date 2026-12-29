"""Read-only local evidence report. Does not need Google credentials."""
from pathlib import Path
import datetime
import os
import sqlite3
import json


def report(folder):
    os.umask(0o077)
    dbfile=folder/'outreach.sqlite'
    if not dbfile.exists():
        raise SystemExit('No local campaign yet.')
    db=sqlite3.connect(dbfile.as_uri()+'?mode=ro',uri=True)
    db.row_factory=sqlite3.Row
    rows=db.execute('''SELECT e.at,e.kind,e.status,e.gmail_id,c.org,c.role,c.tid,c.url
                       FROM event e JOIN contact c USING(domain) ORDER BY e.at''').fetchall()
    sent=[r for r in rows if r['status']=='sent' and r['gmail_id']]
    new=[r for r in sent if r['kind']=='first']
    responses=[r for r in rows if r['kind']=='in']
    report_data=dict(new_verified=len(new),reply_verified=len(sent)-len(new),
        unresolved=sum(r['status']=='uncertain' for r in rows),
        human_interest_new=len({r['tid'] for r in responses if r['status']=='interested' and r['role']!='prior'}),
        pending=sum(r['status']=='pending' for r in responses),
        bounces=sum(r['status']=='bounce' for r in responses),
        declined=sum(r['status']=='declined' for r in responses),
        manual_review=sum(r['status']=='review' for r in responses))
    print(json.dumps(report_data,ensure_ascii=False,indent=2))
    tmp=folder/('receipts.'+str(os.getpid())+'.tmp')
    with tmp.open('w',encoding='utf-8') as f:
        for row in rows:
            item=dict(row)
            item['utc']=datetime.datetime.fromtimestamp(item['at'],datetime.timezone.utc).isoformat()
            if row['tid']:
                item['gmail']='https://mail.google.com/mail/u/?authuser='+db.execute(
                    "SELECT v FROM settings WHERE k='account'").fetchone()[0]+'#all/'+row['tid']
            print(json.dumps(item,ensure_ascii=False),file=f)
    tmp.replace(folder/'receipts.jsonl')
    db.close()
    return report_data


if __name__=='__main__':
    report(Path(__file__).resolve().parents[1]/'local')
