// Starts this repository's Relay workflow and, ten minutes later, the retrieval
// repository's Consumer, because GitHub drops most of its scheduled runs. ADR 0027,
// docs/runbooks/relay-workflow.md. Pasted by hand into Cloudflare's editor: nothing
// deploys it.
//
// Only a Cron Trigger runs it. There is deliberately no `fetch` handler, so no web
// request can start either. No error carries the token or the text of a reply.

const RELAY = "devtools-rag-ingestion/actions/workflows/relay.yml";
const CONSUMER = "devtools-rag-retrieval/actions/workflows/consumer.yml";
// Written exactly as in Cloudflare. Any other cron line starts the relay.
const CONSUMER_CRON = "16,46 * * * *";

export default {
  async scheduled(controller, env) {
    const consumer = controller.cron === CONSUMER_CRON;
    const name = consumer ? "consumer trigger" : "relay trigger";
    const workflow = consumer ? CONSUMER : RELAY;
    const url = `https://api.github.com/repos/1dardo1/${workflow}/dispatches`;

    if (!env.GITHUB_TOKEN) {
      throw new Error(`${name}: the GITHUB_TOKEN secret is missing`);
    }

    let response;
    try {
      response = await fetch(url, {
        method: "POST",
        headers: {
          Accept: "application/vnd.github+json",
          Authorization: `Bearer ${env.GITHUB_TOKEN.trim()}`,
          // GitHub refuses a request without one.
          "User-Agent": "devtools-rag-relay-trigger",
          "X-GitHub-Api-Version": "2026-03-10",
        },
        body: JSON.stringify({ ref: "main" }),
        // Never carry the token to another address.
        redirect: "manual",
        signal: AbortSignal.timeout(20000),
      });
    } catch {
      throw new Error(`${name}: no reply from GitHub`);
    }
    if (!response.ok) {
      throw new Error(`${name}: GitHub answered HTTP ${response.status}`);
    }
    console.log(`${name}: ok`);
  },
};
