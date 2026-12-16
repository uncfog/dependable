/* Record a payment (templates/payments/record.html).
 *
 * Finds children as you type, keeps a card per child picked, suggests brothers and
 * sisters who owe, and previews each child's share of the amount with the same rules
 * as apps.payments.allocation.plan_split, in kobo. The server checks it all again on
 * the confirm step and decides; this only saves taps.
 *
 * Without this script the page still works: the search is a GET, and each match,
 * sibling and Remove is a link that reloads the page with the children named in it.
 */
(function () {
  'use strict';

  var who = document.querySelector('[data-record-who]');
  var form = document.querySelector('[data-record-form]');
  if (!who || !form) return;

  var Money = window.SchoolCordMoney || {
    parse: function (t) { return parseFloat(String(t).replace(/[^\d.]/g, '')) || 0; },
    naira: function (v) { return '₦' + Number(v).toLocaleString('en-NG'); }
  };

  var search = who.querySelector('[data-record-search]');
  var searchBox = who.querySelector('[data-search-box]');
  var searchForm = who.querySelector('[data-search-form]');
  var results = who.querySelector('[data-results]');
  var cards = who.querySelector('[data-children]');
  var siblingsBox = who.querySelector('[data-siblings]');
  var another = who.querySelector('[data-another]');
  var inputs = form.querySelector('[data-child-inputs]');
  var amount = form.querySelector('input[name="amount"]');
  var amountLabel = form.querySelector('[data-amount-label]');
  var amountHint = form.querySelector('[data-amount-hint]');
  var shareCard = form.querySelector('[data-share-card]');
  var shareRows = form.querySelector('[data-share-rows]');
  var shareTotal = form.querySelector('[data-share-total]');
  var reference = form.querySelector('[data-reference]');
  var cashNote = form.querySelector('[data-cash-note]');
  var button = form.querySelector('[data-continue]');
  var file = form.querySelector('input[name="receipt"]');
  var dropText = form.querySelector('[data-drop-text]');

  var initial = document.getElementById('record-children');
  var children = initial ? JSON.parse(initial.textContent) : [];
  var siblings = [];

  // -- money in kobo ---------------------------------------------------------
  function kobo(value) { return Math.round(Money.parse(value) * 100); }
  function naira(k) { return Money.naira(k / 100); }

  // -- the shares: payments.allocation.plan_split ----------------------------
  function compare(a, b) {
    // Python's tuple order on (oldest is None, oldest, -owed, pk).
    var an = a.oldest === null, bn = b.oldest === null;
    if (an !== bn) return an ? 1 : -1;
    if (!an) {
      for (var i = 0; i < Math.max(a.oldest.length, b.oldest.length); i += 1) {
        if (a.oldest[i] === undefined) return -1;
        if (b.oldest[i] === undefined) return 1;
        if (a.oldest[i] < b.oldest[i]) return -1;
        if (a.oldest[i] > b.oldest[i]) return 1;
      }
    }
    if (a.room !== b.room) return b.room - a.room;
    return a.pk - b.pk;
  }

  function plan(total, list, how) {
    var given = {};
    var room = {};
    list.forEach(function (c) { given[c.pk] = 0; room[c.pk] = kobo(c.owed); });
    var left = total;
    if (how === 'custom') {
      list.forEach(function (c) {
        var box = form.querySelector('[name="share_' + c.pk + '"]');
        given[c.pk] = box ? kobo(box.value) : 0;
      });
      return given;
    }
    if (how === 'oldest') {
      list.map(function (c) { return { pk: c.pk, oldest: c.oldest, room: room[c.pk] }; })
        .sort(compare)
        .forEach(function (c) {
          var take = Math.min(left, room[c.pk]);
          given[c.pk] += take; left -= take;
        });
      return given;
    }
    if (how === 'proportional') {
      var totalRoom = 0;
      list.forEach(function (c) { totalRoom += room[c.pk]; });
      var takeAll = Math.min(left, totalRoom);
      if (totalRoom <= 0) return given;
      // BigInt: a large school's kobo multiplied together passes 2^53.
      var remainders = [];
      var handed = 0;
      list.forEach(function (c) {
        if (room[c.pk] <= 0) return;
        var num = BigInt(takeAll) * BigInt(room[c.pk]);
        var den = BigInt(totalRoom);
        given[c.pk] = Number(num / den);
        handed += given[c.pk];
        remainders.push({ pk: c.pk, rem: num % den });
      });
      var spare = takeAll - handed;
      remainders.sort(function (a, b) {
        if (a.rem !== b.rem) return a.rem > b.rem ? -1 : 1;
        return a.pk - b.pk;
      });
      for (var j = 0; j < remainders.length && spare > 0; j += 1) {
        var pk = remainders[j].pk;
        if (given[pk] < room[pk]) { given[pk] += 1; spare -= 1; }
      }
      return given;
    }
    // Equally: the same to each, never more than a child owes.
    var open = list.filter(function (c) { return room[c.pk] > 0; });
    while (left > 0 && open.length) {
      var each = Math.floor(left / open.length), extra = left % open.length, still = [];
      open.forEach(function (c, index) {
        var take = Math.min(each + (index < extra ? 1 : 0), room[c.pk] - given[c.pk]);
        given[c.pk] += take; left -= take;
        if (given[c.pk] < room[c.pk]) still.push(c);
      });
      if (still.length === open.length && each === 0 && extra === 0) break;
      open = still;
    }
    return given;
  }

  function mode() {
    var picked = form.querySelector('input[name="share_mode"]:checked');
    return picked ? picked.value : 'proportional';
  }

  // -- drawing ---------------------------------------------------------------
  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function drawCards() {
    cards.textContent = '';
    inputs.textContent = '';
    children.forEach(function (c) {
      var card = el('div', 'record-child');
      card.setAttribute('data-child-card', c.pk);
      var avatar = el('span', 'avatar avatar-sm bg-mint-soft', c.initials);
      avatar.setAttribute('aria-hidden', 'true');
      var body = el('span', 'min-w-0 flex-1');
      body.appendChild(el('span', 'row-title block truncate', c.name));
      var meta = el('span', 'row-meta', c.cls + ' · balance ');
      meta.appendChild(el('b', 'numeric text-ink-900', c.balance_label));
      body.appendChild(meta);
      var remove = el('button', 'auth-link px-1 py-3 text-sm', children.length > 1 ? 'Remove' : 'Change');
      remove.type = 'button';
      remove.addEventListener('click', function () { removeChild(c.pk); });
      card.appendChild(avatar); card.appendChild(body); card.appendChild(remove);
      cards.appendChild(card);
      var hidden = document.createElement('input');
      hidden.type = 'hidden'; hidden.name = 'children'; hidden.value = c.pk;
      inputs.appendChild(hidden);
    });
    // The no-script search carries the picks in the URL; keep them in step.
    if (searchForm) {
      searchForm.querySelectorAll('input[name="student"]').forEach(function (n) { n.remove(); });
      children.forEach(function (c) {
        var hidden = document.createElement('input');
        hidden.type = 'hidden'; hidden.name = 'student'; hidden.value = c.pk;
        searchForm.appendChild(hidden);
      });
    }
    another.hidden = !children.length;
    if (!children.length) { searchBox.hidden = false; }
    drawSiblings();
    drawShareRows();
    refresh();
  }

  function drawSiblings() {
    if (!siblingsBox) return;
    siblingsBox.textContent = '';
    var chosen = children.map(function (c) { return c.pk; });
    var offer = siblings.filter(function (s) { return chosen.indexOf(s.pk) === -1; });
    offer.forEach(function (s) {
      var add = el('button', 'filter-chip w-full justify-between');
      add.type = 'button';
      add.appendChild(el('span', '', 'Add ' + s.name.split(' ')[0] + ' to this payment'));
      add.appendChild(el('span', 'numeric', naira(kobo(s.owed))));
      add.addEventListener('click', function () { addChild(s); });
      siblingsBox.appendChild(add);
    });
    siblingsBox.hidden = !offer.length;
  }

  function drawShareRows() {
    var kept = {};
    shareRows.querySelectorAll('input[name^="share_"]').forEach(function (box) { kept[box.name] = box.value; });
    shareRows.textContent = '';
    children.forEach(function (c) {
      var row = el('div', 'share-row');
      row.setAttribute('data-share-row', c.pk);
      var top = el('div', 'flex items-baseline justify-between gap-3');
      top.appendChild(el('span', 'row-title text-base', c.name));
      top.appendChild(el('span', 'numeric font-extrabold text-ink-900', '—')).setAttribute('data-share-amount', '');
      row.appendChild(top);
      var custom = el('div', 'money-field mt-1.5');
      custom.setAttribute('data-share-custom', '');
      var label = el('label', 'sr-only', c.name + "'s share");
      label.htmlFor = 'id_share_' + c.pk;
      var box = document.createElement('input');
      box.type = 'text'; box.name = 'share_' + c.pk; box.id = 'id_share_' + c.pk;
      box.className = 'field-input'; box.inputMode = 'decimal'; box.autocomplete = 'off';
      box.placeholder = '0'; box.setAttribute('data-money', '');
      box.value = kept[box.name] || '';
      custom.appendChild(label); custom.appendChild(box);
      row.appendChild(custom);
      row.appendChild(el('span', 'row-meta mt-1', '')).setAttribute('data-share-state', '');
      shareRows.appendChild(row);
    });
  }

  function refresh() {
    var several = children.length > 1;
    var total = amount ? kobo(amount.value) : 0;
    var how = mode();
    shareCard.hidden = !several;
    if (amountLabel) amountLabel.textContent = several ? 'Total received' : 'Amount received';

    if (amountHint) {
      if (children.length === 1) {
        var room = kobo(children[0].owed);
        amountHint.textContent = total > room
          ? 'That is more than ' + children[0].name.split(' ')[0] + ' owes (' + naira(room) + ').'
          : 'Owes ' + naira(room);
        amountHint.className = 'field-hint' + (total > room ? ' tone-text-overdue font-semibold' : '');
      } else if (several) {
        var owed = 0;
        children.forEach(function (c) { owed += kobo(c.owed); });
        amountHint.textContent = 'Together they owe ' + naira(owed);
        amountHint.className = 'field-hint';
      } else {
        amountHint.textContent = '';
      }
    }

    if (several) {
      var given = plan(total, children, how);
      var shared = 0;
      children.forEach(function (c) {
        var row = shareRows.querySelector('[data-share-row="' + c.pk + '"]');
        if (!row) return;
        var share = given[c.pk] || 0;
        var owes = kobo(c.owed);
        shared += share;
        row.querySelector('[data-share-custom]').hidden = how !== 'custom';
        row.querySelector('[data-share-amount]').textContent = naira(share);
        var state = row.querySelector('[data-share-state]');
        if (share > owes) {
          state.textContent = 'More than they owe (' + naira(owes) + ')';
          state.className = 'row-meta mt-1 tone-text-overdue';
        } else if (owes && share === owes) {
          state.textContent = 'Fully paid';
          state.className = 'row-meta mt-1 tone-text-paid font-semibold';
        } else {
          state.textContent = 'Owes ' + naira(owes) + ' · ' + naira(owes - share) + ' after';
          state.className = 'row-meta mt-1';
        }
      });
      var left = total - shared;
      if (how === 'custom') {
        shareTotal.hidden = !total;
        shareTotal.textContent = 'Shared ' + naira(shared) + ' of ' + naira(total)
          + (left > 0 ? ' · ' + naira(left) + ' left to share' : left < 0 ? ' · ' + naira(-left) + ' too much' : '');
        shareTotal.className = 'mt-3 text-sm font-semibold ' + (left === 0 ? 'tone-text-paid' : 'tone-text-partial');
      } else {
        shareTotal.hidden = !(total && left > 0);
        shareTotal.textContent = naira(left) + ' is more than these children owe together.';
        shareTotal.className = 'mt-3 text-sm font-semibold tone-text-partial';
      }
    }

    var method = form.querySelector('input[name="method"]:checked');
    var cash = method && method.value === 'cash';
    if (reference) reference.hidden = !!cash;
    if (cashNote) cashNote.hidden = !cash;

    if (button) {
      button.textContent = total && children.length
        ? 'Continue with ' + naira(total) + (several ? ' for ' + children.length + ' children' : '')
        : 'Continue';
    }
  }

  // -- picking ----------------------------------------------------------------
  var childUrl = search ? search.getAttribute('data-child-url') : '';
  var searchUrl = search ? search.getAttribute('data-search-url') : '';

  function get(url) {
    return fetch(url, { headers: { 'X-Requested-With': 'fetch' }, credentials: 'same-origin' })
      .then(function (response) {
        if (!response.ok) throw new Error(response.status);
        return response.json();
      });
  }

  function addChild(c) {
    if (children.some(function (x) { return x.pk === c.pk; })) return;
    children.push(c);
    if (search) search.value = '';
    results.hidden = true;
    searchBox.hidden = true;
    var first = children.length === 1;
    var query = '?student=' + c.pk + children.map(function (x) { return '&chosen=' + x.pk; }).join('');
    get(childUrl + query).then(function (data) {
      // Brothers and sisters of the first child: the family's, never a surname match.
      if (first) siblings = data.siblings || [];
      // The server's figures for the card, in case the search's were older.
      children = children.map(function (x) { return x.pk === data.child.pk ? data.child : x; });
      drawCards();
    }).catch(function () {});
    drawCards();
  }

  function removeChild(pk) {
    children = children.filter(function (c) { return c.pk !== pk; });
    if (!children.length) siblings = [];
    drawCards();
    if (!children.length && search) search.focus();
  }

  function showResults(list) {
    results.textContent = '';
    var none = who.querySelector('[data-no-results]');
    if (none) none.remove();
    list.forEach(function (c) {
      var row = el('button', 'list-row w-full text-left');
      row.type = 'button';
      var body = el('span', 'min-w-0 flex-1');
      body.appendChild(el('span', 'row-title block truncate', c.name));
      body.appendChild(el('span', 'row-meta', c.cls + ' · ' + c.adm + (c.campus ? ' · ' + c.campus : '')));
      row.appendChild(body);
      row.appendChild(el('span', 'numeric font-bold text-ink-900', c.balance_label));
      row.addEventListener('click', function () { addChild(c); });
      results.appendChild(row);
    });
    results.hidden = !list.length;
    if (!list.length && search.value.trim().length >= 2) {
      var p = el('p', 'mt-2 text-sm text-ink-600', 'No child here matches “' + search.value.trim() + '”.');
      p.setAttribute('data-no-results', '');
      searchBox.appendChild(p);
    }
  }

  if (search && window.fetch) {
    var timer = null;
    var inFlight = 0;
    search.addEventListener('input', function () {
      clearTimeout(timer);
      timer = setTimeout(function () {
        var q = search.value.trim();
        if (q.length < 2) { showResults([]); return; }
        var mine = ++inFlight;
        var not = children.map(function (c) { return '&not=' + c.pk; }).join('');
        get(searchUrl + '?q=' + encodeURIComponent(q) + not).then(function (data) {
          if (mine === inFlight) showResults(data.results || []);
        }).catch(function () {});
      }, 220);
    });
    // Enter picks the only match rather than reloading the page.
    searchForm.addEventListener('submit', function (event) {
      var rows = results.querySelectorAll('button.list-row');
      if (rows.length === 1) { event.preventDefault(); rows[0].click(); }
    });
  }

  if (another) {
    another.addEventListener('click', function () {
      searchBox.hidden = false;
      if (search) search.focus();
    });
  }

  form.addEventListener('input', refresh);
  form.addEventListener('change', function (event) {
    if (event.target === file && dropText && file.files && file.files.length) {
      dropText.textContent = file.files[0].name;
    }
    refresh();
  });
  form.addEventListener('submit', function (event) {
    if (!children.length) {
      event.preventDefault();
      searchBox.hidden = false;
      if (search) search.focus();
    }
  });

  // Without a child picked yet, the search is the first thing to type in.
  if (!children.length && search && !search.value) search.focus();
  if (children.length === 1 && window.fetch) {
    get(childUrl + '?student=' + children[0].pk + '&chosen=' + children[0].pk).then(function (data) {
      siblings = data.siblings || [];
      drawSiblings();
    }).catch(function () {});
  }
  drawCards();
})();
