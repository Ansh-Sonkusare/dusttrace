import { describe, expect, it } from "vitest";
import { alertDelivery } from "../lib/alertChannels";

describe("where alerts went (issue #92)", () => {
  it("says logged, not sent, when no channel sent anything", () => {
    expect(alertDelivery([])).toEqual({ meta: "Logged, not sent", ntfyTopic: null });
  });
  it("names the channels and offers the ntfy topic to subscribe to", () => {
    expect(alertDelivery(["ntfy:dt-kx9", "telegram"])).toEqual({ meta: "Sent to phones via ntfy and Telegram", ntfyTopic: "dt-kx9" });
    expect(alertDelivery(["telegram"])).toEqual({ meta: "Sent to phones via Telegram", ntfyTopic: null });
  });
});
