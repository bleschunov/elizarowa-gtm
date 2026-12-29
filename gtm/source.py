"""Check a single public invitation supplied by the researcher, never crawl a site."""
import http.client
import ipaddress
import re
import socket
import ssl
from html.parser import HTMLParser
from urllib.parse import urlsplit, unquote


def require(ok, why):
    if not ok:
        raise ValueError(why)


class Visible(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag in ('style','script','noscript','template'):
            self.skip += 1
        if not self.skip and tag == 'a':
            href = dict(attrs).get('href') or ''
            if href.lower().startswith('mailto:'):
                self.text.append(unquote(href[7:].split('?')[0]))

    def handle_endtag(self, tag):
        if tag in ('style','script','noscript','template'):
            self.skip = max(0, self.skip-1)

    def handle_data(self, data):
        if not self.skip:
            self.text.append(data)


def norm(s):
    return ' '.join(s.casefold().split())


def visible(html):
    parser = Visible()
    parser.feed(html)
    return norm(' '.join(parser.text))


def download(parsed):
    host = parsed.hostname
    addrs = socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)
    for a in addrs:
        ip = ipaddress.ip_address(a[4][0])
        require(ip.is_global and not ip.is_multicast, 'Non-public host')
    # Connect to the checked IP and verify TLS against the original DNS name.
    addr = next((a for a in addrs if a[0] == socket.AF_INET), addrs[0])
    conn = http.client.HTTPSConnection(host,timeout=12)
    try:
        with socket.socket(*addr[:3]) as raw:
            raw.settimeout(12)
            raw.connect(addr[4])
            conn.sock = ssl.create_default_context().wrap_socket(raw,server_hostname=host)
            conn.request('GET', (parsed.path or '/') + ('?'+parsed.query if parsed.query else ''),
                         headers={'User-Agent':'Elizarowa-Partnership-Verification/1.0','Accept':'text/html'})
            r = conn.getresponse()
            require(r.status == 200 and r.headers.get_content_type()=='text/html',
                    'Use the final accessible HTML page. No redirects, logins or challenges.')
            data = r.read(2_500_001)
            require(len(data)<=2_500_000, 'Large source, defer to manual review')
            return visible(data.decode(r.headers.get_content_charset() or 'utf8','replace'))
    finally:
        conn.close()


INVITE = re.compile(r'приглаша|принимаем|отправляйте|отправить заявку|присыла|прислат|направля|предложите|предложит[ье]|заявк|ищем|жд[её]м|напишите|пишите|предложения\s+(?:можно|отправ)|\b(?:submit|send|welcome|invite|apply|pitch|seeking|looking for|call for|accepting|please email|email us)\b|pozivamo|pošaljite|prijave')
KIND = re.compile(r'выступ|спикер|лектор|ведущ|вебинар|практикум|семинар|лекци|эксперт|тренер|тренинг|воркшоп|мастер.класс|психолог|проект|программ|партн[её]рств|сотрудничеств|workshop|speaker|webinar|training|trainer|facilitator|partnership|collaborat|proposal|predava|radionic|saradnj')
DENY = re.compile(r'не (?:принимаем|предлагать|рассматриваем)|при[её]м (?:заявок )?(?:закрыт|заверш)|no (?:pitches|solicitation)|submissions closed|applications closed')
PUBLIC_MAIL = {'gmail.com','outlook.com','yahoo.com','icloud.com','mail.ru','yandex.ru','proton.me','hotmail.com'}


def verify(address, url, excerpt, fetch=download):
    p = urlsplit(url)
    domain = address.rsplit('@',1)[-1]
    require(p.scheme=='https' and p.hostname and not p.username and not p.password and
            p.port in (None,443) and not p.fragment and len(url)<800, 'Use official HTTPS page')
    require(domain not in PUBLIC_MAIL and (p.hostname==domain or p.hostname.endswith('.'+domain)),
            "Official site and organisation mailbox must match. Otherwise manual review.")
    q = norm(excerpt)
    require(25<=len(q)<=450 and INVITE.search(q) and KIND.search(q) and not DENY.search(q),
            'Need explicit, current invitation for this type of proposal')
    content = fetch(p)
    spans = [m.start() for m in re.finditer(r'(?<![\w.+-])'+re.escape(address)+r'(?![\w-]|\.\w)',content)]
    good = any(q in content[max(0,i-600):i+600] for i in spans)
    require(good, 'Exact invitation and matching email absent or separated. Check source manually.')
