#!/usr/bin/env python3
"""Convert a WordPress (Divi) WXR export into a plain static site.

Usage:  python tools/build.py [--no-images]
Output: ./site
"""
import html
import os
import re
import shutil
import sys
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
XML = os.path.join(ROOT, 'sitetitle.WordPress.2026-11-12.xml')
OUT = os.path.join(ROOT, 'site')
SITE_NAME = 'OfficeAutomata'
SITE_HOSTS = ('officeautomata.com', 'www.officeautomata.com', 'officeautomata.wordpress.com',
              'atomic-temporary-175619549.wpcomstaging.com', 'officeautomata.webcase.me')
DOWNLOAD = '--no-images' not in sys.argv
# --file-links: point links at .../index.html so the site also works when opened from disk (file://).
FILE_LINKS = '--file-links' in sys.argv

# Where forms submit. There is no server behind a static site, so the default opens the visitor's
# mail client. Set this to a form service endpoint (Formspree, Netlify Forms, Basin, ...) to get
# real submissions.
FORM_ACTION = 'mailto:info@officeautomata.com'

# Old URLs (from any of the site's previous hosts) that don't match a page slug in the export.
LEGACY_PATHS = {
    '/casestudy': 'case-studies-2/',
    '/genie-core': 'core/',
    '/ai-process-discovery': 'intelligent-process-discovery/',
    '/tracking-management-tools': 'intelligent-activity-tracking/',
    '/contact-us': 'contact-us/',
    '/contactus': 'contact-us/',
    '/blog': 'blog/',
    '/officeautomata-updates': 'get-updates-2/',
    '/enterprise-request': 'try-now/',
    # Post renamed after publishing; WordPress redirected the old slug.
    '/2023/08/22/the-blindspot-hindering-gpt-success': 'blog/insightsgpt/',
}
# The Zendesk help center (officeautomata.zendesk.com) returns 404; send those links to Get Support.
DEAD_HOST_REDIRECTS = {'officeautomata.zendesk.com': 'get-support/'}
# Documents whose original host is gone; bundled from the Wayback Machine copy.
DOC_MIRRORS = {
    'http://officeautomata.blob.core.windows.net/officeautomata-documents/OfficeAutomata%20-%20Are%20your%20Processes%20Ready%20for%20Automation.pdf':
        ('assets/docs/OfficeAutomata-Are-your-Processes-Ready-for-Automation.pdf',
         'https://web.archive.org/web/2024id_/http://officeautomata.blob.core.windows.net/officeautomata-documents/OfficeAutomata%20-%20Are%20your%20Processes%20Ready%20for%20Automation.pdf'),
}
# Copy fixes applied to the exported content: (page slug, original text, replacement).
CONTENT_FIXES = [
    ('home', 'ENABLE SMART DECISION BY MAKING SENSE OF YOUR DATA', 'ENABLE SMART DECISIONS BY MAKING SENSE OF YOUR DATA'),
    ('home', 'Increase organization-wide efficiency Discover Business Process.build detaild process maps.Quantify Your Company Process',
     'Increase organization-wide efficiency. Discover your business processes, build detailed process maps, and quantify how your company works.'),
]
# Pages whose output path differs from their WordPress slug.
PATH_OVERRIDES = {'contact-us-2': 'contact-us/'}

NS = {'wp': 'http://wordpress.org/export/1.2/', 'content': 'http://purl.org/rss/1.0/modules/content/',
      'dc': 'http://purl.org/dc/elements/1.1/'}

# Pages that are empty, tests, duplicates of the blog index, or WordPress boilerplate.
# 'about' and 'contact' are the WordPress.com starter pages (placeholder phone/email); 'contact-us' is the
# retired Contact Form 7 page that 'contact-us-2' replaced.
SKIP_SLUGS = {'blog', 'blog-2', 'blog-3', 'blogs', 'pricing-2', 'glossary', 'glossary-2',
              'sales-company', 'product', 'how-it-works', 'company', 'stripe-checkout-result',
              'hello-world', 'example-post', 'example-post-2', 'example-post-3', 'test5', 'test5-2',
              'ai-download-form', 'about', 'contact', 'contact-us'}
# Short stub posts that have a full-length twin (slug ends in -2 / same title).
SKIP_POST_MIN_LEN = 1000
HOME_SLUG = 'home'
BLOG_PAGE_SLUGS = {'blog', 'blog-2', 'blog-3', 'blogs'}


# --------------------------------------------------------------------------- load
def load():
    root = ET.parse(XML).getroot()
    items = []
    for it in root.iter('item'):
        g = lambda tag: (it.find(tag, NS).text if it.find(tag, NS) is not None else None)
        meta = {m.find('wp:meta_key', NS).text: m.find('wp:meta_value', NS).text for m in it.findall('wp:postmeta', NS)}
        items.append({
            'id': g('wp:post_id'), 'type': g('wp:post_type'), 'status': g('wp:status'),
            'slug': g('wp:post_name') or '', 'title': g('title') or '', 'link': g('link') or '',
            'content': g('content:encoded') or '', 'date': (g('wp:post_date') or '')[:10],
            'parent': g('wp:post_parent'), 'meta': meta,
            'cats': [(c.get('domain'), c.text) for c in it.findall('category')],
            'att_url': g('wp:attachment_url'),
        })
    return items


# --------------------------------------------------------------------------- shortcode parsing
TAG_RE = re.compile(r'\[(/?)(et_pb_[a-z_0-9]+)((?:\s+[^\]]*?)?)\s*(/?)\]', re.S)
ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')


class Node:
    def __init__(self, name, attrs):
        self.name, self.attrs, self.children = name, attrs, []  # children: Node | str


def parse_shortcodes(text):
    # Divi encodes newlines inside code modules as an HTML comment wrapping a pseudo-shortcode.
    # Left in place, the shortcode parser splits the comment and leaves an unclosed "<!--" that
    # hides the rest of the page.
    text = re.sub(r'<!--\s*\[et_pb_line_break_holder\]\s*-->', '\n', text)
    root = Node('root', {})
    stack = [root]
    pos = 0
    for m in TAG_RE.finditer(text):
        if m.start() > pos:
            stack[-1].children.append(text[pos:m.start()])
        pos = m.end()
        closing, name, attr_s, selfclose = m.groups()
        if closing:
            for k in range(len(stack) - 1, 0, -1):
                if stack[k].name == name:
                    del stack[k:]
                    break
        else:
            n = Node(name, {k: html.unescape(v) for k, v in ATTR_RE.findall(attr_s)})
            stack[-1].children.append(n)
            if not selfclose:
                stack.append(n)
    if pos < len(text):
        stack[-1].children.append(text[pos:])
    return root


# --------------------------------------------------------------------------- helpers
def esc(s):
    return html.escape(s or '', quote=True)


def inner_text(node):
    return ''.join(c if isinstance(c, str) else '' for c in node.children)


def autop(s):
    """Minimal wpautop: wrap bare text blocks in <p>."""
    s = (s or '').strip()
    if not s:
        return ''
    if re.search(r'<(p|div|h[1-6]|ul|ol|table|figure|section|blockquote)\b', s, re.I):
        return s
    parts = [p.strip() for p in re.split(r'\n\s*\n', s) if p.strip()]
    return '\n'.join('<p>%s</p>' % p.replace('\n', '<br>\n') for p in parts)


# --------------------------------------------------------------------------- plugin shortcode replacements
# Field spec: (label, type, required). type 'name' expands to First/Last.
GRAVITY_FORMS = {
    '1': ('Get updates', [('Name', 'name', False), ('Email', 'email', True)]),
    '2': ('For Teams sign-up', [('Name', 'name', True), ('Email', 'email', True), ('Company', 'text', True),
                                ('Add me to the OfficeAutomata Newsletter', 'yesno', True),
                                ('Contact me when this is available', 'yesno', True)]),
    '3': ('Demo request', [('Name', 'name', True), ('Email', 'email', True), ('Company', 'text', True),
                           ('Position', 'text', True), ('Phone', 'tel', True)]),
    '4': ('Newsletter', [('Name', 'name', False), ('Email', 'email', True)]),
    '8': ('Contact', [('Name', 'name', False), ('Email', 'email', True), ("What's on your mind?", 'textarea', True)]),
    '9': ('Early access sign-up', [('Name', 'name', True), ('Email', 'email', True), ('Company', 'text', True)]),
}
_form_seq = [0]


def form_html(subject, fields, submit='Submit', title=''):
    _form_seq[0] += 1
    n = _form_seq[0]
    out = []
    for label, typ, req in fields:
        r = ' required' if req else ''
        star = ' <span class="req">*</span>' if req else ''
        if typ == 'name':
            for part in ('First Name', 'Last Name'):
                iid = 'g%d-%s' % (n, part.split()[0].lower())
                out.append('<div class="field half"><label for="%s">%s%s</label><input id="%s" type="text" name="%s" autocomplete="%s"%s></div>'
                           % (iid, part, star, iid, part, 'given-name' if part[0] == 'F' else 'family-name', r))
            continue
        iid = 'g%d-%s' % (n, re.sub(r'\W+', '-', label.lower()).strip('-'))
        if typ == 'textarea':
            ctl = '<textarea id="%s" name="%s" rows="5"%s></textarea>' % (iid, esc(label), r)
        elif typ == 'yesno':
            ctl = ''.join('<label class="opt"><input type="radio" name="%s" value="%s"%s> %s</label>' % (esc(label), v, r, v) for v in ('Yes', 'No'))
            out.append('<fieldset class="field"><legend>%s%s</legend>%s</fieldset>' % (esc(label), star, ctl))
            continue
        else:
            auto = {'email': 'email', 'tel': 'tel'}.get(typ, 'organization' if label == 'Company' else 'off')
            ctl = '<input id="%s" type="%s" name="%s" autocomplete="%s"%s>' % (iid, typ, esc(label), auto, r)
        out.append('<div class="field%s"><label for="%s">%s%s</label>%s</div>' % (' half' if typ in ('email', 'tel', 'text') else '', iid, esc(label), star, ctl))
    return ('<form class="et_pb_contact_form site-form" method="post" action="%s?subject=%s" enctype="text/plain">%s'
            '<div class="fields">%s</div><button class="btn solid-yellow-round-button" type="submit">%s</button></form>') % (
        esc(FORM_ACTION), esc(subject.replace(' ', '%20')), ('<h3>%s</h3>' % esc(title)) if title else '', ''.join(out), esc(submit))


# "Trusted By" logo carousel (GS Logo Slider plugin). Links and order taken from the archived home page.
PARTNER_LOGOS = [
    ('Macami', 'https://macami.ai/', 'https://officeautomata.wordpress.com/wp-content/uploads/2026/05/cdf1e-macami-logo-300x256-1.webp'),
    ('Robocorp', 'https://robocorp.com/', 'https://officeautomata.wordpress.com/wp-content/uploads/2026/05/ac1a1-robocorp.png'),
    ('Invoke', 'https://invokeinc.com/', 'https://officeautomata.wordpress.com/wp-content/uploads/2026/05/8b676-invoke-primary150.png'),
    ('Crayon', 'https://www.crayon.com/', 'https://officeautomata.wordpress.com/wp-content/uploads/2026/05/7c5c1-crayon-logo.png'),
    ('Wonderbotz', 'https://wonderbotz.com/', 'https://officeautomata.wordpress.com/wp-content/uploads/2026/05/6decc-wonderbotz-logo.png'),
    ('GearsCRM', 'https://www.rafter.one/', 'https://officeautomata.wordpress.com/wp-content/uploads/2026/05/cab7f-gearscrm-logo.png'),
    ('Protiviti', 'https://www.protiviti.com/us-en', 'https://officeautomata.wordpress.com/wp-content/uploads/2026/05/84a74-protiviti.png'),
]


def logos_html():
    return '<div class="logo-strip">%s</div>' % ''.join(
        '<a href="%s" target="_blank" rel="noopener"><img src="%s" alt="%s" loading="lazy"></a>' % (u, img, esc(name))
        for name, u, img in PARTNER_LOGOS)


# Responsive Pricing Table plugin, table 5924 (Products page). Text from the archived page. The original
# "Buy Now" buttons went to a Stripe checkout plugin that a static site can't run, so they go to sales.
PRODUCT_TABLE = [
    ('Command Center', '$500', 'Processes analytics and insights to workflow metrics and KPIs'),
    ('CoWorker', '$300', 'Enhancing your workforce performance with secure, on-premise GPT for your enterprise.'),
    ('GPT Apps', '$200', 'Insights into how your organization is using or underutilizing the latest in GPT technology.'),
]


def products_html():
    return '<div class="pricing">%s</div>' % ''.join(
        '<div class="price-card"><h3>%s</h3><p class="sub">Per User. Annual.</p><div class="price">%s</div><p>%s</p>'
        '<a class="btn solid-yellow-round-button" href="#CONTACT#">Contact Sales</a></div>' % (esc(t), p, esc(d))
        for t, p, d in PRODUCT_TABLE)


def expand_plugins(s):
    def gf(m):
        fid = re.search(r'id="?(\d+)', m.group(0))
        spec = GRAVITY_FORMS.get(fid.group(1) if fid else '')
        return form_html(*spec) if spec else ''
    s = re.sub(r'\[gravityform\b[^\]]*\]', gf, s)
    s = re.sub(r'\[contact-form-7\b[^\]]*\]', lambda m: form_html(*GRAVITY_FORMS['8']), s)
    s = re.sub(r'\[(?:gs_logo|gslogo)\b[^\]]*\]', lambda m: logos_html(), s)
    s = re.sub(r'\[rpt\b[^\]]*\]', lambda m: products_html(), s)
    s = re.sub(r'\[wbr-pricing-table\b[^\]]*\]', '', s)
    return s


def clean_wp(s):
    s = re.sub(r'<!--\s*/?wp:.*?-->', '', s, flags=re.S)
    s = expand_plugins(s)
    s = re.sub(r'\[/?(?:caption|gallery|embed|video|audio|wpforms|jetpack[\w-]*)\b[^\]]*\]', '', s)
    # Anchors that never went anywhere in the original: keep their text, drop the dead link.
    s = re.sub(r'<a\b(?![^>]*\bname=)[^>]*href="(?:#|)"[^>]*>([\s\S]*?)</a>', lambda m: m.group(1), s)
    s = re.sub(r'<a\b[^>]*href="//wordpress\.com/[^"]*"[^>]*>([\s\S]*?)</a>', lambda m: m.group(1), s)
    # Buttons hard-coded without any href (dead on the original site as well).
    s = re.sub(r'<a\b(?![^>]*\b(?:href|name|id)=)[^>]*>[\s\S]*?</a>', '', s)
    return s


def css_style(attrs, kind):
    st = []
    bg = attrs.get('background_color')
    if bg and attrs.get('use_background_color_gradient') != 'on':
        st.append('background-color:%s' % bg)
    bi = attrs.get('background_image')
    if bi and attrs.get('background_enable_image', 'on') != 'off':
        st.append("background-image:url('%s');background-size:%s;background-position:center;background-repeat:no-repeat" %
                  (bi, 'cover' if attrs.get('background_size', 'cover') == 'cover' else attrs.get('background_size')))
    mh = attrs.get('min_height')
    if mh and kind in ('section', 'row') and mh.endswith('px'):
        st.append('min-height:%s' % mh)
    return ';'.join(st)


class Ctx:
    def __init__(self, prefix, posts):
        self.prefix = prefix  # relative prefix to site root, e.g. '../'
        self.posts = posts
        self.form_n = 0


# --------------------------------------------------------------------------- Divi rendering
def render_children(node, ctx):
    return ''.join(render(c, ctx) for c in node.children if not isinstance(c, str) or c.strip())


def visibility_classes(attrs):
    """Divi's disabled_on="phone|tablet|desktop" hides a block per device. Returns None when the block
    is hidden everywhere (it never showed on the original site), else CSS classes for the rest."""
    flags = (attrs.get('disabled_on') or 'off|off|off').split('|') + ['off'] * 3
    hide = [f == 'on' for f in flags[:3]]
    if all(hide) or (attrs.get('disabled') == 'on' and not attrs.get('disabled_on')):
        return None
    return ' '.join(c for c, h in zip(('hide-phone', 'hide-tablet', 'hide-desktop'), hide) if h)


def render(n, ctx):
    if isinstance(n, str):
        return clean_wp(n)
    vis = visibility_classes(n.attrs)
    if vis is None:
        return ''
    f = RENDERERS.get(n.name)
    out = f(n, ctx) if f else render_children(n, ctx)
    if vis and out:
        out = re.sub(r'class="', 'class="%s ' % vis, out, count=1) if re.match(r'\s*<[a-z]+\b[^>]*class="', out) \
            else '<div class="%s">%s</div>' % (vis, out)
    return out


def is_dark(color):
    """True for opaque colours dark enough to need light text."""
    m = re.fullmatch(r'#([0-9a-fA-F]{6})', color or '')
    if m:
        rgb, alpha = [int(m.group(1)[i:i + 2], 16) for i in (0, 2, 4)], 1.0
    else:
        m = re.fullmatch(r'rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)', (color or '').replace(' ', ''))
        if not m:
            return False
        rgb, alpha = [int(x) for x in m.groups()[:3]], float(m.group(4) or 1)
    if alpha < 0.6:
        return False
    lum = (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255
    return lum < 0.45


def cls(n, base):
    extra = ''
    if is_dark(n.attrs.get('background_color')) or n.attrs.get('background_layout') == 'dark' and n.name == 'et_pb_text':
        extra = 'on-dark'
    return ' '.join(x for x in [base, n.attrs.get('module_class', ''), extra] if x).strip()


LONG_P = 220  # characters; longer centred paragraphs are switched to left-aligned body text


def tidy_text(h):
    """Typographic clean-up for rich-text content:
    - long centred paragraphs become left-aligned (centred blocks of body copy are hard to read)
    - empty spacer paragraphs (&nbsp;) are removed; spacing comes from CSS instead."""
    def para(m):
        attrs, inner = m.group(1), m.group(2)
        plain = re.sub(r'<[^>]+>|&\w+;', ' ', inner)
        if len(plain.strip()) > LONG_P:
            attrs = re.sub(r'\s*text-align:\s*center;?', '', attrs)
            attrs = re.sub(r'\sstyle="\s*"', '', attrs)
            if re.search(r'\bclass="', attrs):
                attrs = re.sub(r'\bclass="', 'class="long ', attrs, count=1)
            else:
                attrs += ' class="long"'
        return '<p%s>%s</p>' % (attrs, inner)
    h = re.sub(r'<p((?:\s[^>]*)?)>([\s\S]*?)</p>', para, h)
    h = re.sub(r'<p[^>]*>(?:\s|&nbsp;|<br\s*/?>)*</p>', '', h)
    h = re.sub(r'<(h[1-6])[^>]*>(?:\s|&nbsp;)*</\1>', '', h)
    return h


def idattr(n):
    return ' id="%s"' % esc(n.attrs['module_id']) if n.attrs.get('module_id') else ''


def r_section(n, ctx):
    st = css_style(n.attrs, 'section')
    inner = render_children(n, ctx)
    if not has_content(inner) and 'background-image' not in st:
        return ''
    # Animated "effect" header (canvas script stripped by the export): render as a standard page hero.
    if "class='effect'" in inner or 'class="effect"' in inner:
        inner = re.sub(r"<span class=['\"]big['\"]>([\s\S]*?)(?:<br\s*/?>|</span>)", r'<h1>\1</h1>', inner, count=1)
        inner = re.sub(r'<p>\s*<br\s*/?>', '<p>', inner)
        n = Node(n.name, dict(n.attrs, module_class=(n.attrs.get('module_class', '') + ' inner-banner').strip()))
    return '<section class="%s"%s%s><div class="wrap">%s</div></section>\n' % (
        cls(n, 'et_pb_section'), idattr(n), ' style="%s"' % esc(st) if st else '', inner)


def row_kind(n):
    """Classify a row by its content so CSS can lay it out consistently:
    'callouts' - 2-4 columns that each hold one short plain sentence (rendered as cards)
    'cards'    - 2+ columns holding blurbs or CTAs (equal-height card grid)
    'media'    - an image column next to a text column."""
    cols = [c for c in n.children if isinstance(c, Node) and c.name.startswith('et_pb_column')]
    mods = [[m for m in c.children if isinstance(m, Node) and visibility_classes(m.attrs) is not None] for c in cols]
    if 2 <= len(cols) <= 4 and all(len(m) == 1 and m[0].name == 'et_pb_text' for m in mods):
        texts = [re.sub(r'<[^>]+>|&nbsp;|\s+', ' ', inner_text(m[0])).strip() for m in mods]
        if all(0 < len(t) <= 140 for t in texts) and not any(re.search(r'<h[1-6]|<img|<ul|<ol', inner_text(m[0])) for m in mods):
            return 'callouts'
    if len(cols) >= 2 and sum(any(x.name in ('et_pb_blurb', 'et_pb_cta', 'et_pb_pricing_tables') for x in m) for m in mods) >= 2:
        return 'cards'
    if len(cols) == 2 and any(any(x.name in ('et_pb_image', 'et_pb_video') for x in m) for m in mods):
        return 'media'
    return ''


def has_content(h):
    """True if rendered HTML contains anything a visitor would see."""
    if re.search(r'<(img|iframe|video|form|input|hr|svg)\b', h):
        return True
    return bool(re.sub(r'<[^>]+>|&nbsp;|\s', '', h))


def r_row(n, ctx):
    st = css_style(n.attrs, 'row')
    kind = row_kind(n)
    cols_html = []
    for c in n.children:
        if isinstance(c, Node):
            h = render(c, ctx)
            if c.name.startswith('et_pb_column') and not has_content(h) and 'background-image' not in h:
                continue  # empty columns just leave a hole beside the content
            cols_html.append(h)
    inner = ''.join(cols_html)
    if not has_content(inner) and 'background-image' not in st:
        return ''  # empty rows only add a blank gap
    inner = re.sub(r'(?:<div class="spacer"></div>\s*){2,}', '<div class="spacer"></div>\n', inner)
    inner = re.sub(r'(?:<div class="spacer"></div>\s*)+(?=</div>\s*$)', '', inner)
    ncols = inner.count('class="et_pb_column') - inner.count('class="et_pb_column_inner') if False else len(re.findall(r'<div class="(?:[\w-]+ )*et_pb_column["\s]', inner))
    if ncols == 1:
        inner = re.sub(r'style="--w:[\d.]+;', 'style="--w:1.0000;', inner, count=1)
        kind = '' if kind == 'media' else kind
    return '<div class="%s%s cols-%d"%s%s>%s</div>\n' % (cls(n, 'et_pb_row'), (' row-' + kind) if kind else '', ncols, idattr(n),
                                                       ' style="%s"' % esc(st) if st else '', inner)


def r_column(n, ctx):
    t = n.attrs.get('type', '4_4')
    try:
        a, b = t.split('_')
        w = float(a) / float(b)
    except Exception:
        w = 1.0
    st = css_style(n.attrs, 'column')
    return '<div class="%s" style="--w:%.4f;%s">%s</div>\n' % (cls(n, 'et_pb_column'), w, esc(st), render_children(n, ctx))


def r_text(n, ctx):
    a = n.attrs
    st = []
    if a.get('text_text_color'):
        st.append('color:%s' % a['text_text_color'])
    extra_cls = ''
    if a.get('text_orientation'):
        st.append('text-align:%s' % a['text_orientation'])
        extra_cls = ' ta-%s' % a['text_orientation']
    if a.get('text_font_size', '').endswith('px') and float(a['text_font_size'][:-2] or 0) < 13:
        a = dict(a); a.pop('text_font_size')  # sub-13px body text is unreadable; Divi leftovers
    if a.get('text_line_height', '').endswith('px') and float(a['text_line_height'][:-2] or 0) < 16:
        a = dict(a); a.pop('text_line_height')
    if a.get('text_font_size') and a['text_font_size'].endswith('px'):
        st.append('font-size:min(%s,5vw)' % a['text_font_size'] if int(float(a['text_font_size'][:-2])) > 28 else 'font-size:%s' % a['text_font_size'])
    if a.get('text_line_height'):
        st.append('line-height:%s' % a['text_line_height'])
    if a.get('header_line_height'):
        st.append('--hlh:%s' % a['header_line_height'])
    if re.fullmatch(r'\d+(\.\d+)?%', a.get('width', '')):
        st.append('max-width:%s' % a['width'])
    if a.get('header_text_color'):
        st.append('--h:%s' % a['header_text_color'])
    for i, k in ((1, 'header_font_size'), (2, 'header_2_font_size'), (3, 'header_3_font_size'), (4, 'header_4_font_size')):
        if a.get(k, '').endswith('px'):
            st.append('--h%ds:%s' % (i, a[k]))
    if a.get('disabled') == 'on':
        return ''
    if 'zsWebFormMandatoryFields' in inner_text(n):
        return '<div class="et_pb_text">%s</div>\n' % ZOHO_SUPPORT_FORM
    if looks_like_stripped_code(inner_text(n)):
        return ''
    body = tidy_text(autop(clean_wp(inner_text(n))))
    if not re.sub(r'<[^>]+>|\s|&nbsp;', '', body) and '<img' not in body and '<form' not in body and '<iframe' not in body:
        return ''
    if extra_cls == ' ta-center' and re.search(r'class="long"', body):
        extra_cls = ' ta-center has-long'
    return '<div class="%s%s"%s%s>%s</div>\n' % (cls(n, 'et_pb_text'), extra_cls, idattr(n),
                                                ' style="%s"' % esc(';'.join(st)) if st else '', body)


def link_attrs(url, new_tab):
    if not url:
        return ''
    return ' href="%s"%s' % (esc(url), ' target="_blank" rel="noopener"' if new_tab == 'on' else '')


def fallback_url(text):
    """Divi left many buttons without a URL (they rendered as dead links). Send the ones whose label
    names a destination to that destination; return None for the rest so they are dropped."""
    t = (text or '').lower()
    if re.search(r'demo|try|trial|start tracking|see how it works|schedule|book', t):
        return '#DEMO#'
    if re.search(r'contact|join', t):
        return '#CONTACT#'
    return None


def r_button(n, ctx):
    a = n.attrs
    if a.get('disabled') == 'on':
        return ''
    url = a.get('button_url', '').strip()
    if url in ('', '#'):
        url = fallback_url(a.get('button_text'))
        if not url:
            return ''
    align = a.get('button_alignment', 'left')
    return '<div class="et_pb_button_wrap" style="text-align:%s"><a class="btn %s"%s>%s</a></div>\n' % (
        align, esc(a.get('module_class', '')), link_attrs(url, a.get('url_new_window')), esc(a.get('button_text', 'Learn more')))


def r_image(n, ctx):
    a = n.attrs
    if a.get('disabled') == 'on' or not a.get('src', '').strip():
        return ''
    img = '<img src="%s" alt="%s" loading="lazy">' % (esc(a.get('src', '')), esc(a.get('alt') or a.get('title_text') or ''))
    if a.get('url'):
        img = '<a%s>%s</a>' % (link_attrs(a['url'], a.get('url_new_window')), img)
    al = a.get('align') or a.get('module_alignment') or ''
    return '<div class="%s"%s>%s</div>\n' % (cls(n, 'et_pb_image'), ' style="text-align:%s"' % al if al else '', img)


def r_blurb(n, ctx):
    a = n.attrs
    pic = ''
    if a.get('image'):
        pic = '<div class="blurb-img"><img src="%s" alt="%s" loading="lazy"></div>' % (esc(a['image']), esc(a.get('alt') or a.get('title', '')))
    lvl = a.get('header_level', 'h4')
    title = '<%s>%s</%s>' % (lvl, esc(a['title']), lvl) if a.get('title') else ''
    if a.get('url') and title:
        title = '<%s><a%s>%s</a></%s>' % (lvl, link_attrs(a['url'], a.get('url_new_window')), esc(a['title']), lvl)
    ta = a.get('text_orientation') or a.get('header_text_align') or ''
    return '<div class="%s"%s>%s%s<div class="blurb-body">%s</div></div>\n' % (
        cls(n, 'et_pb_blurb'), ' style="text-align:%s"' % ta if ta else '', pic, title, tidy_text(autop(clean_wp(inner_text(n)))))


def r_cta(n, ctx):
    a = n.attrs
    lvl = a.get('header_level', 'h2')
    btn = ''
    url = a.get('button_url', '').strip()
    # Divi only renders a CTA button when it has a URL; the "Click Here" labels without one never showed.
    if a.get('button_text') and url not in ('', '#'):
        btn = '<a class="btn solid-yellow-round-button"%s>%s</a>' % (link_attrs(url, a.get('url_new_window')), esc(a['button_text']))
    st = css_style(a, 'cta')
    return '<div class="%s"%s><%s>%s</%s>%s%s</div>\n' % (
        cls(n, 'et_pb_cta'), ' style="%s"' % esc(st) if st else '', lvl, esc(a.get('title', '')), lvl,
        tidy_text(autop(clean_wp(inner_text(n)))), btn)


def r_divider(n, ctx):
    return '<hr>\n' if n.attrs.get('show_divider', 'on') != 'off' else '<div class="spacer"></div>\n'


def r_accordion(n, ctx):
    return '<div class="%s">%s</div>\n' % (cls(n, 'et_pb_accordion'), render_children(n, ctx))


def r_accordion_item(n, ctx):
    body = tidy_text(autop(clean_wp(inner_text(n))))
    title = n.attrs.get('title', '').strip()
    if not title:  # an untitled toggle is just a content block
        return '<div class="accordion-plain">%s</div>\n' % body
    return '<details%s><summary>%s</summary><div>%s</div></details>\n' % (
        ' open' if n.attrs.get('open') == 'on' else '', esc(title), body)


def r_tabs(n, ctx):
    tabs = [c for c in n.children if isinstance(c, Node) and c.name == 'et_pb_tab']
    nav = ''.join('<button type="button" role="tab" aria-selected="%s" data-tab="%d">%s</button>' %
                  ('true' if i == 0 else 'false', i, esc(t.attrs.get('title', ''))) for i, t in enumerate(tabs))
    panes = ''.join('<div class="tab-pane" role="tabpanel"%s>%s</div>' % ('' if i == 0 else ' hidden', autop(clean_wp(inner_text(t))))
                    for i, t in enumerate(tabs))
    return '<div class="%s"><div class="tab-nav" role="tablist">%s</div>%s</div>\n' % (cls(n, 'et_pb_tabs'), nav, panes)


def r_video(n, ctx):
    src = n.attrs.get('src', '')
    m = re.search(r'(?:youtube\.com/watch\?v=|youtu\.be/)([\w-]+)', src)
    if m:
        return '<div class="video"><iframe src="https://www.youtube.com/embed/%s" title="Video" allowfullscreen loading="lazy"></iframe></div>\n' % m.group(1)
    return '<div class="video"><video controls preload="metadata" src="%s"></video></div>\n' % esc(src)


# Zoho Desk "web to case" form for the Get Support page. WordPress.com stripped the <form>/<input>/<script>
# tags from the export, leaving only the form's JavaScript as text. The field names and the public form
# tokens below come from the archived page (web.archive.org, officeautomata.com/get-support/).
ZOHO_SUPPORT_FORM = '''<form class="et_pb_contact_form site-form" action="https://desk.zoho.com/support/WebToCase" method="POST" enctype="multipart/form-data">
<input type="hidden" name="xnQsjsdp" value="edbsnc88f8824dbb2f33a60f3aa0ced6ec2bb">
<input type="hidden" name="xmIwtLD" value="edbsn6d9d9c2b01fce8aec0327ffd6c6fab3e1721b07d0675257dc0e217ea270b545f">
<input type="hidden" name="xJdfEaS" value="">
<input type="hidden" name="actionType" value="Q2FzZXM=">
<input type="hidden" name="returnURL" value="https://officeautomata.com/">
<h3>Submit a support request</h3>
<div class="fields">
<div class="field half"><label for="zs-first">First Name</label><input id="zs-first" type="text" name="First Name" maxlength="120" autocomplete="given-name"></div>
<div class="field half"><label for="zs-last">Last Name <span class="req">*</span></label><input id="zs-last" type="text" name="Contact Name" maxlength="120" autocomplete="family-name" required></div>
<div class="field"><label for="zs-email">Email <span class="req">*</span></label><input id="zs-email" type="email" name="Email" maxlength="120" autocomplete="email" required></div>
<div class="field"><label for="zs-subject">Subject <span class="req">*</span></label><input id="zs-subject" type="text" name="Subject" maxlength="255" required></div>
<div class="field"><label for="zs-desc">Description <span class="req">*</span></label><textarea id="zs-desc" name="Description" maxlength="3000" rows="6" required></textarea></div>
<div class="field"><label for="zs-file">Attachment</label><input id="zs-file" type="file" name="attachment_1"></div>
</div>
<button class="btn solid-yellow-round-button" type="submit">Submit</button>
</form>'''


def looks_like_stripped_code(s):
    """WordPress.com's export strips <script>/<style>/<canvas> tags but keeps their contents, so code
    modules turn into visible JavaScript/CSS. Detect that leftover text."""
    plain = re.sub(r'<[^>]+>', ' ', html.unescape(s))
    if len(plain.strip()) < 40:
        return False
    syms = len(re.findall(r'[{};=]', plain))
    kw = re.search(r'\bfunction\s*\(|\bvar\s+\w+\s*=|document\.|window\.|jQuery|=>|[#.][\w-]+\s*\{[^}]*:[^}]*;', plain)
    return bool(kw) and syms / max(len(plain), 1) > 0.02


def r_code(n, ctx):
    code = html.unescape(inner_text(n)).replace('<!-- [et_pb_line_break_holder] -->', '\n')
    if 'zsWebToCase' in code or 'zsWebFormMandatoryFields' in code:
        return '<div class="et_pb_code">%s</div>\n' % ZOHO_SUPPORT_FORM
    if looks_like_stripped_code(code):
        return ''
    code = clean_wp(code)
    return '<div class="et_pb_code">%s</div>\n' % code if code.strip() else ''


def r_counter(n, ctx):
    return '<div class="%s"><div class="num">%s%%</div><div class="lbl">%s</div></div>\n' % (
        cls(n, 'et_pb_circle_counter'), esc(n.attrs.get('number', '')), esc(n.attrs.get('title', '')))


def r_pricing_tables(n, ctx):
    return '<div class="pricing">%s</div>\n' % render_children(n, ctx)


def r_pricing_table(n, ctx):
    a = n.attrs
    price = ''
    if a.get('sum'):
        price = '<div class="price">%s%s%s</div>' % (esc(a.get('currency', '')), esc(a['sum']), ' / ' + esc(a['per']) if a.get('per') else '')
    url = a.get('button_url') or fallback_url(a.get('button_text')) or '#CONTACT#'
    btn = '<a class="btn solid-yellow-round-button"%s>%s</a>' % (link_attrs(url, None), esc(a['button_text'])) if a.get('button_text') else ''
    return '<div class="price-card"><h3>%s</h3><p class="sub">%s</p>%s<div class="feat">%s</div>%s</div>\n' % (
        esc(a.get('title', '')), esc(a.get('subtitle', '')), price, autop(clean_wp(inner_text(n))), btn)


def r_social(n, ctx):
    links = ''.join('<a href="%s" target="_blank" rel="noopener">%s</a>' % (esc(c.attrs.get('url', '#')), esc(c.attrs.get('social_network', 'link')).title())
                    for c in n.children if isinstance(c, Node))
    return '<div class="social">%s</div>\n' % links


def r_blog(n, ctx):
    return blog_list_html(ctx)


def r_contact_form(n, ctx):
    ctx.form_n += 1
    a = n.attrs
    fields = [c for c in n.children if isinstance(c, Node) and c.name == 'et_pb_contact_field']
    out = []
    for f in fields:
        fa = f.attrs
        fid = fa.get('field_id', 'f')
        ft = fa.get('field_type', 'input')
        title = fa.get('field_title', fid)
        req = ' required' if fa.get('required_mark', 'on') == 'on' and ft != 'checkbox' else ''
        half = ' half' if fa.get('fullwidth_field') != 'on' else ''
        iid = 'f%d-%s' % (ctx.form_n, fid)
        if ft == 'text':
            ctl = '<textarea id="%s" name="%s" rows="5" placeholder="%s"%s></textarea>' % (iid, esc(title), esc(title), req)
        elif ft == 'email':
            ctl = '<input id="%s" type="email" name="%s" placeholder="%s"%s>' % (iid, esc(title), esc(title), req)
        elif ft in ('checkbox', 'radio', 'select'):
            opts = re.findall(r'"value":"([^"]*)"', html.unescape(fa.get('checkbox_options') or fa.get('radio_options') or fa.get('select_options') or '')) or []
            if ft == 'select':
                ctl = '<select id="%s" name="%s"%s>%s</select>' % (iid, esc(title), req, ''.join('<option>%s</option>' % esc(o) for o in opts))
            else:
                ctl = ''.join('<label class="opt"><input type="%s" name="%s" value="%s"> %s</label>' % (ft, esc(title), esc(o), esc(o)) for o in opts)
        else:
            ctl = '<input id="%s" type="text" name="%s" placeholder="%s"%s>' % (iid, esc(title), esc(title), req)
        out.append('<div class="field%s"><label for="%s">%s</label>%s</div>' % (half, iid, esc(title), ctl))
    email = a.get('email', 'info@officeautomata.com')
    title = ('<%s>%s</%s>' % (a.get('title_level', 'h3'), esc(a['title']), a.get('title_level', 'h3'))) if a.get('title') else ''
    st = css_style(a, 'form')
    return ('<form class="%s"%s method="post" action="mailto:%s" enctype="text/plain"%s>%s<div class="fields">%s</div>'
            '<button class="btn solid-yellow-round-button" type="submit">%s</button></form>\n') % (
        cls(n, 'et_pb_contact_form'), idattr(n), esc(email), ' style="%s"' % esc(st) if st else '', title, ''.join(out),
        esc(a.get('submit_button_text', 'Submit')))


RENDERERS = {
    'et_pb_section': r_section, 'et_pb_row': r_row, 'et_pb_row_inner': r_row, 'et_pb_column': r_column,
    'et_pb_column_inner': r_column, 'et_pb_text': r_text, 'et_pb_button': r_button, 'et_pb_image': r_image,
    'et_pb_blurb': r_blurb, 'et_pb_cta': r_cta, 'et_pb_divider': r_divider, 'et_pb_accordion': r_accordion,
    'et_pb_accordion_item': r_accordion_item, 'et_pb_tabs': r_tabs, 'et_pb_video': r_video, 'et_pb_code': r_code,
    'et_pb_circle_counter': r_counter, 'et_pb_pricing_tables': r_pricing_tables, 'et_pb_pricing_table': r_pricing_table,
    'et_pb_social_media_follow': r_social, 'et_pb_blog': r_blog, 'et_pb_contact_form': r_contact_form,
    'et_pb_line_break_holder': lambda n, c: '\n',
}


# --------------------------------------------------------------------------- site assembly
def blog_list_html(ctx):
    rows = []
    for p in ctx.posts:
        excerpt = re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', clean_wp(p['content'])))).strip()[:200]
        rows.append('<article class="post-card"><h3><a href="%sblog/%s/">%s</a></h3><time>%s</time><p>%s…</p></article>' %
                    (ctx.prefix, p['slug'], esc(html.unescape(p['title'])), p['date'], esc(excerpt)))
    return '<div class="post-list">%s</div>\n' % ''.join(rows)


def main():
    items = load()
    byid = {i['id']: i for i in items}
    published = [i for i in items if i['status'] == 'publish']

    pages = [p for p in published if p['type'] == 'page' and p['slug'] not in SKIP_SLUGS and p['content'].strip()]
    # Keep only the most complete post per title.
    posts_all = [p for p in published if p['type'] == 'post' and p['slug'] not in SKIP_SLUGS]
    best = {}
    for p in posts_all:
        k = p['title'].strip().lower()
        if k not in best or len(p['content']) > len(best[k]['content']):
            best[k] = p
    posts = sorted([p for p in best.values() if len(p['content']) >= SKIP_POST_MIN_LEN], key=lambda p: p['date'], reverse=True)

    # url map: any old permalink / id -> new site path ('' = root)
    def new_path(p):
        if p['type'] == 'post':
            return 'blog/%s/' % p['slug']
        if p['slug'] in PATH_OVERRIDES:
            return PATH_OVERRIDES[p['slug']]
        return '' if p['slug'] == HOME_SLUG else '%s/' % p['slug']

    built = {p['id']: new_path(p) for p in pages + posts}
    by_old = {}
    for p in pages + posts:
        by_old[urlparse(p['link']).path.rstrip('/')] = new_path(p)
    for s in BLOG_PAGE_SLUGS:
        by_old['/' + s] = 'blog/'
    by_old.update(LEGACY_PATHS)

    # navigation (primary_menu)
    # Items with ids < 7000 belong to the older menu layout that the site replaced in 2026.
    menu = [i for i in items if i['type'] == 'nav_menu_item' and ('primary_menu' in [c[1] for c in i['cats']]) and int(i['id']) >= 7000]
    children = {}
    for m in menu:
        children.setdefault(m['meta'].get('_menu_item_menu_item_parent', '0'), []).append(m)

    def nav_target(m):
        if m['meta'].get('_menu_item_type') == 'post_type':
            oid = m['meta'].get('_menu_item_object_id')
            tgt = byid.get(oid)
            if not tgt:
                return None, None
            if tgt['slug'] in BLOG_PAGE_SLUGS:
                return 'Blog', 'blog/'
            if oid in built:
                return html.unescape(tgt['title']), built[oid]
            return None, None
        url = m['meta'].get('_menu_item_url') or '#'
        label = html.unescape(m['title'])
        if url == '#':
            return label, '#'
        u = urlparse(url)
        if u.netloc in SITE_HOSTS:
            return label, by_old.get(u.path.rstrip('/'), None)
        if u.netloc in DEAD_HOST_REDIRECTS:
            return None, None
        return label, url

    def nav_items(parent='0'):
        out = []
        for m in sorted(children.get(parent, []), key=lambda x: int(x['id'])):
            label, tgt = nav_target(m)
            kids = nav_items(m['id'])
            if label is None or (tgt is None):
                continue
            if tgt == '#' and not kids:
                continue
            out.append({'label': 'Request Demo' if m['id'] == '7164' else label, 'target': tgt, 'kids': kids, 'demo': m['id'] == '7164'})
        return out

    nav = nav_items('0')
    nav = [n for n in nav if n['target'] != '#' or n['kids']]
    # Rebuild the 'Company' children without a duplicate 'Blog'; ensure Blog exists in Resources.
    demo_target = built.get('50', 'try-now/')

    # ---- prepare output dir
    if os.path.exists(OUT):
        shutil.rmtree(OUT)
    os.makedirs(os.path.join(OUT, 'assets'))

    # ---- image collection / download
    all_urls = set()
    URL_RE = re.compile(r'https?://(?:officeautomata\.wordpress\.com|officeautomata\.com|[\w.-]*wpcomstaging\.com|[\w.-]*\.files\.wordpress\.com)/(?:wp-content/uploads|[^"\s\'\]<>]*?)([^"\s\'\]<>]*\.(?:png|jpe?g|gif|svg|webp|mp4|ico))', re.I)
    # Only the site's own uploads (any of its hosts); images hot-linked from other sites stay remote.
    UP_RE = re.compile(r'https?://(?:officeautomata\.wordpress\.com|(?:www\.)?officeautomata\.com|atomic-temporary-175619549\.wpcomstaging\.com|officeautomata\.webcase\.me)'
                       r'/wp-content/uploads/([^"\s\'\]<>?)]+\.(?:png|jpe?g|gif|svg|webp|mp4|ico))(?:\?[^"\s\'\]<>)]*)?', re.I)
    for p in pages + posts:
        all_urls.update(m.group(0) for m in UP_RE.finditer(p['content']))
    all_urls.add('https://officeautomata.wordpress.com/wp-content/uploads/2020/05/d172c-office-logo.png')
    all_urls.update(img for _, _, img in PARTNER_LOGOS)
    url_to_local = {}
    for u in all_urls:
        m = UP_RE.match(u)
        url_to_local[u] = 'assets/uploads/' + m.group(1)

    # Same file re-uploaded to WordPress.com gets a random 5-hex prefix ("2026/05/ab12c-name.png").
    att_by_name = {}
    for it in items:
        if it['type'] == 'attachment' and it['att_url']:
            name = os.path.basename(it['att_url'])
            att_by_name.setdefault(re.sub(r'^[0-9a-f]{5}-', '', name).lower(), it['att_url'])

    def looks_like_media(data, path):
        if path.lower().endswith('.svg'):
            return b'<svg' in data[:2000]
        sigs = (b'\x89PNG', b'\xff\xd8\xff', b'GIF8', b'RIFF', b'\x00\x00\x00')  # png, jpg, gif, webp, mp4/ico
        return data[:4].startswith(sigs) or data[:3] == b'\xff\xd8\xff' or data[:4] == b'\x00\x00\x01\x00'

    def candidates(u):
        base = re.sub(r'\?.*$', '', u)
        rel = UP_RE.match(base).group(1)
        name = os.path.basename(rel)
        out = [base]
        for host in ('https://officeautomata.wordpress.com', 'https://officeautomata.com'):
            out.append('%s/wp-content/uploads/%s' % (host, rel))
        # Full-size original of a WordPress thumbnail (name-300x158.png -> name.png).
        full = re.sub(r'-\d+x\d+(\.\w+)$', r'\1', name)
        for n in {name.lower(), full.lower()}:
            if n in att_by_name:
                out.append(att_by_name[n])
        out.append('https://web.archive.org/web/2024id_/https://officeautomata.com/wp-content/uploads/%s' % rel)
        seen = set()
        return [c for c in out if not (c in seen or seen.add(c))]

    def fetch(u):
        dest = os.path.join(OUT, url_to_local[u])
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        cache = os.path.join(ROOT, 'tools', 'img_cache', url_to_local[u].split('assets/uploads/')[1])
        if os.path.exists(cache):
            shutil.copy(cache, dest)
            return u, True
        for c in candidates(u):
            try:
                req = urllib.request.Request(c, headers={'User-Agent': 'Mozilla/5.0'})
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = r.read()
            except Exception:
                continue
            if looks_like_media(data, dest):
                with open(dest, 'wb') as f:
                    f.write(data)
                os.makedirs(os.path.dirname(cache), exist_ok=True)
                with open(cache, 'wb') as f:
                    f.write(data)
                return u, True
        return u, False

    failed = set()
    if DOWNLOAD:
        with ThreadPoolExecutor(12) as ex:
            for u, ok in ex.map(fetch, sorted(all_urls)):
                if not ok:
                    failed.add(u)
        print('images: %d downloaded, %d failed' % (len(all_urls) - len(failed), len(failed)))
    else:
        failed = set(all_urls)
    # Don't keep empty dirs/files for failures.
    for u in failed:
        fp = os.path.join(OUT, url_to_local[u])
        if os.path.exists(fp):
            os.remove(fp)

    good_local = {v for k, v in url_to_local.items() if k not in failed}

    doc_ok = {}
    cache_dir = os.path.join(ROOT, 'tools', 'doc_cache')
    for orig, (local, src) in DOC_MIRRORS.items():
        cached = os.path.join(cache_dir, os.path.basename(local))
        if not os.path.exists(cached) and DOWNLOAD:
            os.makedirs(cache_dir, exist_ok=True)
            try:
                req = urllib.request.Request(src, headers={'User-Agent': 'Mozilla/5.0'})
                with urllib.request.urlopen(req, timeout=60) as r, open(cached, 'wb') as f:
                    shutil.copyfileobj(r, f)
            except Exception as e:
                print('document download failed:', src, e)
        if os.path.exists(cached):
            dest = os.path.join(OUT, local)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy(cached, dest)
            doc_ok[orig] = local
    kept = {p['title'].strip().lower(): p['slug'] for p in posts}
    slug_map = {p['slug']: kept[p['title'].strip().lower()] for p in posts_all if p['title'].strip().lower() in kept}

    # ---- remote (hot-linked) images: keep only the ones that still return an image
    import json
    remote_cache_fn = os.path.join(ROOT, 'tools', 'remote_images.json')
    remote_ok = json.load(open(remote_cache_fn)) if os.path.exists(remote_cache_fn) else {}
    remote_urls = set()
    for p in pages + posts:
        for m in re.finditer(r'<img\b[^>]*\bsrc="(https?://[^"]+)"', p['content']):
            if not UP_RE.match(m.group(1)):
                remote_urls.add(html.unescape(m.group(1)))

    def probe_remote(u):
        try:
            req = urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=20) as r:
                return u, r.headers.get('content-type', '').startswith('image/')
        except Exception:
            return u, False
    todo = [u for u in remote_urls if u not in remote_ok]
    if todo and DOWNLOAD:
        with ThreadPoolExecutor(8) as ex:
            remote_ok.update(dict(ex.map(probe_remote, todo)))
        json.dump(remote_ok, open(remote_cache_fn, 'w'), indent=1, sort_keys=True)
    dead_remote = {u for u in remote_urls if remote_ok.get(u) is False}
    if dead_remote:
        print('dead remote images removed:', len(dead_remote))

    # ---- link / url rewriting
    def rewrite(body, prefix):
        def drop_dead(m):
            return 'MISSING-IMAGE' if html.unescape(m.group(1)) in dead_remote else m.group(1)
        body = re.sub(r'(?<=src=")(https?://[^"]+)(?=")', drop_dead, body)
        body = re.sub(r'(?<=href=")(https?://[^"]+\.(?:png|jpe?g|gif|webp))(?=")', drop_dead, body)
        def img(m):
            local = 'assets/uploads/' + m.group(1)
            return prefix + local if local in good_local else 'MISSING-IMAGE'
        body = UP_RE.sub(img, body)
        body = re.sub(r'<a\b[^>]*>\s*</a>', '', body)
        body = re.sub(r'<img\b[^>]*\bsrc=""[^>]*>', '', body)
        # Images that no longer exist anywhere: drop them rather than show a broken-image icon.
        body = re.sub(r'<a\b[^>]*>\s*<img\b[^>]*src="MISSING-IMAGE"[^>]*>\s*</a>', '', body)
        body = re.sub(r'<img\b[^>]*src="MISSING-IMAGE"[^>]*>', '', body)
        body = re.sub(r'<div class="(?:[\w-]+ )*et_pb_image[^"]*"[^>]*>\s*</div>', '', body)
        body = re.sub(r'url\(\'MISSING-IMAGE\'\)', 'none', body)
        body = re.sub(r'<a\b[^>]*href="MISSING-IMAGE"[^>]*>([\s\S]*?)</a>', r'\1', body)

        def link(m):
            q, url = m.group(1), m.group(2)
            if url in doc_ok:
                return 'href=%s%s%s%s' % (q, prefix, doc_ok[url], q)
            u = urlparse(url)
            if u.netloc in DEAD_HOST_REDIRECTS:
                return 'href=%s%s%s%s' % (q, prefix, DEAD_HOST_REDIRECTS[u.netloc], q)
            if u.netloc in SITE_HOSTS:
                path = u.path.rstrip('/')
                if path in ('', '/home'):
                    return 'href=%s%s%s' % (q, prefix or './', q)
                dated = re.match(r'^/(?:blog/)?\d{4}/\d\d/\d\d/([^/]+)$', path)
                if dated and dated.group(1) in slug_map:
                    return 'href=%s%sblog/%s/%s' % (q, prefix, slug_map[dated.group(1)], q)
                if path in by_old:
                    return 'href=%s%s%s%s' % (q, prefix, by_old[path] + (('#' + u.fragment) if u.fragment else ''), q)
            return m.group(0)
        body = re.sub(r'href=(["\'])(https?://[^"\']+)\1', link, body)
        body = body.replace('href="#DEMO#"', 'href="%s%s"' % (prefix, demo_target))
        body = body.replace('href="#CONTACT#"', 'href="%scontact-us/"' % prefix)
        if FILE_LINKS:
            # Directory links -> explicit index.html so browsers opening files from disk find the page.
            body = re.sub(r'href="((?:\.\./|\./)*(?:[\w.-]+/)*)(#[^"]*)?"',
                          lambda m: m.group(0) if not m.group(1) else 'href="%sindex.html%s"' % (m.group(1), m.group(2) or ''), body)
        return body

    # ---- page chrome
    def nav_html(prefix, current):
        def li(n):
            href = n['target'] if n['target'].startswith(('http', '#')) else prefix + n['target']
            if n['target'] == '' :
                href = prefix or './'
            ext = ' target="_blank" rel="noopener"' if n['target'].startswith('http') else ''
            sub = ''
            if n['kids']:
                sub = '<ul>%s</ul>' % ''.join(li(k) for k in n['kids'])
            label = esc(n['label'])
            if n['target'] == '#':
                a = '<span class="nav-label" tabindex="0">%s</span>' % label
            else:
                cur = ' aria-current="page"' if n['target'] == current else ''
                a = '<a href="%s"%s%s%s>%s</a>' % (href, ext, cur, ' class="nav-cta btn solid-yellow-round-button"' if n['demo'] else '', label)
            return '<li%s>%s%s</li>' % (' class="has-sub"' if n['kids'] else '', a, sub)
        return '<ul class="nav">%s</ul>' % ''.join(li(n) for n in nav)

    logo_local = url_to_local.get('https://officeautomata.wordpress.com/wp-content/uploads/2020/05/d172c-office-logo.png')
    logo_ok = logo_local and 'https://officeautomata.wordpress.com/wp-content/uploads/2020/05/d172c-office-logo.png' not in failed

    def page_html(title, body, rel_path, desc='', cls_extra=''):
        depth = rel_path.count('/')
        prefix = '../' * depth
        logo = '<img src="%s%s" alt="%s">' % (prefix, logo_local, SITE_NAME) if logo_ok else SITE_NAME
        full_title = SITE_NAME if rel_path == '' else '%s – %s' % (html.unescape(title), SITE_NAME)
        return rewrite('''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%s</title>
<meta name="description" content="%s">
<link rel="stylesheet" href="%sassets/style.css">
</head>
<body class="%s">
<header class="site-header"><div class="bar">
<a class="brand" href="%s">%s</a>
<button class="nav-toggle" aria-label="Menu" aria-expanded="false">☰</button>
<nav>%s</nav>
</div></header>
<main>
%s
</main>
<footer class="site-footer"><div class="bar footer-cols">
<div><h4>Support</h4><a href="{p}get-support/">Get Support</a></div>
<div><h4>Careers</h4><a href="{p}contact-us/">Contact Us</a></div>
<div><h4>Contact</h4><a href="{p}contact-us/">Contact Us</a></div>
<div><h4>Privacy and Policy</h4><a href="{p}chrome-privacy-policy/">OfficeAutomata Privacy Policy (Desktop, Chrome and Edge)</a><a href="{p}privacy-security/">Privacy &amp; Security</a></div>
<div class="company"><h4>OfficeAutomata Inc</h4><a href="tel:+13235772653">(323) 577-2653</a><address>1425 Broadway #20-6841<br>Seattle, WA 98122-3854</address></div>
</div><div class="bar copyright"><p>© {year} OfficeAutomata Inc. All rights reserved.</p></div></footer>
<script src="{p}assets/site.js" defer></script>
</body>
</html>
'''.replace('{p}', prefix).replace('{year}', '2026') % (esc(full_title), esc(desc), prefix, cls_extra, prefix or './', logo, nav_html(prefix, rel_path), body), prefix)

    def write(rel, content):
        d = os.path.join(OUT, rel)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'index.html'), 'w', encoding='utf-8', newline='\n') as f:
            f.write(content)

    # ---- build pages
    unknown_sc = set()
    for p in pages:
        rel = new_path(p)
        prefix = '../' * rel.count('/')
        ctx = Ctx(prefix, posts)
        c = p['content']
        for slug, old, new in CONTENT_FIXES:
            if slug == p['slug']:
                if old not in c:
                    print('content fix not applied (text not found):', slug, old[:50])
                c = c.replace(old, new)
        if '[et_pb_section' in c:
            body = render_children(parse_shortcodes(c), ctx)
            cls_extra = 'divi'
        else:
            body = '<section class="wrap article"><h1>%s</h1>%s</section>' % (esc(html.unescape(p['title'])), autop(clean_wp(c)))
            cls_extra = 'plain'
        unknown_sc.update(re.findall(r'\[(?!/|et_pb_)([a-z_\-]+)', c))
        write(rel, page_html(p['title'], body, rel, cls_extra=cls_extra))

    # ---- posts
    for p in posts:
        rel = new_path(p)
        c = p['content']
        tags = [t for d, t in p['cats'] if d == 'post_tag']
        body = ('<article class="wrap article"><h1>%s</h1><p class="meta"><time>%s</time>%s</p>%s'
                '<p><a href="../">← All posts</a></p></article>') % (
            esc(html.unescape(p['title'])), p['date'], (' · ' + ', '.join(esc(t) for t in tags)) if tags else '',
            tidy_text(autop(clean_wp(c))))
        write(rel, page_html(p['title'], body, rel, cls_extra='post'))

    # ---- blog index
    ctx = Ctx('../', posts)
    write('blog/', page_html('Blog', '<section class="wrap article"><h1>Blog</h1>%s</section>' % blog_list_html(ctx), 'blog/', cls_extra='plain'))

    # ---- static assets
    shutil.copy(os.path.join(ROOT, 'tools', 'site.js'), os.path.join(OUT, 'assets', 'site.js'))
    base_css = open(os.path.join(ROOT, 'tools', 'base.css'), encoding='utf-8-sig').read()
    divi_css = html.unescape(open(os.path.join(ROOT, 'tools', 'divi.css'), encoding='utf-8').read())
    divi_css = re.sub(r"@import[^;]*;", '', divi_css)
    with open(os.path.join(OUT, 'assets', 'style.css'), 'w', encoding='utf-8') as f:
        f.write("@import url('https://fonts.googleapis.com/css2?family=Maven+Pro:wght@400;500;600;700;800&display=swap');\n")
        f.write(base_css + '\n/* ---- original site custom CSS ---- */\n' + divi_css)

    print('pages:', len(pages), 'posts:', len(posts))
    print('leftover non-Divi shortcodes stripped:', sorted(unknown_sc))
    print('nav:', [(n['label'], n['target'], [(k['label'], k['target']) for k in n['kids']]) for n in nav])
    if failed:
        print('failed images (removed from pages):', len(failed))
        for u in sorted(failed):
            print('   ', u)


if __name__ == '__main__':
    main()
