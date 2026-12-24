// The Mini App's front door on Cloudflare. The page is served from here
// (public/); of everything else only requests signed by Telegram for this
// bot go on to the bot at home, through the tunnel behind this hostname.
// Scanners never reach it.
//
// No secret here: Telegram signs with a key whose public half it publishes
// (signed.js).
// Whether a person is invited is for the bot to say; it checks the rest again.

import { signed } from "./signed.js";

const MAX_BODY = 64 * 1024;

const reply = (status) => new Response(null, { status, headers: { "Cache-Control": "no-store" } });

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname !== "/api/profile" || url.search) return reply(404);
    if (request.method !== "GET" && request.method !== "PATCH") return reply(405);
    const auth = request.headers.get("Authorization") ?? "";
    if (!auth.startsWith("tma ")) return reply(401);
    if (!(await signed(auth.slice(4), env.BOT_ID, Date.now() / 1000))) return reply(401);
    let body;
    if (request.method === "PATCH") {
      if (Number(request.headers.get("Content-Length") ?? MAX_BODY + 1) > MAX_BODY) return reply(413);
      body = await request.arrayBuffer();
    }
    // A request of our own: nothing else of the visitor's goes on.
    try {
      return await fetch(url.origin + "/api/profile", {
        method: request.method,
        headers: { Authorization: auth, "Content-Type": "application/json" },
        body,
        redirect: "manual",
      });
    } catch {
      return reply(502);
    }
  },
};
