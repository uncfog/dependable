/* SchoolCord offline store: a small wrapper round IndexedDB.
 *
 * Used by signed-in pages, the offline workspace (/office/) and the service
 * worker (through importScripts), so it touches neither `window` nor the DOM.
 *
 * Stores
 *   meta     key -> value: "session" (who this copy belongs to, PIN hash, last
 *            time online), "device" (a random id for this browser), "counter"
 *            (the last provisional receipt number).
 *   data     key -> value: "snapshot" (the school as the server last sent it).
 *   queue    the write queue, one record per action, keyPath "id" (a UUID).
 *
 * Nothing personal or financial goes in localStorage or in a URL: only here.
 */
(function (root) {
  'use strict';

  var NAME = 'schoolcord-offline';
  var VERSION = 1;
  var opening = null;

  function promisify(request) {
    return new Promise(function (resolve, reject) {
      request.onsuccess = function () { resolve(request.result); };
      request.onerror = function () { reject(request.error); };
    });
  }

  function open() {
    if (opening) return opening;
    opening = new Promise(function (resolve, reject) {
      if (!root.indexedDB) { reject(new Error('IndexedDB is not available')); return; }
      var request = root.indexedDB.open(NAME, VERSION);
      request.onupgradeneeded = function () {
        var db = request.result;
        if (!db.objectStoreNames.contains('meta')) db.createObjectStore('meta');
        if (!db.objectStoreNames.contains('data')) db.createObjectStore('data');
        if (!db.objectStoreNames.contains('queue')) {
          var queue = db.createObjectStore('queue', { keyPath: 'id' });
          queue.createIndex('seq', 'seq');
        }
      };
      request.onsuccess = function () {
        var db = request.result;
        // Another tab upgrading the store: step aside so it can.
        db.onversionchange = function () { db.close(); opening = null; };
        resolve(db);
      };
      request.onerror = function () { opening = null; reject(request.error); };
    });
    return opening;
  }

  function run(storeNames, mode, work) {
    return open().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction(storeNames, mode);
        var out;
        Promise.resolve(work(tx)).then(function (value) { out = value; }, reject);
        tx.oncomplete = function () { resolve(out); };
        tx.onerror = function () { reject(tx.error); };
        tx.onabort = function () { reject(tx.error || new Error('aborted')); };
      });
    });
  }

  var DB = {
    open: open,

    get: function (store, key) {
      return run([store], 'readonly', function (tx) { return promisify(tx.objectStore(store).get(key)); });
    },

    set: function (store, key, value) {
      return run([store], 'readwrite', function (tx) {
        var target = tx.objectStore(store);
        return promisify(target.keyPath ? target.put(value) : target.put(value, key));
      });
    },

    del: function (store, key) {
      return run([store], 'readwrite', function (tx) { return promisify(tx.objectStore(store).delete(key)); });
    },

    /** Every queued action, oldest first. */
    queue: function () {
      return run(['queue'], 'readonly', function (tx) {
        return promisify(tx.objectStore('queue').index('seq').getAll());
      });
    },

    /** Add an action to the queue with the next sequence number. */
    enqueue: function (item) {
      return run(['queue', 'meta'], 'readwrite', function (tx) {
        var meta = tx.objectStore('meta');
        return promisify(meta.get('seq')).then(function (seq) {
          item.seq = (seq || 0) + 1;
          meta.put(item.seq, 'seq');
          return promisify(tx.objectStore('queue').put(item)).then(function () { return item; });
        });
      });
    },

    /** Change one queued action in place. */
    update: function (id, change) {
      return run(['queue'], 'readwrite', function (tx) {
        var queue = tx.objectStore('queue');
        return promisify(queue.get(id)).then(function (item) {
          if (!item) return null;
          Object.assign(item, typeof change === 'function' ? change(item) || {} : change);
          return promisify(queue.put(item)).then(function () { return item; });
        });
      });
    },

    /** The next provisional receipt number, T-0001 upward, per device. */
    nextProvisional: function () {
      return run(['meta'], 'readwrite', function (tx) {
        var meta = tx.objectStore('meta');
        return promisify(meta.get('counter')).then(function (n) {
          n = (n || 0) + 1;
          meta.put(n, 'counter');
          return 'T-' + String(n).padStart(4, '0');
        });
      });
    },

    /** This browser's id: not personal, and kept when everything else is wiped. */
    device: function () {
      return DB.get('meta', 'device').then(function (id) {
        if (id) return id;
        id = DB.uuid();
        return DB.set('meta', 'device', id).then(function () { return id; });
      });
    },

    /** Forget the school: the copy, the queue, the session and the PIN. */
    wipe: function () {
      return run(['meta', 'data', 'queue'], 'readwrite', function (tx) {
        var meta = tx.objectStore('meta');
        return promisify(meta.get('device')).then(function (device) {
          meta.clear();
          if (device) meta.put(device, 'device');
          tx.objectStore('data').clear();
          tx.objectStore('queue').clear();
        });
      });
    },

    uuid: function () {
      if (root.crypto && root.crypto.randomUUID) return root.crypto.randomUUID();
      var bytes = new Uint8Array(16);
      root.crypto.getRandomValues(bytes);
      bytes[6] = (bytes[6] & 0x0f) | 0x40;
      bytes[8] = (bytes[8] & 0x3f) | 0x80;
      var hex = Array.prototype.map.call(bytes, function (b) { return ('0' + b.toString(16)).slice(-2); }).join('');
      return hex.slice(0, 8) + '-' + hex.slice(8, 12) + '-' + hex.slice(12, 16) + '-' + hex.slice(16, 20) + '-' + hex.slice(20);
    },

    /** Statuses an action moves through. */
    WAITING: 'waiting', SYNCING: 'syncing', SYNCED: 'synced', FAILED: 'failed',
  };

  root.SCDB = DB;
})(typeof self !== 'undefined' ? self : this);
