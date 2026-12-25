export default {
  async scheduled(_controller, env, ctx) {
    const healthUrl = env.RENDER_HEALTH_URL;
    if (!healthUrl) {
      throw new Error("RENDER_HEALTH_URL is not configured.");
    }

    ctx.waitUntil((async () => {
      const response = await fetch(healthUrl, {
        method: "GET",
        headers: { "user-agent": "forex-render-keepalive/1.0" },
      });
      if (!response.ok) {
        throw new Error(`Render health ping failed with HTTP ${response.status}.`);
      }
      const payload = await response.json();
      if (payload.status !== "ok") {
        throw new Error("Render health endpoint did not report status=ok.");
      }
      console.log("Render API keepalive succeeded.");
    })());
  },
};
