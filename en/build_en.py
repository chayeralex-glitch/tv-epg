#!/usr/bin/env python3
"""English free channels playlist (legal free / FAST services only): movies, series, cartoons, food, travel, documentary.

Sources: iptv-org (publicly available streams, English) + i.mjh.nz playlists of free ad-supported services
(Samsung TV Plus, Pluto TV, Plex, Roku) for English-speaking regions. Every stream is probed; dead and
low-quality ones are dropped; duplicates by name keep the best quality. Output: public-en/en.m3u + report.json.
Python 3.8+, standard library only.   python en/build_en.py
"""
import concurrent.futures as cf, json, os, re, sys, time, urllib.request
from urllib.parse import urljoin

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(os.path.dirname(HERE), 'public-en')
UA = 'Mozilla/5.0 (Linux; Android 11; TV) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36'

IPTV_ORG = 'https://iptv-org.github.io/iptv/languages/eng.m3u'
# i.mjh.nz no longer publishes playlists (29.11: only <region>.xml.gz guides).
# Ready daily playlists of the free ad-supported services (official APIs, EPG ids = i.mjh.nz):
# github.com/BuddyChewChew/app-m3u-generator (GitHub Actions, 03:00 UTC).
BUDDY = 'https://raw.githubusercontent.com/BuddyChewChew/app-m3u-generator/main/playlists/{}.m3u'
BUDDY_FILES = {'plutotv_us': 'us', 'plutotv_gb': 'uk', 'plutotv_ca': 'ca', 'samsungtvplus_us': 'us',
               'samsungtvplus_gb': 'uk', 'samsungtvplus_ca': 'ca', 'plex_us': 'us', 'plex_gb': 'uk',
               'plex_ca': 'ca', 'plex_au': 'au', 'roku_all': 'us', 'tubi_all': 'us'}
# our groups (Russian, as in Alexey's player) <- keywords in the source group-title / name
GROUPS = [
    ('🍳 Еда', r'food|cook|kitchen|chef|culinary|baking|recipe'),
    ('✈️ Путешествия', r'travel|adventure|explore|journey|destination|places'),
    ('🧸 Мультфильмы', r'animation|cartoon|kids|children|family|anime|toon'),
    ('🎬 Фильмы', r'movie|film|cinema|classic|western|thriller|horror|action'),
    ('📺 Сериалы', r'series|drama|sitcom|comedy|crime|mystery|reality|tv shows|entertainment'),
    ('🌍 Документальные', r'documentar|nature|science|history|wildlife|animal|discovery|space'),
]
SKIP = re.compile(r'news|sport|music|relig|shop|weather|business|legislat|xxx|adult|local|radio|lottery|auction|gaming|esport', re.I)
MIN_HEIGHT = 576  # drop streams whose best variant is below this (when known)


def get(url, limit=None, timeout=20):
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(limit) if limit else r.read(), r.geturl()


def parse_m3u(text, src):
    out, info = [], None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('#EXTINF'):
            info = line
        elif line and not line.startswith('#') and info:
            attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', info))
            name = info.rsplit(',', 1)[-1].strip()
            name = re.sub(r'\s*\((\d{3,4}p)\)', '', name).strip()
            out.append({'name': name, 'url': line, 'id': attrs.get('tvg-id', ''), 'logo': attrs.get('tvg-logo', ''),
                        'group': attrs.get('group-title', ''), 'src': src})
            info = None
    return out


EN_COUNTRIES = {'us', 'uk', 'ca', 'au', 'nz', 'ie'}  # 29.11 Alexey: no European channels in their own languages


def country(ch):
    if ch.get('cc'):
        return ch['cc']
    m = re.search(r'\.([a-z]{2})(?:@|$)', ch['id'] or '')
    return m.group(1) if m else ''


def our_group(ch):
    text = f"{ch['group']} {ch['name']}"
    if country(ch) not in EN_COUNTRIES:
        return None
    if re.search(r'\b(pga|golf|poker|nfl|nba|nhl|mlb|ufc|wwe|fishing|hunting|sport)', ch['name'], re.I):
        return None
    if re.search(r'\[(geo-blocked|not 24/7)\]', ch['name'], re.I):  # iptv-org marks: blocked outside a country / not always on
        return None
    if SKIP.search(ch['group'] or '') and not re.search(GROUPS[0][1] + '|' + GROUPS[1][1], text, re.I):
        return None
    for g, pat in GROUPS:
        if re.search(pat, text, re.I):
            return g
    return None


def probe(ch):
    """-> (ok, height) ; reads the playlist and, for a master, the best variant's resolution."""
    try:
        body, final = get(ch['url'], limit=200000, timeout=12)
        txt = body.decode('utf-8', 'ignore')
        if '#EXTM3U' not in txt[:200]:
            return False, 0
        hs = [int(h) for h in re.findall(r'RESOLUTION=\d+x(\d+)', txt)]
        if hs:
            return True, max(hs)
        if '#EXT-X-STREAM-INF' in txt:
            return True, 0
        # media playlist: must list segments
        return ('#EXTINF' in txt), 0
    except Exception:
        return False, 0


def main():
    t0 = time.time()
    cands, report, epgs = [], {'sources': []}, []
    try:
        body, _ = get(IPTV_ORG)
        items = parse_m3u(body.decode('utf-8', 'ignore'), 'iptv-org')
        cands += items
        report['sources'].append({'source': IPTV_ORG, 'channels': len(items)})
    except Exception as e:
        report['sources'].append({'source': IPTV_ORG, 'error': str(e)[:100]})
    for fn, cc in BUDDY_FILES.items():
        u = BUDDY.format(fn)
        try:
            body, _ = get(u)
            text = body.decode('utf-8', 'ignore')
            items = parse_m3u(text, fn)
            m = re.search(r'(?:url-tvg|x-tvg-url)="([^"]+)"', text[:2000])
            for e in (m.group(1).split(',') if m else []):
                if e.strip() and e.strip() not in epgs:
                    epgs.append(e.strip())
            for it in items:
                it['cc'] = cc
            cands += items
            report['sources'].append({'source': u, 'channels': len(items)})
        except Exception as e:
            report['sources'].append({'source': u, 'error': str(e)[:100]})
    picked = []
    for ch in cands:
        g = our_group(ch)
        if g:
            ch['ours'] = g
            picked.append(ch)
    print(f'candidates {len(cands)}, in our groups {len(picked)}', flush=True)
    with cf.ThreadPoolExecutor(48) as ex:
        res = list(ex.map(probe, picked))
    # 30.11 (Алексей): каналы, которые не играют из Израиля (проверка с его домашнего Bezeq) — en/il_bad.txt, по tvg-id или url.
    # Новые (не проверенные) остаются до следующей проверки.
    il_bad = set()
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'il_bad.txt'), encoding='utf-8') as f:
            il_bad = {l.split('\t', 1)[0].strip() for l in f if l.strip() and not l.startswith('#')}
    except FileNotFoundError:
        pass
    dropped_il = 0
    alive = []
    for ch, (ok, h) in zip(picked, res):
        # Plex из Израиля не играет совсем (0 из 94 — 404/403/429), выкидываем источник целиком
        if ch['src'].startswith('plex') or (il_bad and ((ch['id'] and ch['id'] in il_bad) or ch['url'] in il_bad)):
            dropped_il += 1
            continue
        if ok and (h == 0 or h >= MIN_HEIGHT):
            ch['h'] = h
            alive.append(ch)
    best = {}
    for ch in alive:
        k = re.sub(r'[^a-z0-9]', '', re.sub(r'\(.*?\)|\[.*?\]|\b(hd|fhd|uhd|4k|us|uk|gb)\b', '', ch['name'].lower()))
        if k not in best or ch['h'] > best[k]['h']:
            best[k] = ch
    final = sorted(best.values(), key=lambda c: ([g for g, _ in GROUPS].index(c['ours']), c['name'].lower()))
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, 'en.m3u'), 'w', encoding='utf-8') as f:
        f.write('#EXTM3U\n')
        for c in final:
            f.write(f'#EXTINF:-1 tvg-id="{c["id"]}" tvg-logo="{c["logo"]}" group-title="{c["ours"]}",{c["name"]}\n{c["url"]}\n')
    by_group = {}
    for c in final:
        by_group[c['ours']] = by_group.get(c['ours'], 0) + 1
    report.update({'built_utc': time.strftime('%Y-%m-%d %H:%M', time.gmtime()), 'candidates': len(cands),
                   'in_groups': len(picked), 'dropped_israel': dropped_il, 'alive': len(alive), 'final': len(final), 'by_group': by_group,
                   'by_source': {s: sum(1 for c in final if c['src'] == s) for s in sorted({c['src'] for c in final})},
                   'epg': epgs, 'seconds': int(time.time() - t0)})
    with open(os.path.join(OUT, 'report.json'), 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in report.items() if k != 'sources'}, ensure_ascii=False))


if __name__ == '__main__':
    main()
