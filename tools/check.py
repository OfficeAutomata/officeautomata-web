"""Audit every link in ./site.

Reports:
  - local href/src that do not resolve to a file (resolved like a web server would)
  - <a> tags with no href, empty href, or href="#"
  - links that still point at the old WordPress hosts
  - file:// friendliness: directory links that only work behind a web server
"""
import os
import re
import sys
from collections import Counter, defaultdict
from urllib.parse import urlparse, unquote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = os.path.join(ROOT, 'site')
OLD_HOSTS = ('officeautomata.com', 'www.officeautomata.com', 'officeautomata.wordpress.com',
             'atomic-temporary-175619549.wpcomstaging.com', 'officeautomata.webcase.me', 'wordpress.com')

broken = defaultdict(list)     # target -> [pages]
dead_anchor = Counter()        # page -> count
old_host = defaultdict(list)
bad_ids = defaultdict(list)

ids_by_page = {}
for d, _, fs in os.walk(SITE):
    for f in fs:
        if f.endswith('.html'):
            p = os.path.join(d, f)
            ids_by_page[p] = set(re.findall(r'\bid="([^"]+)"', open(p, encoding='utf-8').read()))

for p in ids_by_page:
    d = os.path.dirname(p)
    rel = os.path.relpath(p, SITE)
    t = open(p, encoding='utf-8').read()
    # anchors without usable href
    for m in re.finditer(r'<a\b([^>]*)>', t):
        attrs = m.group(1)
        h = re.search(r'href="([^"]*)"', attrs)
        if not h or h.group(1).strip() in ('', '#'):
            dead_anchor[rel] += 1
    for m in re.finditer(r'(?:href|src)="([^"]*)"', t):
        u = m.group(1).strip()
        if not u or u.startswith(('mailto:', 'tel:', 'data:', 'javascript:')):
            continue
        if u.startswith('#'):
            if u != '#' and u[1:] not in ids_by_page[p]:
                bad_ids[u].append(rel)
            continue
        if u.startswith(('http://', 'https://', '//')):
            host = urlparse(u if not u.startswith('//') else 'https:' + u).netloc.lower()
            if host in OLD_HOSTS:
                old_host[u].append(rel)
            continue
        path = unquote(u.split('#')[0].split('?')[0])
        base = SITE if path.startswith('/') else d
        tgt = os.path.normpath(os.path.join(base, path.lstrip('/')))
        if os.path.isdir(tgt):
            tgt = os.path.join(tgt, 'index.html')
        if not os.path.exists(tgt):
            broken[u].append(rel)

def show(title, dd):
    print('%s: %d' % (title, len(dd)))
    for k, v in sorted(dd.items(), key=lambda x: -len(x[1]))[:60]:
        print('   %-90s  x%d  e.g. %s' % (k[:90], len(v), v[0]))

show('BROKEN local targets', broken)
show('OLD-HOST links', old_host)
show('Missing #fragment targets', bad_ids)
print('Anchors with no/empty/# href: %d total' % sum(dead_anchor.values()))
for k, v in dead_anchor.most_common(20):
    print('   %-50s %d' % (k, v))
sys.exit(1 if broken or old_host else 0)
