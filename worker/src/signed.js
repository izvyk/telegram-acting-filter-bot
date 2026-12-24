// Telegram's signature on what it gives a Mini App about who opened it.
// https://core.telegram.org/bots/webapps#validating-data-for-third-party-use

const TELEGRAM_KEY = "e7bf03a2fa4602af4580703d88dda5bb59f32ed8b02a56c187fe7d34caed242d";
const MAX_AGE = 86400; // s, as in web.py
const MAX_INIT_DATA = 4096;

let key;
const publicKey = () =>
  (key ??= crypto.subtle.importKey("raw", Uint8Array.from(TELEGRAM_KEY.match(/../g), (h) => parseInt(h, 16)),
    { name: "Ed25519" }, false, ["verify"]));

// The id of the person it's about, null if it isn't signed.
export async function signed(initData, botId, now) {
  if (!initData || initData.length > MAX_INIT_DATA) return null;
  const fields = [...new URLSearchParams(initData)];
  const get = (name) => fields.find(([k]) => k === name)?.[1];
  const age = now - Number(get("auth_date"));
  if (!(age >= -300 && age <= MAX_AGE)) return null;
  const lines = fields.filter(([k]) => k !== "hash" && k !== "signature").map(([k, v]) => `${k}=${v}`).sort();
  try {
    const signature = Uint8Array.from(atob(get("signature").replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
    const good = await crypto.subtle.verify({ name: "Ed25519" }, await publicKey(), signature,
      new TextEncoder().encode([`${botId}:WebAppData`, ...lines].join("\n")));
    return good ? String(JSON.parse(get("user")).id) : null;
  } catch {
    return null; // no signature or user, or not base64
  }
}
