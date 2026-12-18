async function scan(env) {
  if (!env.OAUTH_START_KEY) {
    return new Response("Scanner key missing", { status: 500 });
  }
  const r = await fetch(
    "https://forex-signal-engine-v2.onrender.com/ctrader/m1-shadow-scan",
    {
      method: "POST",
      headers: { "X-Start-Key": env.OAUTH_START_KEY }
    }
  );
  return new Response(await r.text(), {
    status: r.status,
    headers: { "Content-Type": "application/json" }
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/scan" && request.method === "POST") {
      if (request.headers.get("Authorization") !== `Bearer ${env.OAUTH_START_KEY}`) {
        return new Response("Unauthorized", { status: 401 });
      }
      return scan(env);
    }
    const r = await fetch("https://forex-signal-engine-v2.onrender.com/health");
    return new Response(await r.text(), { status: r.status });
  },
  async scheduled(controller, env, ctx) {
    ctx.waitUntil((async () => {
      const r = await scan(env);
      const body = await r.text();
      console.log("M1_SCAN", r.status, body.slice(0, 5000));
      if (!r.ok) throw new Error("M1 scan failed: " + r.status);
    })());
  }
};