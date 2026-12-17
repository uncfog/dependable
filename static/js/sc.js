/* The app screens' few behaviours: copy buttons, and live filtering of the
   school search. Everything works without it; this only saves taps. */
(function () {
  'use strict';
  // The front page's intro: Skip and Continue close it and hand focus to the page.
  var intro = document.querySelector('[data-intro]');
  if (intro && document.documentElement.classList.contains('show-intro')) {
    var closeIntro = function () {
      document.documentElement.classList.remove('show-intro');
      var main = document.getElementById('main');
      if (main) { main.setAttribute('tabindex', '-1'); main.focus({ preventScroll: true }); }
    };
    intro.addEventListener('click', function (event) {
      if (event.target.closest('[data-intro-close]')) closeIntro();
    });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') closeIntro();
    });
    // Focus the dialog itself, so a screen reader starts there and Tab reaches Skip.
    intro.setAttribute('tabindex', '-1');
    intro.focus({ preventScroll: true });
  }

  document.addEventListener('click', function (event) {
    if (event.target.closest('[data-print]')) { window.print(); return; }
    var btn = event.target.closest('[data-copy]');
    if (!btn) return;
    var label = btn.textContent;
    var flash = function (text) {
      btn.textContent = text;
      setTimeout(function () { btn.textContent = label; }, 1400);
    };
    try {
      navigator.clipboard.writeText(btn.getAttribute('data-copy')).then(
        function () { flash('Copied'); }, function () { flash('Not available'); });
    } catch (e) { flash('Not available'); }
  });

  // Pick school: filter the listed rows as the parent types; the form still
  // searches the server on submit, for schools beyond the first page.
  var search = document.querySelector('[data-school-filter]');
  if (search) {
    var rows = Array.prototype.slice.call(document.querySelectorAll('[data-school-name]'));
    var list = document.querySelector('[data-school-list]');
    var none = document.querySelector('[data-school-none]');
    search.addEventListener('input', function () {
      var q = search.value.trim().toLowerCase();
      var shown = 0;
      rows.forEach(function (row) {
        var hit = row.getAttribute('data-school-name').indexOf(q) !== -1;
        row.hidden = !hit;
        if (hit) shown += 1;
      });
      if (list) list.hidden = shown === 0;
      if (none) none.hidden = !(q && shown === 0);
    });
  }
})();
