// Where the hourly run sent alerts in the last day (issue #92): free channels only, ntfy push and a Telegram bot.
// An ntfy topic is public by design (anyone who knows it can subscribe), so the console shows it to subscribe.
export function alertDelivery(channels: string[]): { meta: string; ntfyTopic: string | null } {
  const ntfy = channels.find((c) => c.startsWith("ntfy:"));
  const names = [ntfy && "ntfy", channels.includes("telegram") && "Telegram"].filter(Boolean) as string[];
  if (names.length === 0) return { meta: "Logged, not sent", ntfyTopic: null };
  return { meta: `Sent to phones via ${names.join(" and ")}`, ntfyTopic: ntfy ? ntfy.slice(5) : null };
}
