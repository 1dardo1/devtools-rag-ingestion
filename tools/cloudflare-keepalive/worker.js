// A second keep-alive for the Upstash database, outside GitHub. ADR 0027,
// docs/runbooks/watchdog.md. Pasted by hand into Cloudflare's editor: nothing deploys it.
//
// Only a Cron Trigger runs it. There is deliberately no `fetch` handler, so no web
// request can make it call Redis. No error carries the URL, the token or a reply's text.

// Not the watchdog's key, and never `documents.events`, the stream the services use.
const KEY = "cloudflare:keepalive";

export default {
  async scheduled(controller, env) {
    const url = env.UPSTASH_REDIS_REST_URL;
    const token = env.UPSTASH_REDIS_REST_TOKEN;
    if (!url || !url.startsWith("https://") || !token) {
      throw new Error("keep-alive: a binding is missing or the URL is not https");
    }

    let response;
    let replies;
    try {
      response = await fetch(`${url.replace(/\/+$/, "")}/pipeline`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
        body: JSON.stringify([
          ["SET", KEY, "1", "EX", "60"],
          ["DEL", KEY],
        ]),
        signal: AbortSignal.timeout(20000),
      });
      replies = response.ok ? await response.json() : null;
    } catch {
      throw new Error("keep-alive: no readable reply from Upstash");
    }
    if (!response.ok) {
      throw new Error(`keep-alive: Upstash answered HTTP ${response.status}`);
    }
    // A pipeline answers 200 even when a command in it was refused.
    const done =
      Array.isArray(replies) &&
      replies.length === 2 &&
      replies.every((reply) => reply && !reply.error) &&
      replies[0].result === "OK";
    if (!done) {
      throw new Error("keep-alive: Upstash refused a command");
    }
    console.log("keep-alive: ok");
  },
};
