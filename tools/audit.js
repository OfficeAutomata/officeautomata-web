// In-browser layout audit. Injected into a copy of each page by tools/audit.py; writes JSON into <title>.
(function () {
  function rgb(s) { var m = s.match(/rgba?\(([^)]+)\)/); if (!m) return null; var p = m[1].split(',').map(parseFloat); return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 }; }
  function lum(c) { function f(v) { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); } return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b); }
  function bgOf(el) {
    for (var e = el; e && e !== document.documentElement; e = e.parentElement) {
      var cs = getComputedStyle(e);
      if (cs.backgroundImage && cs.backgroundImage !== 'none') return null; // can't judge text over images
      var c = rgb(cs.backgroundColor);
      if (c && c.a > 0.5) return c;
    }
    return { r: 255, g: 255, b: 255, a: 1 };
  }
  function label(el) {
    var t = (el.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 60);
    return el.tagName.toLowerCase() + (el.className && typeof el.className === 'string' ? '.' + el.className.split(' ').slice(0, 2).join('.') : '') + ' "' + t + '"';
  }
  var W = document.documentElement.clientWidth, issues = [];
  function add(kind, el, extra) { if (issues.length < 80) issues.push(kind + ': ' + label(el) + (extra ? ' ' + extra : '')); }
  var main = document.querySelector('main') || document.body;

  (window.__imgErrors || []).forEach(function (src) { issues.push('BROKEN-IMG: ' + src); });
  document.querySelectorAll('body *').forEach(function (el) {
    var r = el.getBoundingClientRect();
    if (r.width > 0 && r.right > W + 2) {
      var p = el.parentElement.getBoundingClientRect();
      if (p.right <= W + 2) add('OVERFLOW', el, Math.round(r.right - W) + 'px');
    }
  });
  main.querySelectorAll('p,li,h1,h2,h3,h4,h5,h6,a,span,strong,td,label,summary').forEach(function (el) {
    var own = Array.prototype.some.call(el.childNodes, function (n) { return n.nodeType === 3 && n.textContent.trim().length > 2; });
    if (!own) return;
    var r = el.getBoundingClientRect(); if (r.width === 0 || r.height === 0) return;
    var cs = getComputedStyle(el); if (cs.visibility === 'hidden' || parseFloat(cs.opacity) < 0.1) return;
    var fg = rgb(cs.color), bg = bgOf(el); if (!fg || !bg) return;
    var L1 = lum(fg), L2 = lum(bg), ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
    var large = parseFloat(cs.fontSize) >= 24 || (parseFloat(cs.fontSize) >= 18.6 && parseInt(cs.fontWeight) >= 700);
    if (ratio < (large ? 3 : 4.5)) add('CONTRAST', el, ratio.toFixed(2) + ':1');
  });
  // Leftover JavaScript/CSS shown as text.
  var txt = main.innerText || '';
  var code = txt.match(/function\s*\(|\bvar\s+\w+\s*=|document\.getElement|\w+\s*\{\s*[\w-]+\s*:[^}]*;/g);
  if (code) issues.push('CODE-AS-TEXT: ' + code.slice(0, 3).join(' | '));
  // Raw shortcodes shown as text.
  var sc = txt.match(/\[\/?[a-z_][\w-]*(?:\s[^\]]*)?\]/g);
  if (sc) issues.push('SHORTCODE-TEXT: ' + sc.slice(0, 5).join(' '));
  // Text that is cut off at the bottom of the page source (e.g. an unclosed comment).
  if (!document.querySelector('footer.site-footer')) issues.push('NO-FOOTER: page content truncated');
  main.querySelectorAll('p').forEach(function (p) {
    var cs = getComputedStyle(p), len = (p.innerText || '').trim().length, r = p.getBoundingClientRect();
    if (r.width === 0) return;
    if (cs.textAlign === 'center' && len > 260 && !p.closest('.on-dark,[style*="background-image"]')) add('CENTERED-LONG', p, len + ' chars');
    var cpl = r.width / (parseFloat(cs.fontSize) * 0.5);
    if (len > 200 && cpl > 105) add('LONG-LINES', p, Math.round(cpl) + ' chars/line');
  });
  main.querySelectorAll('.et_pb_section,.et_pb_row,.et_pb_column').forEach(function (el) {
    var r = el.getBoundingClientRect(); if (r.height < 160) return;
    var kids = Array.prototype.filter.call(el.children, function (k) { var kr = k.getBoundingClientRect(); return kr.height > 0; });
    var used = kids.reduce(function (s, k) { return s + k.getBoundingClientRect().height; }, 0);
    var bgImg = getComputedStyle(el).backgroundImage !== 'none';
    if (!bgImg && used < 20) add('EMPTY-BLOCK', el, Math.round(r.height) + 'px tall');
  });
  document.title = 'AUDIT' + JSON.stringify({ W: W, issues: issues });
})();
