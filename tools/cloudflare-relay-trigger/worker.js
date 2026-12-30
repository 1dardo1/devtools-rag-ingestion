// Starts the Relay workflow, because GitHub drops most of its scheduled runs. ADR 0027,
// docs/runbooks/relay-workflow.md. Pasted by hand into Cloudflare's editor: nothing
// deploys it.
//
// Only a Cron Trigger runs it. There is deliberately no `fetch` handler, so no web
// request can start the relay. No error carries the token or the text of a reply.

const DISPATCH =
  "https://api.github.com/repos/1dardo1/devtools-rag-ingestion/actions/workflows/relay.yml/dispatches";

export default {
  async scheduled(controller, env) {
    if (!env.GITHUB_TOKEN) {
      throw new Error("relay trigger: the GITHUB_TOKEN secret is missing");
    }

    let response;
    try {
      response = await fetch(DISPATCH, {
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
      throw new Error("relay trigger: no reply from GitHub");
    }
    if (!response.ok) {
      throw new Error(`relay trigger: GitHub answered HTTP ${response.status}`);
    }
    console.log("relay trigger: ok");
  },
};
