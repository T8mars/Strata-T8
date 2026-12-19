// serve/web/chatstore.js - the saved chats, kept in this browser (IndexedDB, database "strata", store "chats", one record per
// chat). Ported from PR #1787 by Scotty-Hudson. A chat can be several megabytes and localStorage holds about 5 MB for the whole
// page, so the chats live here and only small keys (which chat is open, the settings) stay in localStorage. Nothing goes to the
// server: the server has no endpoint for chats and never sees a title.
//
// Where the browser will not keep it (a private window, a blocked or full store) the list lives in memory for the visit, and
// onProblem(kind) tells the page once: "memory" (no store), "quota" (full), "failed" (a write the browser refused).
"use strict";
(function (root) {
  function createChatStore({indexedDB: idb, onProblem = () => {}} = {}) {
    let db = null, told = false, starting = null, stale = false;
    const problem = (kind) => { if (!told) { told = true; onProblem(kind); } };

    function open() {
      return new Promise((resolve) => {
        let r;
        // Even reading window.indexedDB can throw in a restricted browser.
        try { r = (idb === undefined ? root.indexedDB : idb).open("strata", 1); }
        catch { resolve(null); return; }
        let blocked = false;
        r.onupgradeneeded = () => {
          const d = r.result;
          if (!d.objectStoreNames.contains("chats")) d.createObjectStore("chats", {keyPath: "id"});
        };
        // a database already at version 1 does not run onupgradeneeded, so the store may not be there
        r.onsuccess = () => {
          if (blocked || !r.result.objectStoreNames.contains("chats")) {
            r.result.close?.();
            resolve(null);
          } else resolve(r.result);
        };
        r.onerror = () => resolve(null);
        r.onblocked = () => { blocked = true; resolve(null); };          // another tab holds an older version of the database
      });
    }
    // true when the store is there; false: memory only (and the page has been told)
    async function start() {
      // Share one handle across list toggles. Once unavailable, keep this
      // visit's list in memory rather than replacing it with a stale snapshot.
      if (!starting) starting = open().then((handle) => {
        db = handle;
        if (!db) problem("memory");
        else db.onversionchange = db.onclose = () => offline("memory");
      });
      await starting;
      return !!db;
    }
    function offline(kind) {
      const handle = db;
      db = null;
      handle?.close?.();
      problem(kind);
    }
    function all() {
      return new Promise((resolve) => {
        if (!db) { resolve([]); return; }
        // the result is on the request, not on the store: reading it at oncomplete gives nothing
        const fail = () => { offline("failed"); resolve([]); };
        try {
          const req = db.transaction("chats", "readonly").objectStore("chats").getAll();
          req.onsuccess = () => resolve(req.result || []);
          req.onerror = req.transaction.onabort = fail;
        } catch { fail(); } // closed between startup and the read
      });
    }
    // a request that fails because the storage is full aborts the transaction, so it fires abort rather than error
    function write(change) {
      if (!db) return;
      const fail = (error) => {
        // Keep the current in-memory list, but still allow deletes to free space.
        stale = true;
        problem(error?.name === "QuotaExceededError" ? "quota" : "failed");
      };
      try {
        const t = db.transaction("chats", "readwrite");
        t.onerror = t.onabort = () => fail(t.error);
        change(t.objectStore("chats"), fail);
      } catch (error) { fail(error); }
    }
    const put = (chat) => write((store) => store.put(chat));
    // Read and change the title in one transaction. A different tab may have
    // appended turns or removed this chat since the sidebar was rendered.
    const rename = (id, title) => write((store, fail) => {
      const request = store.get(id);
      request.onsuccess = () => {
        const latest = request.result;
        if (!latest) return;
        try { store.put({...latest, title}); } catch (error) { fail(error); }
      };
    });
    const remove = (id) => write((store) => store.delete(id));
    return {start, all, put, rename, remove, get usable() { return !!db && !stale; }};
  }
  const api = {createChatStore};
  root.StrataChatStore = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
