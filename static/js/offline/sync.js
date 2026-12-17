/* SchoolCord offline sync: sends the write queue, in order, and fetches the
 * school's copy. Shared by pages and the service worker (Background Sync).
 *
 * Every action carries its own UUID, which the server uses as the idempotency
 * key: sending the same action twice (a connection that dropped after the
 * server saved it, two tabs, the worker and a page at once) saves it once.
 *
 * Needs db.js loaded first.
 */
(function (root) {
  'use strict';

  var DB = root.SCDB;
  var SYNC_URL = '/offline/api/sync/';
  var SNAPSHOT_URL = '/offline/api/snapshot/';
  var BATCH = 50;
  var TIMEOUT = 25000;
  var BASE_DELAY = 5000;
  var MAX_DELAY = 5 * 60 * 1000;
  var running = null;
  var channel = root.BroadcastChannel ? new root.BroadcastChannel('schoolcord-offline') : null;

  function announce(type, detail) {
    var message = Object.assign({ type: type }, detail || {});
    if (channel) channel.postMessage(message);
    if (root.dispatchEvent && root.CustomEvent) {
      try { root.dispatchEvent(new root.CustomEvent('schoolcord-offline', { detail: message })); } catch (e) { /* worker */ }
    }
  }

  function withTimeout(url, options) {
    var controller = root.AbortController ? new root.AbortController() : null;
    var timer = controller ? setTimeout(function () { controller.abort(); }, TIMEOUT) : null;
    return fetch(url, Object.assign({ credentials: 'same-origin', cache: 'no-store',
                                      signal: controller && controller.signal }, options))
      .finally(function () { if (timer) clearTimeout(timer); });
  }

  function session() { return DB.get('meta', 'session'); }
  function saveSession(value) { return DB.set('meta', 'session', value); }

  /** Fetch the school's copy for this person. Returns a state string. */
  function refresh() {
    return withTimeout(SNAPSHOT_URL, { headers: { Accept: 'application/json' } }).then(function (response) {
      if (response.status === 401) {
        return session().then(function (s) {
          if (s) { s.signed_out = true; return saveSession(s); }
        }).then(function () { announce('changed'); return 'signed-out'; });
      }
      if (response.status === 403) return 'not-allowed';
      if (!response.ok) return 'error';
      return response.json().then(function (snapshot) { return adopt(snapshot); });
    }, function () { return 'offline'; });
  }

  /** Keep a snapshot the server just sent, wiping the device first if it now
   * belongs to someone else or another school. */
  function adopt(snapshot) {
    return session().then(function (s) {
      var changed = s && (s.user_id !== snapshot.user.id || s.school_id !== snapshot.school.id);
      return (changed ? DB.wipe() : Promise.resolve()).then(function () {
        var now = Date.now();
        var next = Object.assign({}, changed ? {} : s || {}, {
          user_id: snapshot.user.id, school_id: snapshot.school.id,
          user_name: snapshot.user.name, school_name: snapshot.school.name, role: snapshot.user.role,
          policy: snapshot.policy, csrf: snapshot.csrf, last_online: now, signed_out: false,
          // Signing in online is what lifts a lock from too many wrong PINs.
          attempts: 0, locked: false, activity: now,
        });
        delete snapshot.csrf;
        snapshot.fetched_at = now;
        // The copy first, then the session that points at it.
        return DB.set('data', 'snapshot', snapshot).then(function () { return saveSession(next); });
      }).then(function () {
        announce(changed ? 'reset' : 'changed');
        return changed ? 'reset' : 'ok';
      });
    });
  }

  function backoff() { return DB.get('meta', 'backoff').then(function (b) { return b || { attempts: 0, until: 0 }; }); }

  function failLater() {
    return backoff().then(function (b) {
      var attempts = b.attempts + 1;
      var delay = Math.min(BASE_DELAY * Math.pow(2, attempts - 1), MAX_DELAY);
      return DB.set('meta', 'backoff', { attempts: attempts, until: Date.now() + delay }).then(function () { return delay; });
    });
  }

  function send(batch, s, device) {
    var body = JSON.stringify({
      device: device,
      actions: batch.map(function (item) {
        return { id: item.id, kind: item.kind, created_at: item.created_at, data: item.data };
      }),
    });
    return withTimeout(SYNC_URL, {
      method: 'POST', body: body,
      headers: { 'Content-Type': 'application/json', Accept: 'application/json', 'X-CSRFToken': s.csrf || '' },
    });
  }

  function settle(results) {
    var applied = 0;
    return results.reduce(function (chain, answer) {
      return chain.then(function () {
        return DB.update(answer.id, function (item) {
          if (answer.status === 'applied') {
            applied += 1;
            var result = answer.result || {};
            var change = { status: DB.SYNCED, message: answer.message || '', result: result, synced_at: Date.now() };
            if (result.receipt_numbers && result.receipt_numbers.length) change.receipt = result.receipt_numbers.join(', ');
            return change;
          }
          return { status: DB.FAILED, message: answer.message || 'The server refused this change.',
                   retry: (answer.result && answer.result.retry) || {}, failed_at: Date.now() };
        });
      });
    }, Promise.resolve()).then(function () { return applied; });
  }

  function release(items) {
    return Promise.all(items.map(function (item) {
      return DB.update(item.id, function (current) {
        return current.status === DB.SYNCING ? { status: DB.WAITING } : {};
      });
    }));
  }

  function attempt(options) {
    var manual = options && options.manual;
    return Promise.all([session(), backoff(), DB.queue(), DB.device()]).then(function (got) {
      var s = got[0], wait = got[1], queue = got[2], device = got[3];
      if (!s) return { state: 'no-session' };
      var pending = queue.filter(function (item) {
        return item.status === DB.WAITING || item.status === DB.SYNCING;
      });
      if (!pending.length) return { state: 'idle' };
      if (!manual && wait.until > Date.now()) return { state: 'waiting', until: wait.until };
      if (root.navigator && root.navigator.onLine === false) return { state: 'offline' };

      var batches = [];
      for (var i = 0; i < pending.length; i += BATCH) batches.push(pending.slice(i, i + BATCH));
      var applied = 0;
      var triedCsrf = false;

      function next() {
        var batch = batches.shift();
        if (!batch) {
          return DB.set('meta', 'backoff', { attempts: 0, until: 0 }).then(function () {
            return { state: 'done', applied: applied };
          });
        }
        return Promise.all(batch.map(function (item) {
          return DB.update(item.id, { status: DB.SYNCING, attempts: (item.attempts || 0) + 1 });
        })).then(function () {
          announce('changed');
          return send(batch, s, device);
        }).then(function (response) {
          if (response.status === 401) {
            s.signed_out = true;
            return Promise.all([saveSession(s), release(pending)]).then(function () { return { state: 'signed-out' }; });
          }
          if (response.status === 403 && !triedCsrf) {
            // Usually a stale CSRF token: fetch a fresh one and send this batch again.
            triedCsrf = true;
            batches.unshift(batch);
            return release(batch).then(refresh).then(session).then(function (fresh) {
              if (!fresh || fresh.signed_out) return release(pending).then(function () { return { state: 'signed-out' }; });
              s = fresh;
              return next();
            });
          }
          if (!response.ok) throw new Error('HTTP ' + response.status);
          return response.json().then(function (answer) {
            return settle(answer.results || []);
          }).then(function (n) { applied += n; return next(); });
        });
      }

      return next().catch(function () {
        // The connection dropped or the server is unwell. Nothing is lost: the
        // actions go back to waiting, and anything the server did save comes back
        // as a repeat next time.
        return release(pending).then(failLater).then(function (delay) {
          return { state: 'error', retry_in: delay };
        });
      });
    });
  }

  /** Send everything waiting. One run at a time per browser. */
  function run(options) {
    if (running) return running;
    var job = function () {
      return attempt(options).then(function (outcome) {
        if (outcome.state === 'done' && outcome.applied) {
          return refresh().then(function () { return outcome; });
        }
        return outcome;
      });
    };
    var locks = root.navigator && root.navigator.locks;
    running = (locks ? locks.request('schoolcord-sync', job) : job())
      .then(function (outcome) {
        announce('changed', { sync: outcome });
        return outcome;
      }, function (error) {
        announce('changed');
        return { state: 'error', error: String(error) };
      })
      .finally(function () { running = null; });
    announce('changed', { syncing: true });
    return running;
  }

  /** Ask the browser to send the queue when it is next online, even if every
   * SchoolCord tab is closed by then (where Background Sync exists). */
  function schedule() {
    if (!root.navigator || !root.navigator.serviceWorker) return Promise.resolve(false);
    return root.navigator.serviceWorker.ready.then(function (reg) {
      return reg.sync ? reg.sync.register('schoolcord-sync').then(function () { return true; }) : false;
    }).catch(function () { return false; });
  }

  /** Counts for the status badge. */
  function counts() {
    return DB.queue().then(function (queue) {
      var out = { waiting: 0, syncing: 0, failed: 0, synced: 0 };
      queue.forEach(function (item) { out[item.status] = (out[item.status] || 0) + 1; });
      out.unsent = out.waiting + out.syncing + out.failed;
      return out;
    });
  }

  root.SCSync = { run: run, refresh: refresh, adopt: adopt, schedule: schedule, counts: counts,
                  announce: announce, SNAPSHOT_URL: SNAPSHOT_URL, SYNC_URL: SYNC_URL };
})(typeof self !== 'undefined' ? self : this);
