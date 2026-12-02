// Phone notifications, on by default for everyone signed in.
//
// Loaded on every signed-in page when the site can send Web Push (templates/base.html,
// <meta name="schoolcord-push">). There is no switch and no settings page:
//
// - If this browser already allowed SCHOOLCORD, the device is signed up quietly and
//   the server's copy kept current (once a day is plenty).
// - If it has not been asked, a small sheet offers "Allow". Browsers only show their
//   permission prompt after a tap, and no site can skip that prompt; the sheet is
//   that one tap. "Not now" hides it for a few days.
// - If it was refused, nothing more is asked. The in-app banner (js/ui.js) still works.
// - On an iPhone or iPad, web push only works from the Home Screen app, so outside
//   it the sheet says how to add it instead.
(function () {
  'use strict';

  var meta = document.querySelector('meta[name="schoolcord-push"]');
  if (!meta) return;
  var KEY = meta.getAttribute('content');
  var SUBSCRIBE = meta.getAttribute('data-subscribe-url');
  var CSRF = meta.getAttribute('data-csrf') || '';
  var SYNCED = 'schoolcord:push-synced';
  var LATER = 'schoolcord:push-later';
  var DAY = 24 * 60 * 60 * 1000;

  function stored(name) {
    try { return parseInt(window.localStorage.getItem(name), 10) || 0; } catch (e) { return 0; }
  }
  function store(name, value) {
    try { window.localStorage.setItem(name, String(value)); } catch (e) { /* private mode */ }
  }

  var iphone = /iPhone|iPad|iPod/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  var installed = window.navigator.standalone === true ||
    (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches);
  var supported = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;

  function keyBytes(base64) {
    var padded = (base64 + '===='.slice(base64.length % 4)).replace(/-/g, '+').replace(/_/g, '/');
    var raw = window.atob(padded);
    var bytes = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
    return bytes;
  }

  function send(subscription) {
    return fetch(SUBSCRIBE, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': CSRF },
      body: JSON.stringify(subscription.toJSON())
    }).then(function (response) {
      if (response.ok) store(SYNCED, Date.now());
    });
  }

  // Signs this device up, or renews it. Only called once permission is granted.
  function signUp(registration, force) {
    return registration.pushManager.getSubscription().then(function (existing) {
      if (existing) {
        if (force || Date.now() - stored(SYNCED) > DAY) return send(existing);
        return null;
      }
      return registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: keyBytes(KEY)
      }).then(send);
    });
  }

  // --- The sheet -------------------------------------------------------------
  function sheet(title, text, allowLabel, onAllow) {
    var el = document.createElement('div');
    el.className = 'alerts-sheet';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-labelledby', 'alerts-sheet-title');
    el.setAttribute('data-alerts-sheet', '');
    el.innerHTML =
      '<p class="alerts-sheet-title" id="alerts-sheet-title"></p>' +
      '<p class="alerts-sheet-text"></p>' +
      '<div class="alerts-sheet-actions">' +
      (allowLabel ? '<button type="button" class="alerts-sheet-allow" data-alerts-allow></button>' : '') +
      '<button type="button" class="alerts-sheet-later" data-alerts-later>' +
      (allowLabel ? 'Not now' : 'Got it') + '</button></div>';
    el.querySelector('.alerts-sheet-title').textContent = title;
    el.querySelector('.alerts-sheet-text').textContent = text;
    document.body.appendChild(el);

    function close() {
      el.classList.remove('is-in');
      window.setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 300);
    }
    el.querySelector('[data-alerts-later]').addEventListener('click', function () {
      store(LATER, Date.now());
      close();
    });
    if (allowLabel) {
      var allow = el.querySelector('[data-alerts-allow]');
      allow.textContent = allowLabel;
      allow.addEventListener('click', function () {
        allow.disabled = true;
        onAllow().then(close, close);
      });
    }
    whenClear(function () { el.classList.add('is-in'); });
  }

  // Not over the welcome tour (js/tour.js) or another dialog: wait until they close.
  function whenClear(show) {
    function busy() {
      if (document.body.classList.contains('driver-active')) return true;
      var open = document.querySelectorAll('.tour-popover, .driver-popover, dialog[open], [aria-modal="true"]');
      for (var i = 0; i < open.length; i++) {
        if (open[i].getClientRects().length) return true; // shown, not just in the page
      }
      return false;
    }
    function look() {
      if (busy()) window.setTimeout(look, 1000);
      else show();
    }
    window.setTimeout(look, 1500);
  }

  function resting() {
    return Date.now() - stored(LATER) < 3 * DAY;
  }

  // An iPhone in the browser: push only works from the Home Screen app.
  if (iphone && !installed) {
    if (!resting()) {
      sheet('Get alerts on this iPhone',
        'Add SCHOOLCORD to your Home Screen (tap Share, then Add to Home Screen) and open it from there to get alerts when the app is closed.',
        null, null);
    }
    return;
  }
  if (!supported) return;

  navigator.serviceWorker.ready.then(function (registration) {
    if (Notification.permission === 'granted') {
      signUp(registration, false).catch(function () { /* tried again next page */ });
      return;
    }
    if (Notification.permission !== 'default' || resting()) return;
    sheet('Get alerts on this phone',
      'See payments and other updates as they happen, even when SCHOOLCORD is closed.',
      'Allow alerts',
      function () {
        return Notification.requestPermission().then(function (answer) {
          if (answer === 'granted') return signUp(registration, true);
          return null;
        }).catch(function () {});
      });
  });
})();
