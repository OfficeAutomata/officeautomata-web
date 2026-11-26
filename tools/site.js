(function () {
  var t = document.querySelector('.nav-toggle');
  if (t) {
    t.addEventListener('click', function () {
      var open = document.body.classList.toggle('nav-open');
      t.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
  }
  document.querySelectorAll('.et_pb_tabs').forEach(function (box) {
    var btns = box.querySelectorAll('.tab-nav button');
    var panes = box.querySelectorAll('.tab-pane');
    btns.forEach(function (b) {
      b.addEventListener('click', function () {
        btns.forEach(function (x, i) {
          var on = x === b;
          x.setAttribute('aria-selected', on ? 'true' : 'false');
          panes[i].hidden = !on;
        });
      });
    });
  });
})();
