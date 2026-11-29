#!/usr/bin/env python3
"""One-off: which EPG sources have channels whose names match a pattern (e.g. JOKER / jk_ cinema channels).
python diag/find_channels.py 'jk|joker|джокер|bear' > diag-out/found.txt"""
import gzip, io, re, sys, urllib.request, xml.etree.ElementTree as ET
pat = re.compile(sys.argv[1], re.I)
for line in open('sources.txt', encoding='utf-8-sig'):
    url = line.strip()
    if not url or url.startswith('#'):
        continue
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (tv-epg diag)'})
        raw = urllib.request.urlopen(req, timeout=120).read()
        if raw[:2] == b'\x1f\x8b':
            raw = gzip.decompress(raw)
        hits, n, last = [], 0, {}
        for ev, el in ET.iterparse(io.BytesIO(raw)):
            if el.tag == 'channel':
                names = [d.text or '' for d in el.findall('display-name')]
                if any(pat.search(x) for x in names + [el.get('id') or '']):
                    hits.append((el.get('id'), names[:2]))
                el.clear()
            elif el.tag == 'programme':
                c = el.get('channel')
                if any(c == h[0] for h in hits):
                    last[c] = max(last.get(c, ''), el.get('stop') or '')
                    n += 1
                el.clear()
        print(f'== {url}: {len(hits)} matching channels, {n} programmes')
        for cid, names in hits[:40]:
            print('   ', cid, names, 'last', last.get(cid, '-'))
    except Exception as e:
        print(f'== {url}: ERROR {type(e).__name__} {str(e)[:80]}')
    sys.stdout.flush()
