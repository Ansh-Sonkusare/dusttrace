"use client";

import { useState } from "react";
import { answerPhotoRequest } from "@/lib/actions";
import { PHOTO_REPLY, type PhotoReply as Reply } from "@/lib/cases";
import { shrink } from "@/lib/shrink";

// The officer records the site's reply to a photo request: the photo with what it shows, or that none came.
// The photo is shrunk and re-encoded in the browser before upload, as on the residents' report form.
export default function PhotoReply({ id }: { id: number }) {
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function send(form: FormData, reply: Reply) {
    const data = new FormData();
    data.set("id", String(id));
    data.set("reply", reply);
    if (reply !== "not_received") {
      const file = form.get("photo");
      if (!(file instanceof File) || file.size === 0) return setMessage("Attach the photo the site sent first.");
      try {
        data.set("photo", await shrink(file), "photo.jpg");
      } catch {
        return setMessage("That photo could not be read. Please pick another one.");
      }
    }
    setBusy(true);
    setMessage(null);
    const error = await answerPhotoRequest(data).catch(() => "The reply could not be saved. Please try again.");
    setBusy(false);
    if (error) setMessage(error);
  }

  return (
    <form className="reply">
      <label className="small muted">Photo the site sent <input type="file" name="photo" accept="image/*" /></label>
      <div className="decide">
        {(Object.keys(PHOTO_REPLY) as Reply[]).map((r) => (
          <button key={r} className="btn" disabled={busy} formAction={(f) => send(f, r)}>{PHOTO_REPLY[r]}</button>
        ))}
      </div>
      {message && <div className="banner" role="alert" style={{ marginTop: 8 }}>{message}</div>}
    </form>
  );
}
