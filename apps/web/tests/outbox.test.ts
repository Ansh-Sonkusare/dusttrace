import { describe, expect, it } from "vitest";
import { answer, newId, outbox, toForm, type Sent, type Waiting } from "../lib/outbox";

const item = (client_id: string, at: string, photo: ArrayBuffer | null = null): Waiting =>
  ({ client_id, site_id: "C", site_name: "Site C", outcome: "violation", note: "dry cutting", at, photo });

// An in-memory stand-in for the phone's IndexedDB store.
function memory(items: Waiting[]) {
  const kept = new Map(items.map((w) => [w.client_id, w]));
  return { kept, all: async () => [...kept.values()], remove: async (id: string) => { kept.delete(id); },
    put: async (w: Waiting) => { kept.set(w.client_id, w); } };
}

describe("outcome ids", () => {
  it("are random version-4 UUIDs", () => {
    const a = newId(), b = newId();
    expect(a).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
    expect(a).not.toBe(b);
  });
});

describe("what the phone sends", () => {
  it("carries the id, site, outcome, note, the time of the tap and the photo as a JPEG", async () => {
    const jpeg = new Uint8Array([0xff, 0xd8, 0xff, 0xd9]).buffer;
    const f = toForm(item("id-1", "2026-12-06T05:30:00.000Z", jpeg));
    expect([f.get("client_id"), f.get("site_id"), f.get("outcome"), f.get("note"), f.get("at")])
      .toEqual(["id-1", "C", "violation", "dry cutting", "2026-12-06T05:30:00.000Z"]);
    const photo = f.get("photo") as File;
    expect(photo.type).toBe("image/jpeg");
    expect(new Uint8Array(await photo.arrayBuffer())).toEqual(new Uint8Array(jpeg));
    expect(toForm(item("id-2", "2026-12-06T05:30:00.000Z")).has("photo")).toBe(false);
  });
});

describe("the server's answer", () => {
  it("counts as sent when stored or already stored, refused when the outcome can never be accepted, else retried", () => {
    expect(answer(201)).toBe("sent");
    expect(answer(200)).toBe("sent");
    expect(answer(400, "Pick a site.")).toEqual({ refused: "Pick a site." });
    expect(answer(413)).toEqual({ refused: "The photo is too large." });
    for (const status of [401, 408, 429, 500, 502, 503]) expect(answer(status)).toBe("retry");
  });
});

describe("sending what waits on the phone", () => {
  it("sends each outcome once, oldest first, and removes it once the server has it", async () => {
    const store = memory([item("b", "2026-12-06T05:40:00Z"), item("a", "2026-12-06T05:30:00Z")]);
    const sent: string[] = [];
    const flush = outbox(store, async (w) => { sent.push(w.client_id); return "sent"; });
    expect(await flush()).toEqual({ sent: 2, refused: [], waiting: 0 });
    expect(sent).toEqual(["a", "b"]);
    expect(await flush()).toEqual({ sent: 0, refused: [], waiting: 0 });
    expect(sent).toEqual(["a", "b"]);
  });

  it("never sends an outcome twice when the page asks to send again while a send is under way", async () => {
    const store = memory([item("a", "2026-12-06T05:30:00Z"), item("b", "2026-12-06T05:40:00Z")]);
    const sent: string[] = [];
    let release!: () => void;
    const gate = new Promise<void>((ok) => { release = ok; });
    const flush = outbox(store, async (w) => { sent.push(w.client_id); await gate; return "sent"; });
    const first = flush(), second = flush(), third = flush();   // e.g. the "online" event, a tap and the timer at once
    release();
    await Promise.all([first, second, third]);
    expect(sent).toEqual(["a", "b"]);
    expect(store.kept.size).toBe(0);
  });

  it("picks up an outcome logged while a send was under way", async () => {
    const store = memory([item("a", "2026-12-06T05:30:00Z")]);
    const sent: string[] = [];
    let release!: () => void;
    const gate = new Promise<void>((ok) => { release = ok; });
    const flush = outbox(store, async (w) => { sent.push(w.client_id); await gate; return "sent"; });
    const first = flush();
    store.kept.set("b", item("b", "2026-12-06T05:40:00Z"));
    const second = flush();
    release();
    await Promise.all([first, second]);
    expect(sent).toEqual(["a", "b"]);
    expect(store.kept.size).toBe(0);
  });

  it("keeps everything when there is no connection, and sends it on the next try", async () => {
    const store = memory([item("a", "2026-12-06T05:30:00Z"), item("b", "2026-12-06T05:40:00Z")]);
    let online = false;
    const tries: string[] = [];
    const send = async (w: Waiting): Promise<Sent> => {
      tries.push(w.client_id);
      if (!online) throw new TypeError("Failed to fetch");
      return "sent";
    };
    const flush = outbox(store, send);
    expect(await flush()).toEqual({ sent: 0, refused: [], waiting: 2 });
    expect(tries).toEqual(["a"]);                       // stops at the first failure rather than hammering
    online = true;
    expect(await flush()).toEqual({ sent: 2, refused: [], waiting: 0 });
    expect(tries).toEqual(["a", "a", "b"]);
  });

  it("keeps an outcome the server refuses on the phone, marked with the reason, never resends it, and goes on with the rest", async () => {
    const store = memory([item("a", "2026-12-06T05:30:00Z"), item("b", "2026-12-06T05:40:00Z")]);
    const sent: string[] = [];
    const flush = outbox(store, async (w) => { sent.push(w.client_id); return w.client_id === "a" ? { refused: "Pick a site." } : "sent"; });
    const r = await flush();
    expect(r.sent).toBe(1);
    expect(r.waiting).toBe(0);
    expect(r.refused.map((x) => [x.waiting.client_id, x.message])).toEqual([["a", "Pick a site."]]);
    expect([...store.kept.values()].map((w) => [w.client_id, w.refused])).toEqual([["a", "Pick a site."]]);
    expect(await flush()).toEqual({ sent: 0, refused: [], waiting: 0 });
    expect(sent).toEqual(["a", "b"]);
  });
});
