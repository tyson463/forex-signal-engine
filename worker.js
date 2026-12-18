const ENGINE_URL = "https://forex-signal-engine-v2.onrender.com";

async function runScan(env) {
  if (!env.OAUTH_START_KEY) {
    return new Response("OAUTH_START_KEY secret is missing", { status: 500 });
  }
  return fetch(`${ENGINE_URL}/ctrader/m1-shadow-scan`, {
    method: "POST",
    headers: { "X-Start-Key": env.OAUTH_START_KEY }
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/scan" && request.method === "POST") {
      if (request.headers.get("Authorization") !== `Bearer ${env.OAUTH_START_KEY}`) {
        return new Response("Unauthorized", { status: 401 });
      }
      const response = await runScan(env);
      return new Response(await response.text(), {
        status: response.status,
        headers: { "Content-Type": "application/json" }
      });
    }
    return new Response("Forex Signal Engine M1 DEMO trigger ready");
  },

  async scheduled(_controller, env, ctx) {
    ctx.waitUntil((async () => {
      const response = await runScan(env);
      const body = await response.text();
      console.log("M1_SCAN", response.status, body.slice(0, 5000));
      if (!response.ok) throw new Error("M1 scan failed: " + response.status);
    })());
  }
};
