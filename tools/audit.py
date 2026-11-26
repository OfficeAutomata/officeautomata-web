"""Run tools/audit.js on every page of ./site in headless Edge and summarise the findings.

Needs a local server:  python -m http.server 8765 --directory site
Usage: python tools/audit.py [width ...]      (default widths: 1280 1024)
"""
import html, json, os, re, subprocess, sys, tempfile, uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = os.path.join(ROOT, 'site')
EDGE = r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
JS = open(os.path.join(ROOT, 'tools', 'audit.js'), encoding='utf-8').read()
widths = [int(w) for w in sys.argv[1:]] or [1280, 1024]

pages = []
for d, _, fs in os.walk(SITE):
    if 'index.html' in fs and 'assets' not in d:
        pages.append(os.path.relpath(d, SITE).replace('\\', '/').replace('.', '').strip('/'))


def run(args):
    page, width = args
    src = os.path.join(SITE, page, 'index.html')
    tmp = os.path.join(SITE, page, '_audit%d.html' % width)
    t = open(src, encoding='utf-8').read()
    # Record real load failures (error events) as they happen; checking naturalWidth later gives false positives.
    t = t.replace('<head>', '<head><script>window.__imgErrors=[];document.addEventListener("error",function(e){if(e.target.tagName==="IMG")__imgErrors.push(e.target.getAttribute("src"))},true)</script>', 1)
    t = t.replace('loading="lazy"', 'loading="eager"').replace('</body>', '<script>window.addEventListener("load",function(){setTimeout(function(){%s},300)})</script></body>' % JS)
    open(tmp, 'w', encoding='utf-8').write(t)
    url = 'http://localhost:8765/%s_audit%d.html' % (page + '/' if page else '', width)
    prof = os.path.join(tempfile.gettempdir(), 'audit-' + uuid.uuid4().hex)
    try:
        out = subprocess.run([EDGE, '--headless=new', '--disable-gpu', '--user-data-dir=' + prof, '--window-size=%d,1000' % width,
                              '--virtual-time-budget=8000', '--dump-dom', url], capture_output=True, text=True, encoding='utf-8', timeout=90).stdout
    finally:
        os.remove(tmp)
    m = re.search(r'<title>AUDIT(.*?)</title>', out, re.S)
    if not m:
        return page, width, ['AUDIT-FAILED']
    return page, width, json.loads(html.unescape(m.group(1)))['issues']


jobs = [(p, w) for p in sorted(pages) for w in widths]
with ThreadPoolExecutor(2) as ex:  # more parallel browsers overload python's http.server -> false image errors
    results = list(ex.map(run, jobs))
kinds = Counter()
for page, width, issues in results:
    for i in issues:
        kinds[i.split(':')[0]] += 1
print('pages audited: %d x widths %s' % (len(pages), widths))
print('issue totals:', dict(kinds))
for page, width, issues in results:
    if issues:
        print('\n== /%s  @%d' % (page, width))
        for i in issues[:25]:
            print('   ', i)
