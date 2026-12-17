/* The connection badge, the "Update available" prompt and the sign-out guard.
 *
 * On every signed-in staff page (base.html adds <meta name="schoolcord-offline">)
 * it also keeps this device's copy of the school fresh and sends anything waiting.
 * The offline workspace (/office/) uses the badge and the update prompt too.
 */
(function () {
  'use strict';

  var DB = window.SCDB;
  var Sync = window.SCSync;
  if (!DB || !Sync) return;

  var STALE = 10 * 60 * 1000;
  var syncing = false;

  /* -- the badge ---------------------------------------------------------- */

  function describe(counts) {
    if (syncing || counts.syncing) return { state: 'syncing', label: 'Syncing…' };
    if (counts.failed) return { state: 'problem', label: 'Sync problem' };
    if (!navigator.onLine) {
      return { state: 'offline', label: counts.waiting ? 'Offline (' + counts.waiting + ' waiting)' : 'Offline' };
    }
    if (counts.waiting) return { state: 'waiting', label: counts.waiting + ' waiting' };
    return { state: 'online', label: 'Online' };
  }

  function paint() {
    var badges = document.querySelectorAll('[data-net-badge]');
    if (!badges.length) return Promise.resolve();
    return Sync.counts().then(function (counts) {
      var view = describe(counts);
      Array.prototype.forEach.call(badges, function (badge) {
        badge.hidden = false;
        badge.setAttribute('data-state', view.state);
        var label = badge.querySelector('[data-net-label]');
        if (label) label.textContent = view.label;
        badge.setAttribute('aria-label', 'Connection: ' + view.label);
      });
      return counts;
    }).catch(function () { /* no store: leave the badge hidden */ });
  }

  function sync(manual) {
    syncing = true;
    paint();
    return Sync.run({ manual: Boolean(manual) }).then(function (outcome) {
      syncing = false;
      paint();
      return outcome;
    });
  }

  /* -- a new version ------------------------------------------------------ */

  function watchUpdates() {
    var banner = document.querySelector('[data-update-banner]');
    if (!banner || !('serviceWorker' in navigator)) return;
    var asked = false;
    function offer(reg) {
      if (!reg.waiting || !navigator.serviceWorker.controller) return;
      banner.hidden = false;
      banner.querySelector('[data-update-apply]').onclick = function () {
        // Only now, because the person asked: a reload never interrupts their typing.
        asked = true;
        reg.waiting.postMessage({ type: 'schoolcord:update' });
      };
      banner.querySelector('[data-update-later]').onclick = function () { banner.hidden = true; };
    }
    navigator.serviceWorker.addEventListener('controllerchange', function () {
      if (asked) window.location.reload();
    });
    navigator.serviceWorker.getRegistration().then(function (reg) {
      if (!reg) return;
      offer(reg);
      reg.addEventListener('updatefound', function () {
        var worker = reg.installing;
        if (!worker) return;
        worker.addEventListener('statechange', function () {
          if (worker.state === 'installed') offer(reg);
        });
      });
    });
  }

  /* -- signing out -------------------------------------------------------- */

  function guardSignOut(logoutUrl) {
    var path = new URL(logoutUrl, window.location.href).pathname;
    Array.prototype.forEach.call(document.querySelectorAll('form'), function (form) {
      if (new URL(form.action, window.location.href).pathname !== path) return;
      form.addEventListener('submit', function (event) {
        if (form.dataset.cleared === 'yes') return;
        event.preventDefault();
        var first = navigator.onLine ? sync(true) : Promise.resolve();
        first.then(Sync.counts).then(function (counts) {
          if (counts.unsent) {
            var ok = window.confirm(
              counts.unsent + (counts.unsent === 1 ? ' change hasn\u2019t' : ' changes haven\u2019t') +
              ' reached the server yet. Signing out deletes ' + (counts.unsent === 1 ? 'it' : 'them') +
              ' from this device for good.\n\nSign out anyway?');
            if (!ok) {
              // Staying signed in: undo the button's "working" look from ui.js.
              delete form.dataset.submitting;
              Array.prototype.forEach.call(form.querySelectorAll('.is-loading'), function (b) {
                b.classList.remove('is-loading');
                b.removeAttribute('aria-busy');
                b.removeAttribute('aria-disabled');
              });
              return null;
            }
          }
          return DB.wipe();
        }).then(function (wiped) {
          if (wiped === null) return;
          form.dataset.cleared = 'yes';
          form.submit();
        }, function () {
          form.dataset.cleared = 'yes';
          form.submit();
        });
      });
    });
  }

  /* -- a signed-in page --------------------------------------------------- */

  function initPage(meta) {
    var user = Number(meta.getAttribute('data-user'));
    var school = Number(meta.getAttribute('data-school'));
    guardSignOut(meta.getAttribute('data-logout'));
    DB.get('meta', 'session').then(function (session) {
      // Someone else signed in on this device: their copy must not be seen.
      if (session && (session.user_id !== user || session.school_id !== school)) {
        return DB.wipe().then(function () { return null; });
      }
      return session;
    }).then(function (session) {
      return DB.get('data', 'snapshot').then(function (snapshot) {
        var stale = !session || !snapshot || session.signed_out ||
          Date.now() - (snapshot.fetched_at || 0) > STALE;
        return stale && navigator.onLine ? Sync.refresh() : null;
      });
    }).then(function () {
      return sync(false);
    }).then(function () {
      return Sync.counts();
    }).then(function (counts) {
      if (counts.unsent) Sync.schedule();
    }).catch(function () { paint(); });
  }

  function init() {
    window.addEventListener('online', function () { sync(false); });
    window.addEventListener('offline', paint);
    window.addEventListener('schoolcord-offline', paint);
    if (window.BroadcastChannel) {
      new BroadcastChannel('schoolcord-offline').addEventListener('message', paint);
    }
    watchUpdates();
    var meta = document.querySelector('meta[name="schoolcord-offline"]');
    if (meta) initPage(meta);
    paint();
  }

  window.SCStatus = { paint: paint, sync: sync, describe: describe };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
