/* The offline workspace at /office/.
 *
 * Reads the school from this device's store first, then refreshes it from the
 * server when there is a connection. Writes go to the queue as actions, each
 * with its own UUID, and are sent in order by sync.js. Nothing here talks to
 * localStorage, and nothing personal goes into a URL.
 *
 * Screens: the gate (sign in once / set a PIN / unlock / locked out / expired),
 * then Students, Classes, Payments, Reports and Waiting to sync.
 */
(function () {
  'use strict';

  var DB = window.SCDB;
  var Sync = window.SCSync;
  var body = document.body;
  var root = document.getElementById('office');
  var LOGIN = body.getAttribute('data-login-url') + '?next=/office/';
  var LOGO = body.getAttribute('data-logo');
  var PBKDF2_ROUNDS = 150000;
  var OFFLINE_WORDS = "You're offline. You can keep working. Everything will update when you're back online.";

  var state = {
    session: null, snapshot: null, queue: [], tab: 'students', student: null, search: '',
    unlocked: false, provedOnline: false,
  };

  /* ====================================================================== *
   * Small helpers
   * ====================================================================== */

  function h(tag, attrs) {
    var el = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        var value = attrs[key];
        if (value === null || value === undefined || value === false) return;
        if (key === 'class') el.className = value;
        else if (key === 'text') el.textContent = value;
        else if (key.slice(0, 2) === 'on') el.addEventListener(key.slice(2), value);
        else if (value === true) el.setAttribute(key, '');
        else el.setAttribute(key, value);
      });
    }
    for (var i = 2; i < arguments.length; i++) add(el, arguments[i]);
    return el;
  }

  function add(el, child) {
    if (child === null || child === undefined || child === false) return;
    if (Array.isArray(child)) { child.forEach(function (c) { add(el, c); }); return; }
    el.appendChild(typeof child === 'string' || typeof child === 'number' ? document.createTextNode(String(child)) : child);
  }

  function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); return el; }

  function money(value) {
    var n = Number(value || 0);
    return '\u20a6' + n.toLocaleString('en-NG', { minimumFractionDigits: 0, maximumFractionDigits: 2 });
  }

  function when(ms) {
    if (!ms) return 'never';
    var d = new Date(ms);
    return d.toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  }

  function day(iso) {
    if (!iso) return '';
    var d = new Date(iso + 'T12:00:00');
    return d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
  }

  function today() {
    var d = new Date();
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  }

  function labelOf(pairs, value) {
    var hit = (pairs || []).filter(function (p) { return String(p[0]) === String(value); })[0];
    return hit ? hit[1] : value || '';
  }

  function can(kind) { return Boolean(state.snapshot && state.snapshot.can && state.snapshot.can[kind]); }
  function policy() { return (state.session && state.session.policy) || { session_days: 14, lock_minutes: 5, pin_attempts: 5 }; }

  /* ====================================================================== *
   * The PIN: PBKDF2-SHA256 with a random salt, through WebCrypto
   * ====================================================================== */

  function toHex(buffer) {
    return Array.prototype.map.call(new Uint8Array(buffer), function (b) { return ('0' + b.toString(16)).slice(-2); }).join('');
  }

  function fromHex(hex) {
    var out = new Uint8Array(hex.length / 2);
    for (var i = 0; i < out.length; i++) out[i] = parseInt(hex.substr(i * 2, 2), 16);
    return out;
  }

  function hashPin(pin, saltHex, rounds) {
    var subtle = window.crypto && window.crypto.subtle;
    if (!subtle) return Promise.reject(new Error('This browser cannot protect a PIN here (it needs HTTPS).'));
    return subtle.importKey('raw', new TextEncoder().encode(pin), 'PBKDF2', false, ['deriveBits']).then(function (key) {
      return subtle.deriveBits({ name: 'PBKDF2', hash: 'SHA-256', salt: fromHex(saltHex), iterations: rounds }, key, 256);
    }).then(toHex);
  }

  function makePin(pin) {
    var salt = new Uint8Array(16);
    window.crypto.getRandomValues(salt);
    var saltHex = toHex(salt);
    return hashPin(pin, saltHex, PBKDF2_ROUNDS).then(function (hash) {
      return { salt: saltHex, hash: hash, rounds: PBKDF2_ROUNDS, set_at: Date.now() };
    });
  }

  function checkPin(pin) {
    var stored = state.session.pin;
    return hashPin(pin, stored.salt, stored.rounds).then(function (hash) {
      // Same length, compared in full: no early exit.
      var diff = hash.length ^ stored.hash.length;
      for (var i = 0; i < hash.length; i++) diff |= hash.charCodeAt(i) ^ stored.hash.charCodeAt(i);
      return diff === 0;
    });
  }

  function validPin(pin) { return /^[0-9]{4,6}$/.test(pin); }

  function saveSession() { return DB.set('meta', 'session', state.session); }

  /* ====================================================================== *
   * Locking after inactivity
   * ====================================================================== */

  var lastWrite = 0;
  function touch() {
    if (!state.unlocked || !state.session) return;
    var now = Date.now();
    state.session.activity = now;
    if (now - lastWrite > 15000) { lastWrite = now; saveSession(); }
  }

  ['pointerdown', 'keydown', 'touchstart'].forEach(function (name) {
    document.addEventListener(name, touch, { passive: true });
  });

  setInterval(function () {
    if (!state.unlocked || !state.session) return;
    if (Date.now() - (state.session.activity || 0) > policy().lock_minutes * 60000) lock();
  }, 10000);

  function lock() {
    state.unlocked = false;
    // The open form stays as it was underneath; unlocking brings it back.
    var app = document.querySelector('.office-app');
    if (app) app.hidden = true;
    var sheet = document.querySelector('.sheet-backdrop');
    if (sheet) sheet.hidden = true;
    showGate(unlockGate());
  }

  function unlock() {
    state.unlocked = true;
    state.session.activity = Date.now();
    saveSession();
    var gate = document.querySelector('.office-gate-wrap');
    if (gate) gate.remove();
    var app = document.querySelector('.office-app');
    if (app) {
      app.hidden = false;
      var sheet = document.querySelector('.sheet-backdrop');
      if (sheet) sheet.hidden = false;
      render();
    } else {
      build();
    }
  }

  /* ====================================================================== *
   * The gate
   * ====================================================================== */

  function showGate(content) {
    var old = document.querySelector('.office-gate-wrap');
    if (old) old.remove();
    var loading = root.querySelector('.office-gate');
    if (loading && !loading.closest('.office-gate-wrap')) loading.remove();
    root.appendChild(h('div', { class: 'office-gate-wrap' },
      h('div', { class: 'office-gate' },
        h('img', { src: LOGO, alt: '', width: 56, height: 56 }),
        content)));
    var first = root.querySelector('.office-gate-wrap input');
    if (first) first.focus();
  }

  function signInLink(text) {
    if (!navigator.onLine) {
      return h('p', { class: 'office-gate-note' }, 'Connect to the internet to sign in.');
    }
    return h('a', { class: 'office-btn office-btn-primary', href: LOGIN }, text || 'Sign in');
  }

  function setupGate(reason) {
    return [
      h('h1', { class: 'office-gate-title', text: 'Work offline on this device' }),
      h('p', { class: 'office-gate-text', text: reason ||
        'Sign in once on this device while you are online. After that you can keep working with no connection.' }),
      signInLink(),
    ];
  }

  function pinFields(onSubmit, labels) {
    var error = h('p', { class: 'office-error', role: 'alert', hidden: true });
    var inputs = labels.map(function (label, i) {
      return h('label', { class: 'office-field' },
        h('span', { class: 'office-label', text: label }),
        h('input', { type: 'password', inputmode: 'numeric', pattern: '[0-9]*', maxlength: 6, minlength: 4,
                     autocomplete: 'off', class: 'office-input office-pin', name: 'pin' + i, required: true }));
    });
    var form = h('form', { class: 'office-form', novalidate: true, onsubmit: function (event) {
      event.preventDefault();
      var values = inputs.map(function (l) { return l.querySelector('input').value.trim(); });
      error.hidden = true;
      onSubmit(values, function (message) { error.textContent = message; error.hidden = false; });
    } }, inputs, error);
    return form;
  }

  function setPinGate() {
    var form = pinFields(function (values, fail) {
      if (!validPin(values[0])) return fail('Use 4 to 6 digits.');
      if (values[0] !== values[1]) return fail('The two PINs are different. Try again.');
      makePin(values[0]).then(function (pin) {
        state.session.pin = pin;
        state.session.attempts = 0;
        return saveSession();
      }).then(unlock, function (e) { fail(e.message); });
    }, ['New PIN (4 to 6 digits)', 'Type it again']);
    add(form, h('button', { class: 'office-btn office-btn-primary', type: 'submit', text: 'Save PIN' }));
    return [
      h('h1', { class: 'office-gate-title', text: 'Set a PIN for this device' }),
      h('p', { class: 'office-gate-text', text:
        'You will use it to open SchoolCord when there is no connection. It stays on this device only.' }),
      form,
    ];
  }

  function unlockGate() {
    var left = policy().pin_attempts - (state.session.attempts || 0);
    var form = pinFields(function (values, fail) {
      checkPin(values[0]).then(function (ok) {
        if (ok) {
          state.session.attempts = 0;
          return saveSession().then(unlock);
        }
        state.session.attempts = (state.session.attempts || 0) + 1;
        var remaining = policy().pin_attempts - state.session.attempts;
        if (remaining <= 0) {
          state.session.locked = true;
          return saveSession().then(function () { showGate(lockedOutGate()); });
        }
        return saveSession().then(function () {
          fail('That PIN is not right. ' + remaining + (remaining === 1 ? ' try' : ' tries') + ' left.');
          var input = root.querySelector('.office-gate-wrap input');
          input.value = '';
          input.focus();
        });
      }, function (e) { fail(e.message); });
    }, ['PIN']);
    add(form, h('button', { class: 'office-btn office-btn-primary', type: 'submit', text: 'Unlock' }));
    return [
      h('h1', { class: 'office-gate-title', text: state.session.school_name || 'SchoolCord' }),
      h('p', { class: 'office-gate-text', text: 'Enter your PIN, ' + firstName() + '.' }),
      left < policy().pin_attempts ? h('p', { class: 'office-gate-note', text: left + ' tries left.' }) : null,
      form,
      h('p', { class: 'office-gate-note' }, 'Not you? ', signOutButton('Sign out of this device')),
    ];
  }

  function lockedOutGate() {
    return [
      h('h1', { class: 'office-gate-title', text: 'Locked' }),
      h('p', { class: 'office-gate-text', text:
        'Too many wrong PINs. Sign in online to open SchoolCord on this device again. Changes waiting to sync are kept.' }),
      signInLink(),
    ];
  }

  function expiredGate() {
    return unsentCount().then(function (n) {
      return [
        h('h1', { class: 'office-gate-title', text: 'Sign in again' }),
        h('p', { class: 'office-gate-text', text:
          'This device has not been online for more than ' + policy().session_days + ' days, so offline use has stopped. ' +
          'Connect and sign in to carry on.' + (n ? ' Your ' + n + ' unsent ' + (n === 1 ? 'change is' : 'changes are') + ' kept and will be sent.' : '') }),
        signInLink(),
      ];
    });
  }

  function firstName() { return ((state.session && state.session.user_name) || '').split(' ')[0] || 'there'; }

  function unsentCount() {
    return Sync.counts().then(function (c) { return c.unsent; });
  }

  /* ====================================================================== *
   * Signing out of the device
   * ====================================================================== */

  function signOutButton(text) {
    return h('button', { type: 'button', class: 'office-link', text: text, onclick: signOut });
  }

  function signOut() {
    var first = navigator.onLine ? Sync.run({ manual: true }) : Promise.resolve();
    first.then(unsentCount).then(function (n) {
      if (n && !window.confirm(n + (n === 1 ? ' change hasn\u2019t' : ' changes haven\u2019t') +
          ' reached the server yet. Signing out deletes ' + (n === 1 ? 'it' : 'them') +
          ' from this device for good.\n\nSign out anyway?')) return false;
      return DB.wipe().then(function () { return true; });
    }).then(function (done) {
      if (!done) return;
      if (navigator.onLine) {
        // End the server session too, with a fresh form so the CSRF check passes.
        var token = state.session && state.session.csrf;
        var form = h('form', { method: 'post', action: '/accounts/logout/' },
          h('input', { type: 'hidden', name: 'csrfmiddlewaretoken', value: token || '' }));
        document.body.appendChild(form);
        form.submit();
      } else {
        state.session = null;
        state.snapshot = null;
        state.unlocked = false;
        var app = document.querySelector('.office-app');
        if (app) app.remove();
        showGate(setupGate('Signed out. Everything from this device was deleted.'));
      }
    });
  }

  /* ====================================================================== *
   * The school as this device sees it: the server's copy with the queue on top
   * ====================================================================== */

  function counts(item) {
    if (item.status === DB.FAILED) return false;
    if (item.status !== DB.SYNCED) return true;
    // Synced, but the copy here was fetched before: still show it.
    return (item.synced_at || 0) > ((state.snapshot && state.snapshot.fetched_at) || 0);
  }

  function world() {
    var snap = state.snapshot || { students: [], classes: [], payments: [] };
    var classes = snap.classes.map(function (c) { return Object.assign({}, c); });
    var classById = {};
    classes.forEach(function (c) { classById[String(c.id)] = c; });
    var students = snap.students.map(function (s) {
      return Object.assign({}, s, { balance: s.balance ? Object.assign({}, s.balance) : null, pending: 0 });
    });
    var byId = {};
    students.forEach(function (s) { byId[String(s.id)] = s; });
    var payments = [];

    state.queue.forEach(function (item) {
      var d = item.data;
      var live = counts(item);
      var unsent = item.status !== DB.SYNCED;
      if (item.kind === 'add_class' && live) {
        var c = { id: 'local:' + item.id, branch: d.branch, name: d.name, level: Number(d.level),
                  year_in_level: Number(d.year_in_level), stream: d.stream, is_active: d.is_active !== false,
                  display: (d.name + ' ' + (d.stream || '')).trim(), pending: unsent };
        classes.push(c);
        classById[c.id] = c;
      } else if (item.kind === 'edit_class' && live && classById[String(d.id)]) {
        var target = classById[String(d.id)];
        Object.assign(target, d.changes, { pending: unsent });
        target.display = (target.name + ' ' + (target.stream || '')).trim();
      } else if (item.kind === 'add_student' && live) {
        var klass = classById[String(d.school_class)];
        var s = Object.assign({}, d, {
          id: 'local:' + item.id, full_name: [d.first_name, d.other_names, d.last_name].filter(Boolean).join(' '),
          class_name: klass ? klass.display : '', branch: klass ? klass.branch : null, status: 'active',
          balance: null, pending: 0, waiting: unsent,
        });
        students.push(s);
        byId[s.id] = s;
      } else if (item.kind === 'edit_student' && live && byId[String(d.id)]) {
        var st = byId[String(d.id)];
        Object.assign(st, d.changes, { waiting: unsent });
        st.full_name = [st.first_name, st.other_names, st.last_name].filter(Boolean).join(' ');
        if (d.changes.school_class && classById[String(d.changes.school_class)]) {
          st.class_name = classById[String(d.changes.school_class)].display;
        }
      } else if (item.kind === 'record_payment' && live) {
        var who = byId[String(d.student)];
        if (who) {
          who.pending += Number(d.amount);
          if (who.balance) who.balance.owed = String(Math.max(0, Number(who.balance.owed) - Number(d.amount)));
        }
      } else if (item.kind === 'add_adjustment' && live) {
        var target2 = byId[String(d.student)];
        if (target2 && target2.balance) {
          var amount = Number(d.amount) * (d.kind === 'charge' ? 1 : -1);
          target2.balance.owed = String(Math.max(0, Number(target2.balance.owed) + amount));
          target2.waiting = target2.waiting || unsent;
        }
      }
      if (item.kind === 'record_payment' && item.status !== DB.SYNCED) {
        var name = byId[String(d.student)] ? byId[String(d.student)].full_name : d.student_name;
        payments.push({ local: item, receipt_number: item.receipt || item.provisional, student: d.student,
                        student_name: name, amount: d.amount, date_paid: d.date_paid, method: d.method,
                        label: d.label, reference: d.reference, note: d.note });
      }
    });
    // Synced in this session but not yet in the copy: show them with their real number.
    state.queue.forEach(function (item) {
      if (item.kind === 'record_payment' && item.status === DB.SYNCED && counts(item)) {
        var d = item.data;
        payments.push({ local: item, receipt_number: item.receipt, student: d.student,
                        student_name: byId[String(d.student)] ? byId[String(d.student)].full_name : '',
                        amount: d.amount, date_paid: d.date_paid, method: d.method, label: d.label,
                        reference: d.reference, note: d.note });
      }
    });
    payments.reverse();
    payments = payments.concat(snap.payments);
    return { students: students, classes: classes, classById: classById, byId: byId, payments: payments };
  }

  function waitingFor(id) {
    return state.queue.filter(function (item) {
      if (item.status === DB.SYNCED) return false;
      var d = item.data;
      return String(d.student) === String(id) || String(d.id) === String(id) || 'local:' + item.id === String(id);
    });
  }

  function termFor(branch) {
    var terms = (state.snapshot && state.snapshot.terms) || [];
    return terms.filter(function (t) { return String(t.branch) === String(branch); })[0] || null;
  }

  /* ====================================================================== *
   * Queueing a change
   * ====================================================================== */

  function enqueue(kind, data, label, extra) {
    return DB.device().then(function (device) {
      var id = DB.uuid();
      return DB.enqueue(Object.assign({
        id: id, kind: kind, data: data, label: label,
        created_at: new Date().toISOString(), user_id: state.session.user_id, school_id: state.session.school_id,
        device: device, status: DB.WAITING, message: '', attempts: 0,
      }, extra || {}));
    }).then(function (item) {
      return reload().then(function () {
        Sync.announce('changed');
        Sync.schedule();
        if (navigator.onLine) syncNow(false);
        return item;
      });
    });
  }

  function reload() {
    return Promise.all([DB.get('meta', 'session'), DB.get('data', 'snapshot'), DB.queue()]).then(function (got) {
      if (got[0]) state.session = Object.assign(got[0], { activity: Math.max(got[0].activity || 0, state.session ? state.session.activity || 0 : 0) });
      state.snapshot = got[1];
      state.queue = got[2] || [];
    });
  }

  function syncNow(manual) {
    return (window.SCStatus ? window.SCStatus.sync(manual) : Sync.run({ manual: manual })).then(function (outcome) {
      return reload().then(function () {
        render();
        if (manual && outcome && outcome.state === 'error') toast('Could not reach the server. It will try again by itself.');
        if (manual && outcome && outcome.state === 'signed-out') toast('Sign in again to send your changes.');
        return outcome;
      });
    });
  }

  /* ====================================================================== *
   * The app
   * ====================================================================== */

  var app, main, banner, stamp, tabs;

  function build() {
    clear(root);
    app = h('div', { class: 'office-app' });
    var top = h('header', { class: 'office-top' },
      h('img', { class: 'office-logo', src: LOGO, alt: '', width: 32, height: 32 }),
      h('div', { class: 'office-titles' },
        h('div', { class: 'office-school', text: state.session.school_name }),
        h('div', { class: 'office-who', text: state.session.user_name })),
      h('a', { href: '#waiting', class: 'net-badge', 'data-net-badge': true, 'data-state': 'online', onclick: function (e) {
        e.preventDefault(); go('waiting');
      } }, h('span', { class: 'net-dot', 'aria-hidden': 'true' }), h('span', { 'data-net-label': true, text: 'Online' })),
      h('button', { type: 'button', class: 'office-btn office-btn-small', text: 'Sync now', 'data-sync-now': true,
                    onclick: function () { syncNow(true); } }),
      menu());
    banner = h('div', { class: 'office-banner', role: 'status', hidden: true });
    stamp = h('p', { class: 'office-stamp' });
    tabs = h('nav', { class: 'office-tabs', 'aria-label': 'Sections' });
    main = h('main', { class: 'office-main', id: 'office-main' });
    add(app, [top, banner, tabs, stamp, main]);
    root.appendChild(app);
    window.addEventListener('hashchange', fromHash);
    fromHash();
  }

  function menu() {
    var list = h('div', { class: 'office-menu-list', id: 'office-menu-list', hidden: true },
      h('button', { type: 'button', text: 'Lock now', onclick: function () { closeMenu(); lock(); } }),
      h('button', { type: 'button', text: 'Change PIN', onclick: function () { closeMenu(); changePin(); } }),
      h('a', { href: body.getAttribute('data-home-url'), text: 'Open the full app', 'data-needs-network': true }),
      h('button', { type: 'button', text: 'Sign out of this device', onclick: function () { closeMenu(); signOut(); } }));
    var toggle = h('button', { type: 'button', class: 'office-btn office-btn-small', 'aria-label': 'More',
                               'aria-expanded': 'false', 'aria-controls': 'office-menu-list', text: '\u22ef',
                               onclick: function (event) {
                                 event.stopPropagation();
                                 var open = list.hidden;
                                 list.hidden = !open;
                                 toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
                               } });
    document.addEventListener('click', function (event) {
      if (!list.hidden && !list.contains(event.target)) closeMenu();
    });
    return h('div', { class: 'office-menu' }, toggle, list);
  }

  function closeMenu() {
    var list = document.getElementById('office-menu-list');
    if (list) list.hidden = true;
    var toggle = document.querySelector('[aria-controls="office-menu-list"]');
    if (toggle) toggle.setAttribute('aria-expanded', 'false');
  }

  var TABS = [
    ['students', 'Students'], ['classes', 'Classes'], ['payments', 'Payments'],
    ['reports', 'Reports'], ['waiting', 'Waiting to sync'],
  ];

  function fromHash() {
    var name = (window.location.hash || '').replace('#', '');
    state.tab = TABS.some(function (t) { return t[0] === name; }) ? name : state.tab;
    state.student = null;
    render();
  }

  function go(tab) {
    if (window.location.hash !== '#' + tab) window.location.hash = tab;
    else { state.tab = tab; state.student = null; render(); }
  }

  function render() {
    if (!app || !state.unlocked) return;
    var online = navigator.onLine;
    banner.hidden = online && !(state.session && state.session.signed_out);
    clear(banner);
    if (!online) add(banner, OFFLINE_WORDS);
    else if (state.session && state.session.signed_out) {
      add(banner, ['Your sign-in on the server has ended. ',
                   h('a', { href: LOGIN, text: 'Sign in again' }), ' to send your changes.']);
    }
    stamp.textContent = 'Last updated ' + when(state.snapshot && state.snapshot.fetched_at);
    app.querySelectorAll('[data-needs-network]').forEach(function (el) {
      el.setAttribute('aria-disabled', online ? 'false' : 'true');
    });
    var unsent = state.queue.filter(function (i) { return i.status !== DB.SYNCED; }).length;
    clear(tabs);
    TABS.forEach(function (t) {
      var label = t[0] === 'waiting' && unsent ? t[1] + ' (' + unsent + ')' : t[1];
      add(tabs, h('a', { href: '#' + t[0], class: 'office-tab', 'aria-current': state.tab === t[0] && !state.student ? 'page' : null,
                         text: label, onclick: function (event) { event.preventDefault(); go(t[0]); } }));
    });
    clear(main);
    var w = world();
    if (state.student) add(main, studentView(w, state.student));
    else if (state.tab === 'students') add(main, studentsView(w));
    else if (state.tab === 'classes') add(main, classesView(w));
    else if (state.tab === 'payments') add(main, paymentsView(w));
    else if (state.tab === 'reports') add(main, reportsView(w));
    else add(main, waitingView(w));
    if (window.SCStatus) window.SCStatus.paint();
  }

  function waitingTag(item) {
    var status = item ? item.status : DB.WAITING;
    var text = { waiting: 'Waiting to sync', syncing: 'Syncing', synced: 'Synced', failed: 'Not saved' }[status];
    return h('span', { class: 'office-tag office-tag-' + status, text: text });
  }

  function empty(text) { return h('p', { class: 'office-empty', text: text }); }

  /* -- Students ----------------------------------------------------------- */

  function studentsView(w) {
    var search = h('input', { type: 'search', class: 'office-input', placeholder: 'Name, admission number or parent',
                              'aria-label': 'Find a student', value: state.search });
    var list = h('div', { class: 'office-list' });
    function fill() {
      clear(list);
      var q = search.value.trim().toLowerCase();
      state.search = search.value;
      var rows = w.students.filter(function (s) {
        if (!q) return true;
        return [s.full_name, s.admission_number, s.parent_name, s.parent_phone].join(' ').toLowerCase().indexOf(q) !== -1;
      });
      rows.slice(0, 200).forEach(function (s) {
        var waiting = waitingFor(s.id).length;
        add(list, h('button', { type: 'button', class: 'office-row', onclick: function () { state.student = s.id; render(); } },
          h('span', { class: 'office-row-main' },
            h('span', { class: 'office-row-title', text: s.full_name }),
            h('span', { class: 'office-row-meta', text: [s.class_name, s.admission_number].filter(Boolean).join(' \u00b7 ') })),
          h('span', { class: 'office-row-end' },
            s.balance ? h('span', { class: 'office-amount' + (Number(s.balance.owed) > 0 ? ' is-owing' : ''),
                                    text: Number(s.balance.owed) > 0 ? money(s.balance.owed) : 'Paid' }) : null,
            waiting ? waitingTag() : null)));
      });
      if (!rows.length) add(list, empty(q ? 'No student matches that.' : 'No students yet.'));
      if (rows.length > 200) add(list, empty('Showing the first 200. Search to narrow it down.'));
    }
    search.addEventListener('input', fill);
    fill();
    return [
      h('div', { class: 'office-head' },
        h('h2', { class: 'office-h2', text: 'Students' }),
        can('add_student') ? h('button', { type: 'button', class: 'office-btn office-btn-primary', text: 'Add student',
                                           onclick: function () { studentSheet(w, null); } }) : null),
      search, list,
    ];
  }

  function studentView(w, id) {
    var s = w.byId[String(id)];
    if (!s) { state.student = null; return studentsView(w); }
    var local = String(s.id).indexOf('local:') === 0;
    var paid = w.payments.filter(function (p) { return String(p.student) === String(s.id); });
    return [
      h('button', { type: 'button', class: 'office-back', text: '\u2190 Students', onclick: function () { state.student = null; render(); } }),
      h('section', { class: 'office-card' },
        h('h2', { class: 'office-h2', text: s.full_name }),
        h('p', { class: 'office-row-meta', text: [s.class_name, s.admission_number].filter(Boolean).join(' \u00b7 ') }),
        waitingFor(s.id).length ? waitingTag() : null,
        s.parent_name ? h('p', { class: 'office-detail' }, h('span', { text: 'Parent' }), s.parent_name + (s.parent_phone ? ', ' + s.parent_phone : '')) : null),
      s.balance ? h('section', { class: 'office-card office-card-navy' },
        h('div', { class: 'office-label-light', text: 'Owes this term and before' }),
        h('div', { class: 'office-big', text: money(s.balance.owed) }),
        h('div', { class: 'office-row-meta-light', text: 'Expected ' + money(s.balance.expected) + ' \u00b7 Paid ' + money(s.balance.paid) +
                   (s.pending ? ' \u00b7 ' + money(s.pending) + ' waiting to sync' : '') })) :
        (local ? h('p', { class: 'office-note', text: 'The balance shows once this student reaches the server.' }) : null),
      h('div', { class: 'office-actions' },
        can('record_payment') ? h('button', { type: 'button', class: 'office-btn office-btn-primary', text: 'Record payment',
                                              onclick: function () { paymentSheet(w, s); } }) : null,
        can('add_adjustment') ? h('button', { type: 'button', class: 'office-btn', text: 'Discount or note',
                                              onclick: function () { adjustmentSheet(w, s); } }) : null,
        can('edit_student') ? h('button', { type: 'button', class: 'office-btn', text: 'Edit',
                                            onclick: function () { studentSheet(w, s); } }) : null),
      h('h3', { class: 'office-h3', text: 'Payments' }),
      paid.length ? h('div', { class: 'office-list' }, paid.slice(0, 20).map(function (p) { return paymentRow(w, p); }))
        : empty('No payments recorded.'),
    ];
  }

  /* -- Classes ------------------------------------------------------------ */

  function classesView(w) {
    var count = {};
    w.students.forEach(function (s) { if (s.status === 'active') count[String(s.school_class)] = (count[String(s.school_class)] || 0) + 1; });
    var branches = (state.snapshot.branches || []);
    var branchName = {};
    branches.forEach(function (b) { branchName[String(b.id)] = b.name; });
    return [
      h('div', { class: 'office-head' },
        h('h2', { class: 'office-h2', text: 'Classes' }),
        can('add_class') ? h('button', { type: 'button', class: 'office-btn office-btn-primary', text: 'Add class',
                                         onclick: function () { classSheet(w, null); } }) : null),
      w.classes.length ? h('div', { class: 'office-list' }, w.classes.map(function (c) {
        var n = count[String(c.id)] || 0;
        return h(can('edit_class') ? 'button' : 'div', { type: 'button', class: 'office-row',
                 onclick: can('edit_class') ? function () { classSheet(w, c); } : null },
          h('span', { class: 'office-row-main' },
            h('span', { class: 'office-row-title', text: c.display }),
            h('span', { class: 'office-row-meta', text: [branches.length > 1 ? branchName[String(c.branch)] : '',
              n + (n === 1 ? ' student' : ' students'), c.is_active ? '' : 'Not in use'].filter(Boolean).join(' \u00b7 ') })),
          c.pending || waitingFor(c.id).length ? waitingTag() : null);
      })) : empty('No classes yet.'),
    ];
  }

  /* -- Payments and receipts ---------------------------------------------- */

  function paymentRow(w, p) {
    var provisional = p.local && p.local.status !== DB.SYNCED;
    return h('button', { type: 'button', class: 'office-row', onclick: function () { receiptSheet(w, p); } },
      h('span', { class: 'office-row-main' },
        h('span', { class: 'office-row-title', text: p.student_name || '' }),
        h('span', { class: 'office-row-meta', text: [p.receipt_number + (provisional ? ' (provisional)' : ''), day(p.date_paid)].join(' \u00b7 ') })),
      h('span', { class: 'office-row-end' },
        h('span', { class: 'office-amount', text: money(p.amount) }),
        p.local && p.local.status !== DB.SYNCED ? waitingTag(p.local) : null));
  }

  function paymentsView(w) {
    return [
      h('h2', { class: 'office-h2', text: 'Recent payments' }),
      w.payments.length ? h('div', { class: 'office-list' }, w.payments.slice(0, 150).map(function (p) { return paymentRow(w, p); }))
        : empty(can('record_payment') ? 'No payments yet. Open a student to record one.' : 'No payments to show.'),
    ];
  }

  function receiptText(p, school) {
    var provisional = p.local && p.local.status !== DB.SYNCED;
    var lines = [
      school,
      provisional ? 'PROVISIONAL RECEIPT ' + p.receipt_number + ' (final number given when it syncs)' : 'Receipt ' + p.receipt_number,
      'Student: ' + (p.student_name || ''),
      'Amount: ' + money(p.amount),
      'Paid by: ' + labelOf(state.snapshot.choices.methods, p.method) + (p.reference ? ' (' + p.reference + ')' : ''),
      'Date: ' + day(p.date_paid),
      'For: ' + labelOf(state.snapshot.choices.labels, p.label),
    ];
    return lines.join('\n');
  }

  function receiptCard(p) {
    var provisional = p.local && p.local.status !== DB.SYNCED;
    var failed = p.local && p.local.status === DB.FAILED;
    return h('div', { class: 'office-receipt' },
      h('div', { class: 'office-receipt-school', text: state.session.school_name }),
      h('div', { class: 'office-receipt-kind', text: provisional ? 'Provisional receipt' : 'Receipt' }),
      h('div', { class: 'office-receipt-number', text: p.receipt_number }),
      provisional ? h('p', { class: 'office-receipt-flag', text: failed
        ? 'Not saved on the server: ' + (p.local.message || '') : 'Waiting to sync. The final receipt number is given when this reaches the server.' }) : null,
      h('dl', { class: 'office-receipt-lines' },
        h('dt', { text: 'Student' }), h('dd', { text: p.student_name || '' }),
        h('dt', { text: 'Amount' }), h('dd', { class: 'office-amount', text: money(p.amount) }),
        h('dt', { text: 'Paid by' }), h('dd', { text: labelOf(state.snapshot.choices.methods, p.method) + (p.reference ? ' \u00b7 ' + p.reference : '') }),
        h('dt', { text: 'Date' }), h('dd', { text: day(p.date_paid) }),
        h('dt', { text: 'For' }), h('dd', { text: labelOf(state.snapshot.choices.labels, p.label) }),
        p.note ? h('dt', { text: 'Note' }) : null, p.note ? h('dd', { text: p.note }) : null));
  }

  function receiptSheet(w, p) {
    var card = receiptCard(p);
    sheet(p.local && p.local.status !== DB.SYNCED ? 'Provisional receipt' : 'Receipt', [
      card,
      h('div', { class: 'office-actions' },
        h('button', { type: 'button', class: 'office-btn office-btn-primary', text: 'Print', 'data-print': true, onclick: function () {
          var area = clear(document.getElementById('print-area'));
          area.appendChild(receiptCard(p));
          window.print();
        } }),
        h('button', { type: 'button', class: 'office-btn', text: 'Share', onclick: function () {
          var text = receiptText(p, state.session.school_name);
          if (navigator.share) navigator.share({ title: 'Receipt ' + p.receipt_number, text: text }).catch(function () {});
          else if (navigator.clipboard) navigator.clipboard.writeText(text).then(function () { toast('Receipt copied.'); });
        } })),
    ]);
  }

  /* -- Reports ------------------------------------------------------------ */

  function reportsView(w) {
    var report = state.snapshot.report;
    if (!report) return [h('h2', { class: 'office-h2', text: 'Reports' }), empty('Your role has no fee reports.')];
    var waiting = state.queue.filter(function (i) { return i.kind === 'record_payment' && counts(i); })
      .reduce(function (sum, i) { return sum + Number(i.data.amount); }, 0);
    return [
      h('h2', { class: 'office-h2', text: 'Fees by class, this term' }),
      h('section', { class: 'office-card office-card-navy' },
        h('div', { class: 'office-label-light', text: 'Collected' }),
        h('div', { class: 'office-big', text: money(report.collected) }),
        h('div', { class: 'office-row-meta-light', text: 'of ' + money(report.expected) + ' expected \u00b7 ' + report.percent + '%' }),
        h('div', { class: 'office-bar office-bar-light' }, h('span', { style: 'width:' + Math.min(100, report.percent) + '%' }))),
      waiting ? h('p', { class: 'office-note', text: money(waiting) + ' recorded on this device is waiting to sync and is not in these totals yet.' }) : null,
      h('div', { class: 'office-list' }, report.rows.map(function (r) {
        return h('div', { class: 'office-row' },
          h('span', { class: 'office-row-main' },
            h('span', { class: 'office-row-title', text: r.label + (r.sublabel ? ' \u00b7 ' + r.sublabel : '') }),
            h('span', { class: 'office-row-meta', text: money(r.collected) + ' of ' + money(r.expected) + ' \u00b7 ' + r.owing + ' owing' }),
            h('span', { class: 'office-bar' }, h('span', { style: 'width:' + Math.min(100, r.percent) + '%' }))),
          h('span', { class: 'office-amount', text: r.percent + '%' }));
      })),
    ];
  }

  /* -- Waiting to sync ---------------------------------------------------- */

  function retry(item) {
    DB.update(item.id, function (current) {
      return { status: DB.WAITING, message: '', data: Object.assign({}, current.data, current.retry || {}) };
    }).then(function () { return syncNow(true); });
  }

  function fixable(item) { return item.kind === 'add_student' || item.kind === 'add_class'; }

  /** Open a refused new student or class with what was typed, to correct and send again. */
  function fix(item) {
    var w = world();
    var draft = Object.assign({}, item.data);
    if (item.kind === 'add_student') studentSheet(w, null, Object.assign({ draft: draft }, item));
    else classSheet(w, null, Object.assign({ draft: draft }, item));
  }

  function waitingView() {
    var unsent = state.queue.filter(function (i) { return i.status !== DB.SYNCED; });
    var recent = state.queue.filter(function (i) { return i.status === DB.SYNCED && Date.now() - (i.synced_at || 0) < 86400000; }).reverse();
    function row(item) {
      return h('div', { class: 'office-row office-row-static' },
        h('span', { class: 'office-row-main' },
          h('span', { class: 'office-row-title', text: item.label }),
          h('span', { class: 'office-row-meta', text: when(Date.parse(item.created_at)) +
            (item.receipt ? ' \u00b7 ' + item.receipt : item.provisional ? ' \u00b7 ' + item.provisional : '') }),
          item.message ? h('span', { class: item.status === DB.FAILED ? 'office-error' : 'office-row-meta', text: item.message }) : null),
        h('span', { class: 'office-row-end' }, waitingTag(item),
          item.status === DB.FAILED && fixable(item) ? h('button', { type: 'button', class: 'office-btn office-btn-small',
            text: 'Edit', onclick: function () { fix(item); } }) : null,
          item.status === DB.FAILED ? h('button', { type: 'button', class: 'office-btn office-btn-small', text: 'Retry',
                                                    onclick: function () { retry(item); } }) : null));
    }
    var toCheck = state.snapshot && state.snapshot.conflicts_to_check;
    return [
      toCheck ? h('p', { class: 'office-note' }, toCheck + (toCheck === 1 ? ' offline change needs' : ' offline changes need') +
        ' checking, because someone else changed the same record. ',
        navigator.onLine ? h('a', { href: '/offline/conflicts/', text: 'Check them' }) : 'Open them when you are online.') : null,
      h('div', { class: 'office-head' },
        h('h2', { class: 'office-h2', text: 'Waiting to sync' }),
        h('button', { type: 'button', class: 'office-btn office-btn-primary', text: 'Sync now', onclick: function () { syncNow(true); } })),
      unsent.length ? h('div', { class: 'office-list' }, unsent.map(row))
        : empty('Nothing waiting. Everything on this device has reached the server.'),
      recent.length ? h('h3', { class: 'office-h3', text: 'Sent today' }) : null,
      recent.length ? h('div', { class: 'office-list' }, recent.map(row)) : null,
      h('h3', { class: 'office-h3', text: 'Needs a connection' }),
      h('p', { class: 'office-note', text: 'These go straight to banks, parents or the server, so they wait until you are online.' }),
      h('div', { class: 'office-list' }, [
        'Online payments by parents', 'Matching bank alerts to payments', 'Sending email or SMS',
        'Adding staff or changing roles',
      ].map(function (text) {
        return h('div', { class: 'office-row office-row-static', 'aria-disabled': 'true' },
          h('span', { class: 'office-row-main' }, h('span', { class: 'office-row-title', text: text }),
            h('span', { class: 'office-row-meta', text: navigator.onLine ? 'Open the full app to do this.' : 'Needs a connection. Try again when you are online.' })),
          navigator.onLine ? h('a', { class: 'office-btn office-btn-small', href: body.getAttribute('data-home-url'), text: 'Open' }) : null);
      })),
    ];
  }

  /* ====================================================================== *
   * Sheets and forms
   * ====================================================================== */

  function sheet(title, content) {
    closeSheet();
    var panel = h('div', { class: 'sheet', role: 'dialog', 'aria-modal': 'true', 'aria-label': title },
      h('div', { class: 'sheet-head' },
        h('h2', { class: 'office-h2', text: title }),
        h('button', { type: 'button', class: 'office-btn office-btn-small', text: 'Close', onclick: closeSheet })),
      content);
    var backdrop = h('div', { class: 'sheet-backdrop', onclick: function (e) { if (e.target === backdrop) closeSheet(); } }, panel);
    document.body.appendChild(backdrop);
    var first = panel.querySelector('input, select, textarea');
    if (first) first.focus();
    return panel;
  }

  function closeSheet() {
    var old = document.querySelector('.sheet-backdrop');
    if (old) old.remove();
  }

  function field(label, input, hint) {
    return h('label', { class: 'office-field' }, h('span', { class: 'office-label', text: label }), input,
             hint ? h('span', { class: 'office-hint', text: hint }) : null);
  }

  function input(name, attrs) { return h('input', Object.assign({ class: 'office-input', name: name }, attrs || {})); }

  function select(name, pairs, value, blank) {
    var el = h('select', { class: 'office-input', name: name },
      blank ? h('option', { value: '', text: blank }) : null,
      pairs.map(function (p) { return h('option', { value: String(p[0]), text: p[1] }); }));
    if (value !== undefined && value !== null) el.value = String(value);
    return el;
  }

  function formError() { return h('p', { class: 'office-error', role: 'alert', hidden: true }); }
  function fail(el, text) { el.textContent = text; el.hidden = false; }

  function values(form) {
    var out = {};
    Array.prototype.forEach.call(form.elements, function (el) {
      if (!el.name) return;
      out[el.name] = el.type === 'checkbox' ? el.checked : el.value.trim();
    });
    return out;
  }

  /* -- Record a payment --------------------------------------------------- */

  function paymentSheet(w, s) {
    var choices = state.snapshot.choices;
    var error = formError();
    var method = h('div', { class: 'office-chips', role: 'radiogroup', 'aria-label': 'How they paid' },
      choices.methods.map(function (m) {
        return h('label', { class: 'office-chip' }, h('input', { type: 'radio', name: 'method', value: m[0] }), h('span', { text: m[1] }));
      }));
    var reference = field('Reference', input('reference', { autocomplete: 'off' }), 'The teller, transfer or POS reference.');
    var confirm = h('label', { class: 'office-check' }, h('input', { type: 'checkbox', name: 'confirm' }),
      h('span', { text: 'I have seen this money in the school\u2019s account' }));
    reference.hidden = true;
    confirm.hidden = true;
    var owed = s.balance ? Number(s.balance.owed) : null;
    var form = h('form', { class: 'office-form', novalidate: true },
      h('p', { class: 'office-row-meta', text: s.full_name + (owed !== null ? ' \u00b7 owes ' + money(owed) : '') }),
      field('Amount (\u20a6)', input('amount', { inputmode: 'decimal', autocomplete: 'off', required: true })),
      h('div', { class: 'office-field' }, h('span', { class: 'office-label', text: 'How they paid' }), method),
      reference, confirm,
      field('Date paid', input('date_paid', { type: 'date', value: today(), max: today() })),
      field('What for', select('label', choices.labels, 'school_fees')),
      field('Note (optional)', input('note', { maxlength: 250 })),
      error,
      h('button', { type: 'submit', class: 'office-btn office-btn-primary office-btn-full', text: 'Save payment' }));
    method.addEventListener('change', function () {
      var v = values(form).method;
      reference.hidden = !v || v === 'cash';
      confirm.hidden = !v || v === 'cash';
    });
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      var v = values(form);
      var amount = Number(String(v.amount).replace(/[,\s\u20a6]/g, ''));
      var picked = form.querySelector('input[name="method"]:checked');
      if (!(amount > 0)) return fail(error, 'Enter an amount more than nothing.');
      if (!picked) return fail(error, 'Choose how they paid.');
      if (picked.value !== 'cash' && !v.reference) return fail(error, 'Add the reference for a transfer or POS payment.');
      if (!v.date_paid || v.date_paid > today()) return fail(error, 'The date can\u2019t be in the future.');
      var term = termFor(s.branch);
      var data = {
        student: String(s.id), amount: amount.toFixed(2), method: picked.value, reference: picked.value === 'cash' ? '' : v.reference,
        date_paid: v.date_paid, label: v.label, note: v.note, term: term ? String(term.id) : '',
        confirm: picked.value === 'cash' ? true : Boolean(v.confirm), student_name: s.full_name,
      };
      DB.nextProvisional().then(function (number) {
        return enqueue('record_payment', data, 'Payment of ' + money(amount) + ' for ' + s.full_name, { provisional: number });
      }).then(function (item) {
        receiptSheet(w, { local: item, receipt_number: item.provisional, student: data.student, student_name: s.full_name,
                          amount: data.amount, date_paid: data.date_paid, method: data.method, label: data.label,
                          reference: data.reference, note: data.note });
        if (owed !== null && amount > owed) toast('This is more than the balance. The server may refuse it unless the school allows credit.');
      });
    });
    sheet('Record a payment', form);
  }

  /* -- Discount or note --------------------------------------------------- */

  function adjustmentSheet(w, s) {
    var error = formError();
    var term = termFor(s.branch);
    var form = h('form', { class: 'office-form', novalidate: true },
      h('p', { class: 'office-row-meta', text: s.full_name + (term ? ' \u00b7 ' + term.name : '') }),
      field('Kind', select('kind', state.snapshot.choices.adjustments, 'discount')),
      field('Amount (\u20a6)', input('amount', { inputmode: 'decimal', autocomplete: 'off' })),
      field('Reason or note', input('description', { maxlength: 250, required: true })),
      error,
      h('button', { type: 'submit', class: 'office-btn office-btn-primary office-btn-full', text: 'Save' }));
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      var v = values(form);
      var amount = Number(String(v.amount).replace(/[,\s\u20a6]/g, ''));
      if (!(amount > 0)) return fail(error, 'Enter an amount more than nothing.');
      if (!v.description) return fail(error, 'Say why, so the office knows later.');
      enqueue('add_adjustment', { student: String(s.id), kind: v.kind, amount: amount.toFixed(2), description: v.description,
                                  term: term ? String(term.id) : '' },
              labelOf(state.snapshot.choices.adjustments, v.kind) + ' of ' + money(amount) + ' for ' + s.full_name)
        .then(function () { closeSheet(); toast('Saved. Waiting to sync.'); render(); });
    });
    sheet('Discount or note', form);
  }

  /* -- Add or edit a student ---------------------------------------------- */

  var STUDENT_EDITABLE = ['first_name', 'last_name', 'other_names', 'admission_number', 'school_class', 'sex',
                          'date_of_birth', 'parent_name', 'parent_phone', 'parent_email', 'address', 'status'];

  function studentSheet(w, s, failed) {
    var choices = state.snapshot.choices;
    var error = formError();
    var classes = w.classes.filter(function (c) { return c.is_active || (s && String(c.id) === String(s.school_class)); })
      .map(function (c) { return [c.id, c.display]; });
    var v = s || (failed && failed.draft) || {};
    var form = h('form', { class: 'office-form', novalidate: true },
      failed && failed.message ? h('p', { class: 'office-error', text: failed.message }) : null,
      field('First name', input('first_name', { value: v.first_name || '', required: true })),
      field('Last name', input('last_name', { value: v.last_name || '', required: true })),
      field('Other names', input('other_names', { value: v.other_names || '' })),
      field('Admission number', input('admission_number', { value: v.admission_number || '', required: true })),
      field('Class', select('school_class', classes, v.school_class, 'Choose a class')),
      field('Sex', select('sex', choices.sex, v.sex, 'Choose')),
      field('Date of birth', input('date_of_birth', { type: 'date', value: v.date_of_birth || '', max: today() })),
      field('Parent or guardian', input('parent_name', { value: v.parent_name || '' })),
      field('Parent\u2019s phone', input('parent_phone', { type: 'tel', value: v.parent_phone || '' })),
      field('Parent\u2019s email', input('parent_email', { type: 'email', value: v.parent_email || '' })),
      field('Address', input('address', { value: v.address || '' })),
      s ? field('Status', select('status', choices.student_status, v.status)) : null,
      error,
      h('button', { type: 'submit', class: 'office-btn office-btn-primary office-btn-full', text: s ? 'Save changes' : 'Add student' }));
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      var data = values(form);
      if (!data.first_name || !data.last_name) return fail(error, 'Enter the first and last name.');
      if (!data.admission_number) return fail(error, 'Enter the admission number.');
      if (!data.school_class) return fail(error, 'Choose a class.');
      if (!data.sex) return fail(error, 'Choose the sex.');
      var name = [data.first_name, data.last_name].join(' ');
      var job;
      if (failed) {
        job = DB.update(failed.id, { data: data, label: 'New student: ' + name, status: DB.WAITING, message: '' })
          .then(reload).then(function () { return syncNow(true); });
      } else if (!s) {
        job = enqueue('add_student', data, 'New student: ' + name);
      } else {
        var changes = {}, base = {};
        STUDENT_EDITABLE.forEach(function (key) {
          if (key in data && String(data[key]) !== String(s[key] === null || s[key] === undefined ? '' : s[key])) {
            changes[key] = data[key];
            base[key] = s[key] === null || s[key] === undefined ? '' : s[key];
          }
        });
        if (!Object.keys(changes).length) { closeSheet(); return; }
        job = enqueue('edit_student', { id: String(s.id), changes: changes, base: base }, 'Changes to ' + name);
      }
      job.then(function () { closeSheet(); toast('Saved. Waiting to sync.'); render(); });
    });
    sheet(s ? 'Edit student' : 'Add a student', form);
  }

  /* -- Add or edit a class ------------------------------------------------ */

  function classSheet(w, c, failed) {
    var choices = state.snapshot.choices;
    var branches = state.snapshot.branches || [];
    var error = formError();
    var v = c || (failed && Object.assign({ is_active: true }, failed.draft)) || { is_active: true };
    var form = h('form', { class: 'office-form', novalidate: true },
      branches.length > 1 ? field('Campus', select('branch', branches.map(function (b) { return [b.id, b.name]; }), v.branch, 'Choose a campus')) : null,
      field('Name', input('name', { value: v.name || '', required: true, placeholder: 'e.g. JSS 1' })),
      field('Level', select('level', choices.levels, v.level, 'Choose a level')),
      field('Year in that level', input('year_in_level', { type: 'number', min: 1, max: 12, value: v.year_in_level || 1 })),
      field('Stream (optional)', input('stream', { value: v.stream || '', placeholder: 'e.g. A' })),
      h('label', { class: 'office-check' }, h('input', { type: 'checkbox', name: 'is_active', checked: v.is_active !== false }),
        h('span', { text: 'In use' })),
      error,
      h('button', { type: 'submit', class: 'office-btn office-btn-primary office-btn-full', text: c ? 'Save changes' : 'Add class' }));
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      var data = values(form);
      if (!data.name) return fail(error, 'Give the class a name.');
      if (!data.level) return fail(error, 'Choose a level.');
      if (branches.length > 1 && !data.branch) return fail(error, 'Choose a campus.');
      var label = (data.name + ' ' + (data.stream || '')).trim();
      var job;
      if (failed) {
        job = DB.update(failed.id, { data: data, label: 'New class: ' + label, status: DB.WAITING, message: '' })
          .then(reload).then(function () { return syncNow(true); });
      } else if (!c) {
        job = enqueue('add_class', data, 'New class: ' + label);
      } else {
        var changes = {}, base = {};
        ['branch', 'name', 'level', 'year_in_level', 'stream', 'is_active'].forEach(function (key) {
          if (!(key in data)) return;
          var before = c[key] === null || c[key] === undefined ? '' : c[key];
          if (typeof before === 'boolean' ? before !== data[key] : String(before) !== String(data[key])) {
            changes[key] = data[key];
            base[key] = before;
          }
        });
        if (!Object.keys(changes).length) { closeSheet(); return; }
        job = enqueue('edit_class', { id: String(c.id), changes: changes, base: base }, 'Changes to ' + label);
      }
      job.then(function () { closeSheet(); toast('Saved. Waiting to sync.'); render(); });
    });
    sheet(c ? 'Edit class' : 'Add a class', form);
  }

  /* -- Change PIN --------------------------------------------------------- */

  function changePin() {
    var form = pinFields(function (v, failWith) {
      checkPin(v[0]).then(function (ok) {
        if (!ok) return failWith('Your current PIN is not right.');
        if (!validPin(v[1])) return failWith('Use 4 to 6 digits for the new PIN.');
        if (v[1] !== v[2]) return failWith('The two new PINs are different.');
        return makePin(v[1]).then(function (pin) {
          state.session.pin = pin;
          return saveSession();
        }).then(function () { closeSheet(); toast('PIN changed.'); });
      });
    }, ['Current PIN', 'New PIN (4 to 6 digits)', 'New PIN again']);
    add(form, h('button', { type: 'submit', class: 'office-btn office-btn-primary office-btn-full', text: 'Change PIN' }));
    sheet('Change PIN', form);
  }

  var toastTimer;
  function toast(text) {
    var el = document.querySelector('.office-toast') || document.body.appendChild(h('div', { class: 'office-toast', role: 'status' }));
    el.textContent = text;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.hidden = true; }, 4000);
  }

  /* ====================================================================== *
   * Start
   * ====================================================================== */

  function decide() {
    var s = state.session;
    if (!s || !state.snapshot) return showGate(setupGate());
    if (Date.now() - (s.last_online || 0) > policy().session_days * 86400000) {
      return expiredGate().then(showGate);
    }
    if (s.locked) return showGate(lockedOutGate());
    if (!s.pin) {
      if (state.provedOnline) return showGate(setPinGate());
      return showGate(setupGate('Set a PIN the next time you are online and signed in, and you can then open SchoolCord here with no connection.'));
    }
    var recent = Date.now() - (s.activity || 0) < policy().lock_minutes * 60000;
    if (state.provedOnline || recent) return unlock();
    return showGate(unlockGate());
  }

  function start() {
    if (!DB || !Sync) return;
    reload().then(function () {
      if (!navigator.onLine) return null;
      return Sync.refresh();
    }).then(function (outcome) {
      if (outcome === 'not-allowed') {
        return DB.wipe().then(function () {
          state.session = null;
          showGate(setupGate('Working offline is for school staff.'));
          return 'stop';
        });
      }
      state.provedOnline = outcome === 'ok' || outcome === 'reset';
      return reload();
    }).then(function (stop) {
      if (stop === 'stop') return;
      decide();
      if (navigator.onLine) syncNow(false);
    }).catch(function (error) {
      showGate([h('h1', { class: 'office-gate-title', text: 'This browser can\u2019t work offline' }),
                h('p', { class: 'office-gate-text', text: String(error && error.message || error) })]);
    });

    window.addEventListener('online', function () {
      Sync.refresh().then(reload).then(function () { return syncNow(false); });
    });
    window.addEventListener('offline', render);
    if (window.BroadcastChannel) {
      new BroadcastChannel('schoolcord-offline').addEventListener('message', function (event) {
        if (event.data && event.data.type === 'reset') { window.location.reload(); return; }
        reload().then(render);
      });
    }
    Sync.schedule();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
