// Searching for children on the family screens, as the person types.
//
// Two places use it, marked by data attributes:
//   [data-family-builder]  New family: Add puts a child in the list on the right,
//                          and the first child fills in the family's details.
//   [data-child-adder]     A family's page: Add posts that one child to the family.
//
// Both pages work without this file (see their templates); this only saves the
// round trips. Results come from families:student_search, which is scoped to
// the children this account can see. Every value is set with textContent.
(function () {
  'use strict';

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  }

  function searcher(root, render) {
    var input = root.querySelector('[data-search-input]');
    var button = root.querySelector('[data-search-button]');
    var form = root.querySelector('[data-search-form]');
    var list = root.querySelector('[data-results]');
    var url = root.getAttribute('data-search-url');
    var min = parseInt(root.getAttribute('data-min-length'), 10) || 2;
    var timer = null;
    var asked = 0;
    if (!input || !list || !url || !window.fetch) return null;
    if (button) button.hidden = true;
    if (form) form.addEventListener('submit', function (e) { e.preventDefault(); run(); });

    function run() {
      var query = input.value.trim();
      var ticket = ++asked;
      if (query.length < min) { list.replaceChildren(); return; }
      fetch(url + '?q=' + encodeURIComponent(query), {
        credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest' }
      })
        .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
        .then(function (data) { if (ticket === asked) render(data.results || [], query); })
        .catch(function () {
          if (ticket !== asked) return;
          list.replaceChildren(el('li', 'py-3 text-sm text-overdue-strong', 'Search did not work. Try again.'));
        });
    }
    input.addEventListener('input', function () {
      window.clearTimeout(timer);
      timer = window.setTimeout(run, 220);
    });
    return { run: run, list: list, input: input };
  }

  function resultRow(child, showCampus, action) {
    var li = el('li', 'flex items-start justify-between gap-3 py-3');
    var info = el('div', 'min-w-0 text-sm');
    info.appendChild(el('p', 'font-semibold text-ink-900', child.name));
    var line = [child['class'], child.admission_number];
    if (showCampus && child.campus) line.push(child.campus);
    info.appendChild(el('p', 'text-ink-600', line.filter(Boolean).join(' · ')));
    var parent = 'Parent: ' + (child.parent_name || 'not recorded') +
      (child.parent_phone ? ' · ' + child.parent_phone : '');
    info.appendChild(el('p', 'text-xs text-ink-500', parent));
    li.appendChild(info);
    if (child.family) {
      var note = el('p', 'mt-1 text-xs font-medium text-partial-strong', 'Already in ');
      var a = el('a', 'underline', child.family.name);
      a.href = child.family.url;
      note.appendChild(a);
      info.appendChild(note);
    } else {
      li.appendChild(action(child));
    }
    return li;
  }

  // --- New family ----------------------------------------------------------------
  var builder = document.querySelector('[data-family-builder]');
  if (builder) {
    var createForm = builder.querySelector('[data-create-form]');
    var chosenList = builder.querySelector('[data-chosen]');
    var emptyNote = builder.querySelector('[data-chosen-empty]');
    var showCampus = builder.getAttribute('data-show-campus') === 'yes';
    var known = {};

    function chosenIds() {
      return Array.prototype.map.call(
        chosenList.querySelectorAll('input[name="child"]'), function (i) { return i.value; });
    }
    function fill(name, value) {
      var field = createForm.querySelector('[name="' + name + '"]');
      if (field && !field.value && value) field.value = value;
    }
    function refreshEmpty() { emptyNote.hidden = chosenIds().length > 0; }

    function add(child) {
      if (chosenIds().indexOf(String(child.id)) !== -1) return;
      if (!chosenIds().length) {
        fill('name', child.surname ? 'The ' + child.surname + ' family' : '');
        fill('contact_name', child.parent_name);
        fill('contact_phone', child.parent_phone);
        fill('contact_email', child.parent_email);
      }
      var li = el('li', 'flex items-center justify-between gap-3 rounded-md bg-ink-50 px-3 py-2 text-sm');
      li.setAttribute('data-chosen-id', child.id);
      var hidden = el('input'); hidden.type = 'hidden'; hidden.name = 'child'; hidden.value = child.id;
      var text = el('span', 'min-w-0');
      text.appendChild(el('span', 'block font-semibold text-ink-900', child.name));
      text.appendChild(el('span', 'block text-xs text-ink-600',
        [child['class'], child.admission_number].filter(Boolean).join(' · ')));
      var remove = el('button', 'btn btn-ghost btn-sm', 'Remove'); remove.type = 'button';
      remove.addEventListener('click', function () { li.remove(); refreshEmpty(); search && search.run(); });
      li.append(hidden, text, remove);
      chosenList.appendChild(li);
      refreshEmpty();
    }

    // The children the server already put in the list get a working Remove too.
    Array.prototype.forEach.call(chosenList.querySelectorAll('[data-remove]'), function (link) {
      link.addEventListener('click', function (e) {
        e.preventDefault();
        link.closest('li').remove();
        refreshEmpty();
        if (search) search.run();
      });
    });

    var search = searcher(builder, function (results) {
      var taken = chosenIds();
      var rows = results.filter(function (c) { return taken.indexOf(String(c.id)) === -1; });
      known = {};
      search.list.replaceChildren.apply(search.list, rows.length ? rows.map(function (child) {
        known[child.id] = child;
        return resultRow(child, showCampus, function (c) {
          var b = el('button', 'btn btn-lime btn-sm shrink-0', 'Add'); b.type = 'button';
          b.addEventListener('click', function () { add(c); b.closest('li').remove(); });
          return b;
        });
      }) : [el('li', 'py-3 text-sm text-ink-500', 'No active student matches that.')]);
    });
  }

  // --- A family's page: add one child --------------------------------------------
  var adder = document.querySelector('[data-child-adder]');
  if (adder) {
    var addUrl = adder.getAttribute('data-add-url');
    var token = adder.querySelector('input[name="csrfmiddlewaretoken"]');
    var showCampusHere = adder.getAttribute('data-show-campus') === 'yes';
    var fallback = adder.querySelector('[data-fallback]');
    var live = adder.querySelector('[data-live]');
    if (!window.fetch || !live) return;
    if (fallback) fallback.hidden = true;
    live.hidden = false;
    var adderSearch = searcher(adder, function (results) {
      adderSearch.list.replaceChildren.apply(adderSearch.list, results.length ? results.map(function (child) {
        return resultRow(child, showCampusHere, function (c) {
          var f = el('form', 'shrink-0'); f.method = 'post'; f.action = addUrl;
          var t = el('input'); t.type = 'hidden'; t.name = 'csrfmiddlewaretoken'; t.value = token ? token.value : '';
          var h = el('input'); h.type = 'hidden'; h.name = 'child'; h.value = c.id;
          var b = el('button', 'btn btn-lime btn-sm', 'Add'); b.type = 'submit';
          f.append(t, h, b);
          return f;
        });
      }) : [el('li', 'py-3 text-sm text-ink-500', 'No active student matches that.')]);
    });
  }
})();
