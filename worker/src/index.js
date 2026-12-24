// The Mini App's front door on Cloudflare. Without Telegram's signature for
// this bot one gets an empty page (public/index.html, boot.js) and nothing
// else. With it: the app itself, from here, and /api/profile, from the bot at
// home, through the tunnel behind this hostname. Scanners never reach it.
//
// No secret here: Telegram signs with a key whose public half it publishes
// (signed.js).
// Whether a person is invited is for the bot to say; it checks the rest again.

import { signed } from "./signed.js";

const MAX_BODY = 64 * 1024;
const OPEN = ["/", "/boot.js"]; // the empty page
const APP = ["/app.js", "/style.css"];

const reply = (status) => new Response(null, { status, headers: { "Cache-Control": "no-store" } });

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (OPEN.includes(url.pathname)) {
      return request.method === "GET" || request.method === "HEAD"
        ? env.ASSETS.fetch(new Request(url.origin + url.pathname, { method: request.method })) : reply(405);
    }
    const app = APP.includes(url.pathname);
    if ((!app && url.pathname !== "/api/profile") || url.search) return reply(404);
    if (request.method !== "GET" && (app || request.method !== "PATCH")) return reply(405);
    const auth = request.headers.get("Authorization") ?? "";
    if (!auth.startsWith("tma ")) return reply(401);
    const person = await signed(auth.slice(4), env.BOT_ID, Date.now() / 1000);
    if (!person) return reply(401);
    if (app) {
      const file = await env.ASSETS.fetch(new Request(url));
      const answer = new Response(file.body, file);
      answer.headers.set("Cache-Control", "no-store");
      return answer;
    }
    // Far more than fingers can do; the bot at home has other work.
    if (!(await env.LIMIT.limit({ key: person })).success) return reply(429);
    let body;
    if (request.method === "PATCH") {
      if (Number(request.headers.get("Content-Length") ?? MAX_BODY + 1) > MAX_BODY) return reply(413);
      body = await request.arrayBuffer();
      if (body.byteLength > MAX_BODY) return reply(413);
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
