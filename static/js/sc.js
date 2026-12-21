/* The app screens' few behaviours: copy buttons, and live filtering of the
   school search. Everything works without it; this only saves taps. */
(function () {
  'use strict';
  // The front page's intro: it fades out by itself when it has played (CSS),
  // and Escape ends it early. Either way the page is left as it was.
  var intro = document.querySelector('[data-intro]');
  if (intro && document.documentElement.classList.contains('show-intro')) {
    var closeIntro = function () {
      document.documentElement.classList.remove('show-intro');
    };
    intro.addEventListener('animationend', function (event) {
      if (event.target === intro) closeIntro();
    });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') closeIntro();
    });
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

  // State, then City: the City list narrows to the state picked, stays off
  // until there is one, and "Other" opens a box for a town typed in words.
  document.querySelectorAll('[data-state-picker]').forEach(function (stateEl) {
    var form = stateEl.form;
    var cityEl = form && form.querySelector('[data-city-picker]');
    if (!cityEl) return;
    var otherWrap = form.querySelector('[data-city-other-wrap]');
    var placeholder = cityEl.querySelector('option[value=""]');
    var other = cityEl.querySelector('option[value="__other__"]');
    var groups = {};
    cityEl.querySelectorAll('optgroup').forEach(function (group) {
      groups[group.label] = Array.prototype.map.call(group.querySelectorAll('option'), function (o) {
        return { value: o.value, text: o.textContent };
      });
    });
    var label = function (state) { return state === 'FCT' ? 'FCT (Abuja)' : state; };
    var showOther = function () {
      if (otherWrap) otherWrap.hidden = cityEl.value !== '__other__';
    };
    var fill = function () {
      var chosen = cityEl.value;
      var options = groups[label(stateEl.value)] || [];
      cityEl.innerHTML = '';
      if (placeholder) cityEl.appendChild(placeholder);
      options.forEach(function (o) {
        var option = document.createElement('option');
        option.value = o.value; option.textContent = o.text;
        cityEl.appendChild(option);
      });
      if (other) cityEl.appendChild(other);
      cityEl.disabled = !stateEl.value;
      var keep = Array.prototype.some.call(cityEl.options, function (o) { return o.value === chosen; });
      cityEl.value = keep ? chosen : '';
      showOther();
    };
    stateEl.addEventListener('change', fill);
    cityEl.addEventListener('change', showOther);
    fill();
  });
  // The price page's swipe cards: the dot under the card in view lights up.
  Array.prototype.forEach.call(document.querySelectorAll('[data-swipe]'), function (track) {
    var dots = track.parentNode.querySelector('[data-swipe-dots]');
    if (!dots) return;
    var marks = dots.querySelectorAll('i');
    var cards = track.children;
    var sync = function () {
      var left = track.getBoundingClientRect().left;
      var best = 0, gap = Infinity;
      for (var n = 0; n < cards.length; n++) {
        var off = Math.abs(cards[n].getBoundingClientRect().left - left - 22);
        if (off < gap) { gap = off; best = n; }
      }
      for (var m = 0; m < marks.length; m++) marks[m].classList.toggle('is-on', m === best);
    };
    track.addEventListener('scroll', function () { window.requestAnimationFrame(sync); }, { passive: true });
    sync();
  });
})();
