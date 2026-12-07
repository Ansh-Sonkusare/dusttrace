// The officer's outbox (PRD F6): an outcome logged on the phone waits on the phone until the server has it, so a
// site with no signal loses nothing. The page keeps the outbox in IndexedDB (lib/outboxDb.ts) and sends it when
// the connection returns. Each outcome carries an id made on the phone and the server stores each id once, so an
// outcome whose reply was lost can be sent again safely. Pure, so it's unit-tested.

import type { Outcome } from "./officer";

export interface Waiting {
  client_id: string;
  site_id: string;
  site_name: string;
  outcome: Outcome;
  note: string;
  at: string;                  // when the officer tapped (ISO, UTC)
  photo: ArrayBuffer | null;   // JPEG, already shrunk on the phone
  refused?: string;            // the server's reason for refusing it: kept on the phone, shown, never resent
}

export interface Store { all(): Promise<Waiting[]>; put(w: Waiting): Promise<void>; remove(id: string): Promise<void> }

export type Sent = "sent" | "retry" | { refused: string };
export interface Flushed { sent: number; refused: { waiting: Waiting; message: string }[]; waiting: number }

// A version-4 UUID. crypto.randomUUID needs a secure context; getRandomValues works on any page.
export function newId(bytes = crypto.getRandomValues(new Uint8Array(16))): string {
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const h = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

export function toForm(w: Waiting): FormData {
  const f = new FormData();
  for (const k of ["client_id", "site_id", "outcome", "note", "at"] as const) f.set(k, w[k]);
  if (w.photo) f.set("photo", new Blob([w.photo], { type: "image/jpeg" }), "photo.jpg");
  return f;
}

// Stored, or stored already: sent. A request the server can never accept: refused, with its reason.
// Anything else (no connection, the password asked again, the server busy or down): try again later.
export function answer(status: number, message?: string): Sent {
  if (status >= 200 && status < 300) return "sent";
  if (status === 413) return { refused: message ?? "The photo is too large." };
  if (status === 400 || status === 404 || status === 422) return { refused: message ?? "The server did not accept this outcome." };
  return "retry";
}

const pending = async (store: Store) => (await store.all()).filter((w) => !w.refused).sort((a, b) => a.at.localeCompare(b.at));

// Sends what waits, oldest first, one at a time; stops at the first failure to connect. A call while a send is
// under way joins it, and the outbox is read again before it ends, so nothing is sent twice or left behind. An
// outcome the server refuses stays on the phone, marked with the reason, until the officer removes it.
export function outbox(store: Store, send: (w: Waiting) => Promise<Sent>): () => Promise<Flushed> {
  let running: Promise<Flushed> | null = null;
  let again = false;

  async function drain(): Promise<Flushed> {
    const out: Flushed = { sent: 0, refused: [], waiting: 0 };
    do {
      again = false;
      for (const w of await pending(store)) {
        const r = await send(w).catch((): Sent => "retry");
        if (r === "retry") return { ...out, waiting: (await pending(store)).length };
        if (r === "sent") {
          await store.remove(w.client_id);
          out.sent++;
        } else {
          await store.put({ ...w, refused: r.refused });
          out.refused.push({ waiting: w, message: r.refused });
        }
      }
    } while (again);
    return { ...out, waiting: (await pending(store)).length };
  }

  return () => {
    if (running) {
      again = true;
      return running;
    }
    running = drain().finally(() => { running = null; });
    return running;
  };
}
