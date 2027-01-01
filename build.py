#!/usr/bin/env python3
"""Own TV guide for all channels of channels.csv (adult channels are skipped).

For every channel it picks ONE source: the one whose timetable agrees with the most
independent sources, then the playlist tvg-id match, descriptions and length.
Israeli channels: Hebrew first, and among Hebrew guides epg.team first.
Output channel id = tvg-id from the playlist, so the player links it exactly.

Python 3.8+, standard library only.

  python build.py                       -> public/epg.xml.gz + public/report.json
  python build.py --make-grab-channels iptv-epg --sites yes.co.il,tv.mail.ru --out grab-channels
"""
import argparse, csv, datetime as dt, gzip, json, os, re, shutil, sys, tempfile, time, urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
NOW = dt.datetime.now(dt.timezone.utc)
NOW_MIN = int(NOW.timestamp() // 60)

# ---------- channel names ----------
_BRACKETS = re.compile(r'\[[^\]]*\]|\([^)]*\)')
_MARKS = re.compile(r'(?<![^\W_])(uhd|fhd|hd|sd|4k|50|hevc|orig|israel|il|ru)(?![^\W_])')
_ORIG = re.compile(r'\borig\b', re.I)
_JUNK = re.compile(r'[^\w+]|_')

# The five main Israeli channels have many names
CANON = {'11': 'kan11', 'kan11': 'kan11', 'כאן11': 'kan11', 'кан11': 'kan11', 'канал11': 'kan11',
         '12': 'keshet12', 'keshet12': 'keshet12', 'кешет12': 'keshet12', 'канал12': 'keshet12', 'קשת12': 'keshet12', 'ערוץ12': 'keshet12',
         '13': 'reshet13', 'reshet13': 'reshet13', 'רשת13': 'reshet13', 'ערוץ13': 'reshet13',
         '14': 'now14', 'now14': 'now14', 'ערוץ14': 'now14', 'עכשיו14': 'now14',
         '9': 'il9', 'ערוץ9': 'il9'}
NUMERIC = re.compile(r'^\d+$')


def name_key(name):
    k = _ORIG.sub('', name or '').lower()
    k = _BRACKETS.sub(' ', k)
    k = _MARKS.sub(' ', k)
    k = _JUNK.sub('', k)
    return k.replace('channel', '')


def canon_key(name, hebrew):
    """Key used for matching. Bare numbers only for the main Israeli channels."""
    k = name_key(name)
    if not k:
        return None
    if NUMERIC.match(k):
        return CANON[k] if hebrew and k in CANON else None
    return CANON.get(k, k)


# ---------- XMLTV ----------
def xmltv_minutes(t):
    """'20261128193000 +0200' -> minutes since epoch (UTC)."""
    if not t or len(t) < 12:
        return None
    t = t.strip()
    core = t[:14] if len(t) >= 14 and t[12:14].isdigit() else t[:12] + '00'
    try:
        d = dt.datetime.strptime(core, '%Y%m%d%H%M%S')
    except ValueError:
        return None
    m = re.search(r'([+-])(\d\d):?(\d\d)\s*$', t)
    off = 0
    if m:
        off = int(m.group(2)) * 60 + int(m.group(3))
        if m.group(1) == '-':
            off = -off
    return int(d.replace(tzinfo=dt.timezone.utc).timestamp() // 60) - off


def open_any(path):
    with open(path, 'rb') as f:
        head = f.read(2)
    return gzip.open(path, 'rb') if head == b'\x1f\x8b' else open(path, 'rb')


HEB = re.compile('[֐-׿]')
CYR = re.compile('[Ѐ-ӿ]')


class Stat:
    __slots__ = ('id', 'names', 'icon', 'starts', 'now', 'upcoming', 'desc', 'cyr', 'heb', 'last')

    def __init__(self, cid):
        self.id, self.names, self.starts, self.icon = cid, [], [], ''
        self.now, self.upcoming, self.desc, self.cyr, self.heb, self.last = False, 0, 0, 0, 0, 0


def scan(path):
    stats = {}
    with open_any(path) as f:
        ctx = ET.iterparse(f, events=('start', 'end'))
        _, root = next(ctx)
        if root.tag != 'tv':
            raise ValueError('not XMLTV')
        n = 0
        for ev, el in ctx:
            if ev != 'end':
                continue
            if el.tag == 'channel':
                cid = el.get('id') or ''
                s = stats.get(cid) or stats.setdefault(cid, Stat(cid))
                s.names += [(d.text or '').strip() for d in el.findall('display-name') if d.text]
                if not s.icon:
                    ic = next((i.get('src') for i in el.findall('icon') if (i.get('src') or '').startswith('http')), '')
                    s.icon = fix_icon(ic.strip())
                root.clear()
            elif el.tag == 'programme':
                cid = el.get('channel') or ''
                s = stats.get(cid) or stats.setdefault(cid, Stat(cid))
                a, b = xmltv_minutes(el.get('start')), xmltv_minutes(el.get('stop'))
                if a is not None:
                    b = b if b is not None else a
                    s.last = max(s.last, b)
                    if a <= NOW_MIN < b:
                        s.now = True
                    if NOW_MIN - 180 <= a < NOW_MIN + 1440:
                        s.starts.append(a)
                    if b > NOW_MIN and a < NOW_MIN + 3 * 1440:
                        s.upcoming += 1
                        d = next((x.text for x in el.findall('desc') if x.text and len(x.text.strip()) > 15), None)
                        if d:
                            s.desc += 1
                            if CYR.search(d):
                                s.cyr += 1
                            elif HEB.search(d):
                                s.heb += 1
                n += 1
                if n % 5000 == 0:
                    root.clear()
    return stats


def agree(a, b):
    if not a or not b:
        return 0.0
    sb = set(b)
    hit = sum(1 for t in a if any((t + d) in sb for d in range(-5, 6)))
    return hit / len(a)


# ---------- our channels ----------
class Group:
    def __init__(self, key):
        self.key, self.names, self.ids, self.il, self.cands, self.group = key, [], [], False, [], ''


def load_channels(path):
    groups, adult = {}, 0
    with open(path, encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            if str(r.get('adult', '0')).strip() == '1':
                adult += 1
                continue
            name, tvg, grp = (r.get('name') or '').strip(), (r.get('tvg_id') or '').strip(), r.get('group') or ''
            il = name.endswith(' IL') or bool(re.search('Изра|Israel|ישראל', grp))
            k = canon_key(name, il)
            if not k:
                k = 'name:' + name  # a bare number that is not a main Israeli channel: matched by id only
            g = groups.get(k) or groups.setdefault(k, Group(k))
            if name not in g.names:
                g.names.append(name)
            if tvg and tvg not in g.ids:
                g.ids.append(tvg)
            g.il = g.il or il
            g.group = g.group or grp
    return groups, adult


def add_m3u_channels(path_or_url, groups):
    """Extra channels from an M3U (e.g. the English playlist, branch en): name, tvg-id, group-title."""
    n = 0
    try:
        if re.match(r'https?://', path_or_url):
            req = urllib.request.Request(path_or_url, headers={'User-Agent': 'Mozilla/5.0 (tv-epg builder)'})
            text = urllib.request.urlopen(req, timeout=60).read().decode('utf-8', 'ignore')
        elif os.path.exists(path_or_url):
            text = open(path_or_url, encoding='utf-8-sig').read()
        else:
            return 0
    except Exception as e:
        print(f'extra m3u {path_or_url}: {e}', flush=True)
        return 0
    for m in re.finditer(r'#EXTINF[^\n]*?tvg-id="([^"]*)"[^\n]*?group-title="([^"]*)"[^\n]*,([^\n]+)', text):
        tvg, grp, name = m.group(1).strip(), m.group(2), m.group(3).strip()
        k = canon_key(name, False) or 'name:' + name
        g = groups.get(k) or groups.setdefault(k, Group(k))
        if name not in g.names:
            g.names.append(name)
        if tvg and tvg not in g.ids:
            g.ids.append(tvg)
        g.group = g.group or grp
        n += 1
    return n


def load_aliases(path, groups):
    """aliases.csv: name,channel -- Alexey's own names in OTT Navigator, added as display-name."""
    n = 0
    if not os.path.exists(path):
        return n
    with open(path, encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            name, chan = (r.get('name') or '').strip(), (r.get('channel') or '').strip()
            if not name or not chan:
                continue
            for k in {canon_key(chan, True), canon_key(chan, False)} - {None}:
                g = groups.get(k)
                if g and name not in g.names:
                    g.names.append(name)
                    n += 1
    return n



# ---------- logos (tv-logo/tv-logos, only for channels whose source gave no icon) ----------
LOGO_RAW = 'https://raw.githubusercontent.com/tv-logo/tv-logos/main/'
_LOGO_CC = re.compile(r'-[a-z]{2,3}$')
COUNTRY_WORDS = {'израил': 'israel', 'росси': 'russia', 'украин': 'ukraine', 'герман': 'germany', 'франц': 'france',
                 'итал': 'italy', 'испан': 'spain', 'турц': 'turkey', 'польш': 'poland', 'великобрит': 'united-kingdom',
                 'англ': 'united-kingdom', 'сша': 'united-states', 'usa': 'united-states', 'uk': 'united-kingdom',
                 'беларус': 'world-europe', 'казах': 'world-asia', 'армен': 'world-asia', 'грузи': 'world-europe'}
SUFFIX_COUNTRY = {'il': 'israel', 'ru': 'russia', 'ua': 'ukraine', 'de': 'germany', 'fr': 'france', 'it': 'italy',
                  'es': 'spain', 'tr': 'turkey', 'pl': 'poland', 'uk': 'united-kingdom', 'us': 'united-states'}
IPTVORG = ({}, {})
FALLBACK_FOLDERS = ['international', 'united-states', 'united-kingdom', 'world-europe', 'world-middle-east',
                    'world-asia', 'world-africa', 'world-latin-america']


def load_logo_tree(path):
    """logos-tree.txt (git ls-tree of tv-logos) -> {folder: {key: path}}."""
    tree = {}
    if not path or not os.path.exists(path):
        return tree
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line.startswith('countries/') or not line.endswith('.png'):
                continue
            parts = line.split('/')
            if len(parts) != 3:
                continue
            folder, slug = parts[1], parts[2][:-4]
            k = name_key(_LOGO_CC.sub('', slug))
            if k:
                tree.setdefault(folder, {}).setdefault(k, line)
    return tree


def load_logo_overrides(path):
    """logos.csv: name,logo -- logo is a full URL or a tv-logos path like israel/house-plus-il."""
    out = {}
    if not os.path.exists(path):
        return out
    with open(path, encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            name, logo = (r.get('name') or '').strip(), (r.get('logo') or '').strip()
            if not name or not logo:
                continue
            if not logo.startswith('http'):
                logo = LOGO_RAW + 'countries/' + logo + ('' if logo.endswith('.png') else '.png')
            out[name_key(name)] = logo
    return out


# icon hosts seen empty in OTT Navigator (29.11: Home Plus, Hop!, HOT 3, Keshet 12, Kan 11)
WEAK_ICON_HOSTS = ('stream.u7c.biz', 'only4.tv', 'images.frp1.ott.kaltura.com')


_WM = re.compile(r'^https?://(?:upload|thumb)\.wikimedia\.org/wikipedia/([a-z]+)/(?:thumb/)?([0-9a-f])/([0-9a-f]{2})/([^/?#]+\.svg)$', re.I)


def fix_icon(url):
    """Players do not draw SVG: Wikimedia SVG -> its 250px PNG thumbnail (29.11: Discovery IL empty)."""
    m = _WM.match(url or '')
    if m:
        wiki, a, ab, fn = m.groups()
        return f'https://upload.wikimedia.org/wikipedia/{wiki}/thumb/{a}/{ab}/{fn}/250px-{fn}.png'
    return url


def weak_icon(url):
    if (urlparse(url).hostname or '') in WEAK_ICON_HOSTS:
        return True
    return urlparse(url).path.lower().endswith('.svg')  # an SVG the player cannot draw


def country_folders(g):
    folders = []
    if g.il:
        folders.append('israel')
    for nm in g.names:
        m = re.search(r'\b([A-Za-z]{2})\s*$', nm)
        if m and m.group(1).lower() in SUFFIX_COUNTRY:
            folders.append(SUFFIX_COUNTRY[m.group(1).lower()])
        if CYR.search(nm):
            folders.append('russia')
    grp = (g.group or '').lower()
    for word, folder in COUNTRY_WORDS.items():
        if re.search(r'(?<![a-zа-я])' + word, grp):
            folders.append(folder)
    for folder in re.findall(r'[a-z]+(?: [a-z]+)*', grp):
        folders.append(folder.replace(' ', '-'))
    seen, res = set(), []
    for f in folders:
        if f not in seen:
            seen.add(f)
            res.append(f)
    return res


def find_logo(g, tree, overrides):
    keys = [name_key(n) for n in g.names]
    for k in keys:
        if k in overrides:
            return overrides[k]
    if not tree and not IPTVORG[0]:
        return ''
    own = [f for f in country_folders(g) if f in tree]
    for folders, short_ok in ((own, True), ([], False), (FALLBACK_FOLDERS, False)):
        if not folders and short_ok is False and IPTVORG[0]:
            u = find_iptvorg(g, IPTVORG)
            if u:
                return u
            continue
        for f in folders:
            idx = tree.get(f, {})
            for k in keys:
                if not k or (not short_ok and (len(k) < 4 or NUMERIC.match(k))):
                    continue
                if k in idx:
                    return LOGO_RAW + idx[k]
    return ''


# ---------- logos from iptv-org/database (data/channels.csv + data/logos.csv) ----------
FOLDER_CC = {'israel': 'IL', 'russia': 'RU', 'ukraine': 'UA', 'germany': 'DE', 'france': 'FR', 'italy': 'IT',
             'spain': 'ES', 'turkey': 'TR', 'poland': 'PL', 'united-kingdom': 'UK', 'united-states': 'US'}


def load_iptvorg(folder):
    """-> (by_id {id_lower: url}, by_key {key: [(country, url)]}); empty if the folder is missing."""
    by_id, by_key = {}, {}
    ch_csv, lg_csv = os.path.join(folder or '', 'data', 'channels.csv'), os.path.join(folder or '', 'data', 'logos.csv')
    if not folder or not os.path.exists(ch_csv) or not os.path.exists(lg_csv):
        return by_id, by_key
    best = {}
    with open(lg_csv, encoding='utf-8', newline='') as f:
        for r in csv.DictReader(f):
            url = fix_icon((r.get('url') or '').strip())
            if not url.startswith('https://') or weak_icon(url):
                continue
            try:
                w = int(r.get('width') or 0)
            except ValueError:
                w = 0
            rank = (not r.get('feed'), (r.get('in_use') or '').upper() == 'TRUE', (r.get('format') or '') != 'SVG', min(w, 600))
            cid = r.get('channel') or ''
            if cid not in best or rank > best[cid][0]:
                best[cid] = (rank, url)
    with open(ch_csv, encoding='utf-8', newline='') as f:
        for r in csv.DictReader(f):
            cid = r.get('id') or ''
            if cid not in best or (r.get('is_nsfw') or '').upper() == 'TRUE':
                continue
            url, cc = best[cid][1], (r.get('country') or '').upper()
            by_id[cid.lower()] = url
            names = [r.get('name') or ''] + [a for a in (r.get('alt_names') or '').split(';') if a]
            for nm in names:
                k = name_key(nm)
                if k:
                    by_key.setdefault(k, []).append((cc, url))
    return by_id, by_key


_CC_TAIL = re.compile(r'\s+([A-Z]{2})$')
_SKIP_CC = {'HD', 'TV', 'SD', 'FM', 'XL', 'UHD'}


def logo_keys(g):
    """[(key, country)] for each name: country code at the end of the name is cut off and kept."""
    out = []
    for nm in g.names:
        cc, base = '', re.sub(r'\s+(?:F?HD|UHD|4K|SD|HEVC|orig)\b', ' ', nm, flags=re.I).strip()
        m = _CC_TAIL.search(base)
        if m and m.group(1) not in _SKIP_CC:
            cc, base = m.group(1), base[:m.start()]
        k = name_key(base)
        if k:
            out.append((k, 'GB' if cc == 'UK' else cc))
    return out


def find_iptvorg(g, org):
    by_id, by_key = org
    for i in g.ids:
        u = by_id.get(i.lower())
        if u:
            return u
    pairs = logo_keys(g)
    ccs = {FOLDER_CC[f] for f in country_folders(g) if f in FOLDER_CC} | {cc for _, cc in pairs if cc}
    if 'UK' in ccs:
        ccs.add('GB')
    for k, _ in pairs:
        own = [u for cc, u in by_key.get(k) or [] if cc in ccs]
        if own:
            return own[0]
    for k, _ in pairs:
        if len(k) < 3 or NUMERIC.match(k):
            continue
        hits = by_key.get(k) or []
        if not hits:
            continue
        if len({u for _, u in hits}) == 1:
            return hits[0][1]
        for pref in ('INT', 'US', 'GB'):
            u = next((u for cc, u in hits if cc == pref), '')
            if u:
                return u
    return ''


# ---------- cinema channels without any guide: a constant "what is on" programme ----------
# 29.11 (Alexey): JOKER / jk_ / Bear TV cinema channels exist in sources only by name, with no programmes.
# A real guide, when a source has one, always wins: placeholders are made only for channels left without it.
CINEMA_GROUP = re.compile(r'кинозал|кінозал', re.I)
CINEMA_NAME = re.compile(r'^(jk[ _]|joker\b|bear tv\b)', re.I)
_CIN_PREFIX = re.compile(r'^(jk[ _]+|joker\s*:?\s*|bear tv\s+)', re.I)
_CIN_SUFFIX = re.compile(r'(\s+(uhd|fhd|hd|4k|ua|ru|de|il))+\s*$', re.I)


def is_cinema(g):
    return bool(CINEMA_GROUP.search(g.group or '')) or any(CINEMA_NAME.search(n) for n in g.names)


def cinema_title(g):
    nm = next((n for n in g.names if not n.lower().startswith('jk_')), g.names[0])
    t = _CIN_SUFFIX.sub('', _CIN_PREFIX.sub('', nm).replace('_', ' ')).strip()
    return t or nm


def load_placeholders(path):
    """placeholders.csv: name,title,desc -- own text for a cinema channel (name = any channel name)."""
    out = {}
    if os.path.exists(path):
        with open(path, encoding='utf-8-sig', newline='') as f:
            for r in csv.DictReader(f):
                k = name_key(r.get('name') or '')
                if k:
                    out[k] = ((r.get('title') or '').strip(), (r.get('desc') or '').strip())
    return out


def load_shifts(path):
    """shifts.csv: name,minutes,note -- the channel's own guide runs ahead (+) of or behind (-) the picture. Measured by eye."""
    out = {}
    if os.path.exists(path):
        with open(path, encoding='utf-8-sig', newline='') as f:
            for r in csv.DictReader(f):
                k = name_key(r.get('name') or '')
                try:
                    m = int((r.get('minutes') or '').strip())
                except ValueError:
                    continue
                if k and m:
                    out[k] = m
    return out


def utc_text(minutes):
    return dt.datetime.fromtimestamp(minutes * 60, dt.timezone.utc).strftime('%Y%m%d%H%M%S +0000')


def placeholder_programmes(ids, title, desc, frm, to, block=240):
    """4-hour blocks covering [frm, to) minutes (UTC), aligned to the block."""
    t = frm - frm % block
    while t < to:
        a = dt.datetime.fromtimestamp(t * 60, dt.timezone.utc).strftime('%Y%m%d%H%M%S +0000')
        b = dt.datetime.fromtimestamp((t + block) * 60, dt.timezone.utc).strftime('%Y%m%d%H%M%S +0000')
        for i in ids:
            el = ET.Element('programme', start=a, stop=b, channel=i)
            ET.SubElement(el, 'title', lang='ru').text = title
            ET.SubElement(el, 'desc', lang='ru').text = desc
            yield ET.tostring(el, encoding='unicode')
        t += block


def family(src):
    if src.startswith('grab:'):
        return src
    h = urlparse(src).hostname or src
    return 'iptv' if h in ('iptv.pm', 'iptv.online') else h


def download(url, path):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (tv-epg builder)'})
    with urllib.request.urlopen(req, timeout=120) as r, open(path, 'wb') as f:
        total = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            total += len(chunk)
            if total > 700 * 2 ** 20:
                raise ValueError('too big')
            f.write(chunk)
    return total


def read_sources(path):
    with open(path, encoding='utf-8-sig') as f:
        return [l.strip() for l in f if l.strip().startswith(('http://', 'https://'))]


def build(args):
    groups, adult = load_channels(args.channels)
    by_id = {}
    for g in groups.values():
        for i in g.ids:
            by_id.setdefault(i, g)
    print(f'channels: {len(groups)} unique (adult skipped: {adult})', flush=True)
    print(f'aliases added: {load_aliases(args.aliases, groups)}', flush=True)
    for x in args.extra_m3u or []:
        print(f'extra channels from {x}: {add_m3u_channels(x, groups)}', flush=True)

    work = tempfile.mkdtemp(prefix='epg-')
    sources = [(u, u) for u in read_sources(args.sources)]
    for x in args.extra_sources or []:  # e.g. report.json of the English playlist: its guides (i.mjh.nz, Tubi)
        try:
            req = urllib.request.Request(x, headers={'User-Agent': 'Mozilla/5.0 (tv-epg builder)'})
            for u in json.loads(urllib.request.urlopen(req, timeout=60).read()).get('epg', []):
                if u not in [a for a, _ in sources]:
                    sources.append((u, u))
        except Exception as e:
            print(f'extra sources {x}: {e}', flush=True)
    if os.path.isdir(args.grab_dir):
        for fn in sorted(os.listdir(args.grab_dir)):
            if fn.endswith(('.xml', '.xml.gz')):
                sources.append(('grab:' + fn.split('.xml')[0], os.path.join(args.grab_dir, fn)))
    report = []
    try:
        for n, (src, loc) in enumerate(sources, 1):
            row = {'source': src.split('?')[0], 'status': '', 'channels': 0, 'ours': 0}
            path = loc
            t0 = time.time()
            try:
                if not src.startswith('grab:'):
                    path = os.path.join(work, f'source{n}.bin')
                    row['mb'] = round(download(loc, path) / 2 ** 20, 1)
                stats = scan(path)
                row['status'], row['channels'] = 'ok', len(stats)
            except Exception as e:  # one bad source must not stop the build
                row['status'] = f'{type(e).__name__}: {str(e)[:80]}'
                report.append(row)
                print(f'{n}/{len(sources)} {row["source"]}: {row["status"]}', flush=True)
                if path != loc and os.path.exists(path):
                    os.remove(path)
                continue
            index = {}
            for s in stats.values():
                if not s.upcoming:
                    continue
                for nm in s.names:
                    k = canon_key(nm, s.heb > 0)
                    if k and k not in index:
                        index[k] = s
            fam = family(src)
            hits = 0
            for g in groups.values():
                found = []
                for i in g.ids:
                    s = stats.get(i)
                    if s and s.upcoming:
                        found.append((s, True))
                s = index.get(g.key)
                if s:
                    found.append((s, False))
                seen = set()
                for s, by_tvg in found:
                    if s.id in seen:
                        continue
                    seen.add(s.id)
                    g.cands.append({'src': src, 'path': path, 'fam': fam, 'id': s.id, 'by_id': by_tvg, 'icon': s.icon,
                                    'starts': s.starts, 'now': s.now, 'desc': s.desc / s.upcoming,
                                    'text': (s.cyr + s.heb) / s.upcoming, 'heb': s.heb / s.upcoming,
                                    'days': round((s.last - NOW_MIN) / 1440, 1)})
                if found:
                    hits += 1
            row['ours'] = hits
            report.append(row)
            print(f'{n}/{len(sources)} {row["source"]}: ok, {row["channels"]} channels, ours {hits}, '
                  f'{int(time.time() - t0)} s', flush=True)
            del stats, index

        # pick one source per channel
        picks = {}
        for g in groups.values():
            if not g.cands:
                continue
            fams = {c['fam'] for c in g.cands}
            for c in g.cands:
                others = fams - {c['fam']}
                ok = sum(1 for f in others
                         if any(o['fam'] == f and agree(c['starts'], o['starts']) >= 0.7 for o in g.cands))
                c['confirm'], c['of'] = ok, len(others)
                score = (2000 if c['now'] else 0) + (3000 * ok / len(others) if others else 0) \
                    + (600 if c['by_id'] else 0) + 2000 * c['desc'] + 300 * c['text'] + 800 * min(max(c['days'], 0), 3)
                if g.il:
                    score += 6000 * c['heb'] + (5000 if c['fam'] == 'epg.team' and c['heb'] > 0.5 else 0)
                c['score'] = score
            picks[g.key] = max(g.cands, key=lambda c: c['score'])

        # write
        os.makedirs(os.path.dirname(os.path.abspath(args.out)) or '.', exist_ok=True)
        tmp_out = os.path.join(work, 'epg.xml.gz')
        frm, to = NOW_MIN - 360, int(dt.datetime.combine(NOW.date() + dt.timedelta(days=4), dt.time(),
                                                         tzinfo=dt.timezone.utc).timestamp() // 60)
        used, wanted = set(), {}
        shifts, id_shift = load_shifts(args.shifts), {}
        programmes = icons = logo_added = logo_only = 0
        logo_tree = load_logo_tree(args.logo_tree)
        logo_over = load_logo_overrides(args.logos)
        global IPTVORG
        IPTVORG = load_iptvorg(args.iptvorg)
        print(f'time shifts: {shifts}', flush=True)
        print(f'iptv-org logos: {len(IPTVORG[0])}', flush=True)
        print(f'logo folders: {len(logo_tree)}, overrides: {len(logo_over)}', flush=True)
        with gzip.open(tmp_out, 'wt', encoding='utf-8') as out:
            out.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="tv-epg">\n')
            for key, c in picks.items():
                g = groups[key]
                ids = [i for i in (g.ids or [g.names[0]]) if i not in used]
                if not ids:
                    continue
                used.update(ids)
                sh = next((shifts[k] for k in (name_key(n) for n in g.names) if k in shifts), 0)
                if sh:
                    id_shift.update(dict.fromkeys(ids, sh))
                for i in ids:
                    ch = ET.Element('channel', id=i)
                    for nm in g.names:
                        ET.SubElement(ch, 'display-name').text = nm
                    icon = next((u for u in [c.get('icon')] + [o.get('icon') for o in g.cands]
                                 if u and not weak_icon(u)), '') or c.get('icon') or ''
                    logo = find_logo(g, logo_tree, logo_over)
                    # tv-logos wins for Israeli channels and over icon hosts that the player cannot open
                    if logo and (not icon or g.il or weak_icon(icon)):
                        icon = logo
                        logo_added += 1
                    if icon and not weak_icon(icon):
                        ET.SubElement(ch, 'icon', src=icon)
                        icons += 1
                    out.write(ET.tostring(ch, encoding='unicode') + '\n')
                wanted.setdefault(c['path'], {}).setdefault(c['id'], []).extend(ids)
            # channels without a guide: logo only, so the player still shows it;
            # cinema channels also get a constant "what is on" programme
            holders, own_text = [], load_placeholders(args.placeholders)
            for key, g in groups.items():
                if key in picks:
                    continue
                icon = find_logo(g, logo_tree, logo_over)
                cinema = is_cinema(g)
                if not icon and not cinema:
                    continue
                ids = [i for i in (g.ids or [g.names[0]]) if i not in used]
                if not ids:
                    continue
                used.update(ids)
                for i in ids:
                    ch = ET.Element('channel', id=i)
                    for nm in g.names:
                        ET.SubElement(ch, 'display-name').text = nm
                    if icon:
                        ET.SubElement(ch, 'icon', src=icon)
                        icons += 1
                    out.write(ET.tostring(ch, encoding='unicode') + '\n')
                if cinema:
                    title0 = cinema_title(g)
                    own = next((own_text[k] for k in (name_key(n) for n in g.names) if k in own_text), ('', ''))
                    title = own[0] or f'«{title0}» — нонстоп'
                    desc = own[1] or (f'Кинозал: «{title0}» круглосуточно. Точного расписания у канала нет '
                                      f'— это постоянная запись нашего телегида.')
                    holders.append((ids, title, desc))
                elif icon:
                    logo_only += 1
            for ids, title, desc in holders:
                for line in placeholder_programmes(ids, title, desc, NOW_MIN - 360, NOW_MIN + 3 * 1440):
                    out.write(line + '\n')
                    programmes += 1
            for path, chans in wanted.items():
                with open_any(path) as f:
                    ctx = ET.iterparse(f, events=('start', 'end'))
                    _, root = next(ctx)
                    for ev, el in ctx:
                        if ev != 'end' or el.tag != 'programme':
                            continue
                        ids = chans.get(el.get('channel') or '')
                        if ids:
                            a, b = xmltv_minutes(el.get('start')), xmltv_minutes(el.get('stop'))
                            sh = id_shift.get(ids[0], 0)
                            if sh and a is not None:
                                a += sh
                                el.set('start', utc_text(a))
                                if b is not None:
                                    b += sh
                                    el.set('stop', utc_text(b))
                            if a is not None and (b if b is not None else a) > frm and a < to:
                                el.tail = None
                                for i in ids:
                                    el.set('channel', i)
                                    out.write(ET.tostring(el, encoding='unicode').strip() + '\n')
                                    programmes += 1
                        root.clear()
            out.write('</tv>\n')
        shutil.move(tmp_out, args.out)

        with_desc = sum(1 for c in picks.values() if c['desc'] >= 0.5)
        il = [g for g in groups.values() if g.il]
        summary = {
            'built_utc': NOW.strftime('%Y-%m-%d %H:%M'),
            'channels_total': len(groups), 'adult_skipped': adult, 'channel_icons': icons, 'icons_from_tv_logos': logo_added, 'logo_only_channels': logo_only, 'cinema_placeholders': len(holders),
            'channels_with_guide': len(picks), 'with_descriptions': with_desc,
            'matched_by_playlist_id': sum(1 for c in picks.values() if c['by_id']),
            'israeli': len(il), 'israeli_with_guide': sum(1 for g in il if g.key in picks),
            'israeli_hebrew': sum(1 for g in il if g.key in picks and picks[g.key]['heb'] > 0.5),
            'israeli_from_epg_team': sum(1 for g in il if g.key in picks and picks[g.key]['fam'] == 'epg.team'),
            'shifted_channels': len(id_shift), 'programmes': programmes, 'size_mb': round(os.path.getsize(args.out) / 2 ** 20, 1),
            'sources': report,
        }
        with open(os.path.join(os.path.dirname(os.path.abspath(args.out)), 'report.json'), 'w', encoding='utf-8') as f:
            json.dump(summary, f, ensure_ascii=False, indent=1)
        print(json.dumps({k: v for k, v in summary.items() if k != 'sources'}, ensure_ascii=False))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def make_grab_channels(args):
    """Writes <site>.channels.xml with only our channels, for iptv-org/epg grab."""
    groups, _ = load_channels(args.channels)
    keys = set(groups)
    os.makedirs(args.out, exist_ok=True)
    for site in [s.strip() for s in args.sites.split(',') if s.strip()]:
        src = os.path.join(args.make_grab_channels, 'sites', site, f'{site}.channels.xml')
        if not os.path.exists(src):
            print(f'{site}: no channels file', flush=True)
            continue
        tree = ET.parse(src)
        keep = [c for c in tree.getroot().findall('channel')
                if canon_key(c.text or '', (c.get('lang') or '') == 'he') in keys]
        if not keep:
            print(f'{site}: none of our channels', flush=True)
            continue
        root = ET.Element('channels')
        root.extend(keep)
        ET.ElementTree(root).write(os.path.join(args.out, f'{site}.channels.xml'), encoding='utf-8', xml_declaration=True)
        print(f'{site}: {len(keep)} channels', flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--channels', default=os.path.join(HERE, 'channels.csv'))
    p.add_argument('--aliases', default=os.path.join(HERE, 'aliases.csv'))
    p.add_argument('--placeholders', default=os.path.join(HERE, 'placeholders.csv'))
    p.add_argument('--shifts', default=os.path.join(HERE, 'shifts.csv'))
    p.add_argument('--extra-m3u', action='append', help='more channels from an M3U file or URL')
    p.add_argument('--extra-sources', action='append', help='JSON with "epg": [guide URLs]')
    p.add_argument('--sources', default=os.path.join(HERE, 'sources.txt'))
    p.add_argument('--logos', default=os.path.join(HERE, 'logos.csv'))
    p.add_argument('--iptvorg', default=os.path.join(HERE, 'iptv-db'))
    p.add_argument('--logo-tree', default=os.path.join(HERE, 'logos-tree.txt'))
    p.add_argument('--grab-dir', default=os.path.join(HERE, 'grab'))
    p.add_argument('--out', default=os.path.join(HERE, 'public', 'epg.xml.gz'))
    p.add_argument('--make-grab-channels', metavar='IPTV_ORG_EPG_DIR')
    p.add_argument('--sites', default='')
    a = p.parse_args()
    if a.make_grab_channels:
        a.out = a.out if not a.out.endswith('.gz') else os.path.join(HERE, 'grab-channels')
        make_grab_channels(a)
    else:
        build(a)


if __name__ == '__main__':
    sys.exit(main())
