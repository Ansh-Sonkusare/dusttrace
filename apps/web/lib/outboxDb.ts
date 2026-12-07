// The officer's outbox on the phone (see lib/outbox.ts): IndexedDB, so outcomes and their photos survive a reload,
// a closed tab or a restart. Browser only.

import type { Store, Waiting } from "./outbox";

const DB = "dusttrace-officer";
const STORE = "outbox";

let opened: Promise<IDBDatabase> | null = null;

function open(): Promise<IDBDatabase> {
  opened ??= new Promise((ok, fail) => {
    const r = indexedDB.open(DB, 1);
    r.onupgradeneeded = () => r.result.createObjectStore(STORE, { keyPath: "client_id" });
    r.onsuccess = () => ok(r.result);
    r.onerror = () => { opened = null; fail(r.error); };
  });
  return opened;
}

// Resolves once the transaction has committed, so an outcome is on disk before the page says it is kept.
async function run<T>(mode: IDBTransactionMode, op: (s: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  const db = await open();
  return new Promise((ok, fail) => {
    const t = db.transaction(STORE, mode);
    const r = op(t.objectStore(STORE));
    t.oncomplete = () => ok(r.result);
    t.onerror = t.onabort = () => fail(t.error ?? r.error);
  });
}

export const phoneOutbox: Store & { add(w: Waiting): Promise<void> } = {
  add: async (w) => { await run("readwrite", (s) => s.add(w)); },
  all: () => run("readonly", (s) => s.getAll() as IDBRequest<Waiting[]>),
  put: async (w) => { await run("readwrite", (s) => s.put(w)); },
  remove: async (id) => { await run("readwrite", (s) => s.delete(id)); },
};
