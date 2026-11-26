"""Check every external http(s) link/image in ./site and report the ones that fail."""
import os, re, sys, urllib.request, urllib.error, ssl
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = os.path.join(ROOT, 'site')
refs = defaultdict(set)
for d, _, fs in os.walk(SITE):
    for f in fs:
        if f.endswith('.html'):
            t = open(os.path.join(d, f), encoding='utf-8').read()
            for m in re.finditer(r'(href|src)="(https?://[^"]+)"', t):
                refs[m.group(2).replace('&amp;', '&')].add(os.path.relpath(os.path.join(d, f), SITE))
            for m in re.finditer(r'srcset="([^"]+)"', t):
                for u in re.findall(r'(https?://\S+)', m.group(1)):
                    refs[u].add(os.path.relpath(os.path.join(d, f), SITE) + ' (srcset)')


def probe(u):
    for method in ('HEAD', 'GET'):
        try:
            req = urllib.request.Request(u, method=method, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124 Safari/537.36', 'Accept': '*/*'})
            with urllib.request.urlopen(req, timeout=20) as r:
                return u, r.status, r.geturl()
        except urllib.error.HTTPError as e:
            if method == 'GET':
                return u, e.code, None
        except Exception as e:
            if method == 'GET':
                return u, type(e).__name__ + ': ' + str(e)[:60], None
    return u, '?', None


with ThreadPoolExecutor(16) as ex:
    res = list(ex.map(probe, sorted(refs)))
bad = [(u, s, f) for u, s, f in res if not (isinstance(s, int) and s < 400)]
# 401/403/429/999 often mean "bot blocked", not dead.
print('external refs: %d, failing: %d' % (len(res), len(bad)))
for u, s, f in sorted(bad, key=lambda x: str(x[1])):
    print('  %-8s %-100s  %s' % (s, u[:100], sorted(refs[u])[0]))
moved = [(u, f) for u, s, f in res if f and f.split('#')[0].rstrip('/') != u.split('#')[0].rstrip('/') and isinstance(s, int) and s < 400]
print('redirected (may be stale): %d' % len(moved))
for u, f in moved:
    print('   %s\n      -> %s' % (u[:110], f[:110]))
