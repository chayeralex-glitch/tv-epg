#!/usr/bin/env python3
"""Dark logos -> white copies, so they are visible on the player's dark background.

Alexey 29.11: Discovery, Disney, E!, Edge were black/navy on dark blue and hard to see.
A logo is recoloured only if it is mostly transparent (no own background) and its
visible part is dark. The white copy keeps the shape (alpha), is saved as PNG in
public/logos/ and the channel <icon> in epg.xml.gz is pointed to it.
Any failure leaves the guide as it was.

  python logos.py public/epg.xml.gz public/logos chayeralex-glitch/tv-epg
"""
import concurrent.futures as cf, gzip, hashlib, html, io, json, os, re, sys, urllib.request
from PIL import Image

BG_LUM = 0.035     # OTT Navigator dark blue background, relative luminance
MIN_CONTRAST = 2.0  # below this the logo is hard to see
MIN_TRANSPARENT = 0.12
MAX_BYTES = 3 * 2 ** 20
LIN = [(c / 255 / 12.92) if c <= 10 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in range(256)]
SRC = re.compile(r'(<icon src=")([^"]+)(")')


def fetch(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (tv-epg logos)'})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read(MAX_BYTES + 1)


def whiten(data):
    """PNG bytes of a white copy, or None if the logo is fine as it is."""
    im = Image.open(io.BytesIO(data))
    im.load()
    im = im.convert('RGBA')
    im.thumbnail((256, 256))
    px = list(im.getdata())
    if not px:
        return None
    vis = [p for p in px if p[3] > 128]
    if len(vis) < 0.02 * len(px) or 1 - len(vis) / len(px) < MIN_TRANSPARENT:
        return None  # empty, or has its own background
    lum = sum(0.2126 * LIN[r] + 0.7152 * LIN[g] + 0.0722 * LIN[b] for r, g, b, _ in vis) / len(vis)
    if (max(lum, BG_LUM) + 0.05) / (min(lum, BG_LUM) + 0.05) >= MIN_CONTRAST and lum > BG_LUM:
        return None  # bright enough against the background
    out = Image.new('RGBA', im.size)
    out.putdata([(255, 255, 255, a) for *_, a in px])
    buf = io.BytesIO()
    out.save(buf, 'PNG', optimize=True)
    return buf.getvalue()


def main(epg, outdir, repo):
    raw = f'https://raw.githubusercontent.com/{repo}/epg/logos/'
    with gzip.open(epg, 'rt', encoding='utf-8') as f:
        lines = f.readlines()
    urls = set()
    for ln in lines:
        if ln.startswith('<programme'):
            break
        for m in SRC.finditer(ln):
            urls.add(html.unescape(m.group(2)))
    os.makedirs(outdir, exist_ok=True)

    def one(url):
        try:
            data = fetch(url)
            if len(data) > MAX_BYTES:
                return url, None, 'big'
            png = whiten(data)
            if not png:
                return url, None, 'ok'
            name = hashlib.sha1(url.encode()).hexdigest()[:16] + '.png'
            with open(os.path.join(outdir, name), 'wb') as f:
                f.write(png)
            return url, raw + name, 'white'
        except Exception as e:  # unreadable logo: leave it
            return url, None, type(e).__name__

    new, stat = {}, {}
    with cf.ThreadPoolExecutor(16) as ex:
        for url, to, st in ex.map(one, sorted(urls)):
            stat[st] = stat.get(st, 0) + 1
            if to:
                new[url] = to

    def sub(m):
        to = new.get(html.unescape(m.group(2)))
        return m.group(1) + html.escape(to) + m.group(3) if to else m.group(0)

    tmp = epg + '.tmp'
    with gzip.open(tmp, 'wt', encoding='utf-8') as f:
        for ln in lines:
            f.write(SRC.sub(sub, ln) if ln.startswith('<channel') else ln)
    os.replace(tmp, epg)

    rep = os.path.join(os.path.dirname(epg), 'report.json')
    if os.path.exists(rep):
        with open(rep, encoding='utf-8') as f:
            r = json.load(f)
        r['logos_checked'], r['logos_whitened'], r['logos_status'] = len(urls), len(new), stat
        with open(rep, 'w', encoding='utf-8') as f:
            json.dump(r, f, ensure_ascii=False, indent=1)
    print(f'logos: {len(urls)} checked, {len(new)} whitened, {stat}', flush=True)


if __name__ == '__main__':
    main(*sys.argv[1:4])
