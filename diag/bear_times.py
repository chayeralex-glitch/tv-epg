#!/usr/bin/env python3
"""Разово (01.01.2027): у каналов Bear TV время в телегиде расходится с эфиром. Что говорит каждый источник про одни и те же каналы сегодня."""
import gzip, io, re, urllib.request, datetime as D, xml.etree.ElementTree as ET
WANT = re.compile(r'bear.?tv.*(кинодом|киномир|блокбастер|киноклассика|экран хит|movie ua|кинозал ua)|bear[-_]tv[-_](kinodom|kinomir|blokbaster|kinoklassika|ekran-hit|movie_ua|kinozal)', re.I)
now = D.datetime.now(D.timezone.utc); lo, hi = now - D.timedelta(hours=9), now + D.timedelta(hours=9)
def ts(s):
    s = s.strip(); m = re.match(r'(\d{12,14})\s*([+-]\d{4})?', s); t = D.datetime.strptime(m[1].ljust(14, '0'), '%Y%m%d%H%M%S'); z = m[2] or '+0000'
    return (t - D.timedelta(minutes=(1 if z[0] == '+' else -1) * (int(z[1:3]) * 60 + int(z[3:5])))).replace(tzinfo=D.timezone.utc)
print('сейчас UTC', now)
for line in open('sources.txt', encoding='utf-8-sig'):
    url = line.strip()
    if not url or url.startswith('#'): continue
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (tv-epg diag)'}), timeout=120); H = {k: r.headers.get(k) for k in ('Date', 'Last-Modified', 'Server')}; raw = r.read()
        if raw[:2] == b'\x1f\x8b': raw = gzip.decompress(raw)
        names, P = {}, {}
        for ev, el in ET.iterparse(io.BytesIO(raw)):
            if el.tag == 'channel':
                n = [d.text or '' for d in el.findall('display-name')]
                if any(WANT.search(x) for x in n + [el.get('id') or '']): names[el.get('id')] = n[:2]
                el.clear()
            elif el.tag == 'programme':
                c = el.get('channel')
                if c in names:
                    s = ts(el.get('start'))
                    if lo < s < hi: P.setdefault(c, []).append((s, el.get('start'), el.findtext('title')))
                el.clear()
        if not names: continue
        print(f'== {url} {len(raw)} {H}')
        for c, n in names.items():
            print('  #', c, n, len(P.get(c, [])))
            for s, o, t in sorted(P.get(c, [])): print('     ', s.strftime('%d %H:%M:%S'), '|', o, '|', (t or '')[:60])
    except Exception as e:
        print(f'== {url}: ERROR {type(e).__name__} {str(e)[:80]}')
