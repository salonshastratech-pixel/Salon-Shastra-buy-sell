// TeamOS on Cloudflare: this Worker runs the Python app (../Dockerfile) in one Cloudflare Container and sends every
// request to it. Every 5 minutes it calls the app's /internal/tick so reminders, automatic WhatsApp and other
// background jobs run — and the app stays awake. The database stays on Supabase (DATABASE_URL secret).
import { DurableObject } from "cloudflare:workers";

const PORT = 8080;
const IDLE_MS = 6 * 60 * 60 * 1000;           // the cron keeps it busy; this is only the upper bound Cloudflare allows
// Settings copied to the app. Secrets are added in Cloudflare (Worker → Settings → Variables and Secrets);
// plain values are in wrangler.jsonc "vars".
const PASS = ["DATABASE_URL", "SECRET_KEY", "FILES_KEY", "PUBLIC_BASE_URL", "BACKUP_KEY", "WHATSAPP_PHONE_NUMBER_ID",
  "WHATSAPP_BUSINESS_ACCOUNT_ID", "WHATSAPP_DISPLAY_NUMBER",
  "WHATSAPP_ACCESS_TOKEN", "WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN", "WHATSAPP_LIVE_APPROVED",
  "BOOTSTRAP_ADMIN_EMAIL", "BOOTSTRAP_ADMIN_NAME", "APP_ENV", "COOKIE_SECURE", "TRUST_PROXY", "QUIET_HOURS",
  "MFA_REQUIRED_ROLES", "SESSION_IDLE_MINUTES", "SESSION_ABSOLUTE_HOURS", "LOG_LEVEL", "DB_POOL_MAX",
  "BRAND_LOGO_URL", "DATA_NOTICE"];
const NEEDED = ["DATABASE_URL", "SECRET_KEY", "FILES_KEY"];

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const busy = () => new Response(
  "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'><meta http-equiv=refresh " +
  "content=8><title>TeamOS is restarting</title><body style='font-family:system-ui;padding:40px;color:#333'>" +
  "<h2>TeamOS is restarting</h2><p>This takes a few seconds. The page reloads by itself; if you were saving " +
  "something, please save it again.</p>",
  { status: 503, headers: { "Content-Type": "text/html; charset=utf-8", "Retry-After": "8" } });

export class TeamOS extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.starting = null;
    this.verified = false;   // set once ready() has checked the running app (a new deploy restarts this object)
    if (ctx.container?.running) {
      ctx.blockConcurrencyWhile(() => ctx.container.setInactivityTimeout(IDLE_MS));
    }
  }

  // a fresh random password between this Worker and the app for /internal/tick, kept in the Durable Object
  async cronToken() {
    let t = await this.ctx.storage.get("cron_token");
    if (!t) {
      t = crypto.randomUUID() + crypto.randomUUID();
      await this.ctx.storage.put("cron_token", t);
    }
    return t;
  }

  async ready() {
    const c = this.ctx.container;
    const env = { PORT: String(PORT), CRON_TOKEN: await this.cronToken() };
    for (const k of PASS) {
      if (this.env[k] !== undefined && this.env[k] !== "") env[k] = String(this.env[k]);
    }
    // a setting changed in the dashboard, or new code was deployed → restart the app so it is used
    // (a running container keeps its old image and settings until it is restarted)
    const version = this.env.CF_VERSION?.id || "";
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(JSON.stringify({ env, version })));
    const fp = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
    if (c.running && (await this.ctx.storage.get("env_fp")) !== fp) {
      await c.destroy("settings changed");
      for (let i = 0; i < 50 && c.running; i++) await sleep(200);
    }
    if (!c.running) {
      c.start({ image: c.images.base, instance: "basic", enableInternet: true, env });
      await this.ctx.storage.put("env_fp", fp);
      await c.setInactivityTimeout(IDLE_MS);
    }
    // wait until the app answers (first start: about 15-40 seconds)
    for (let i = 0; i < 150; i++) {
      try {
        const r = await c.getTcpPort(PORT).fetch("http://container/healthz", { signal: AbortSignal.timeout(2000) });
        if (r.status) return;
      } catch (e) { /* not listening yet */ }
      await sleep(400);
    }
    throw new Error("The app did not start in time");
  }

  async fetch(request) {
    const missing = NEEDED.filter((k) => !this.env[k]);
    if (missing.length) {
      return new Response(`TeamOS on Cloudflare is waiting for its settings: ${missing.join(", ")}. Add them under ` +
        "Workers & Pages → salon-shastra-buy-sell → Settings → Variables and Secrets.", { status: 503 });
    }
    const url = new URL(request.url);
    const safe = request.method === "GET" || request.method === "HEAD";
    // a short connection drop to the app (e.g. while it restarts) is retried for page loads, and otherwise
    // answered with a friendly page instead of Cloudflare's "Error 1101"
    for (let attempt = 0; ; attempt++) {
      try {
        // the full start-up check (settings fingerprint + a /healthz call, which itself makes several database
        // calls) runs once after the app starts, not before every click: it used to add 1-2 s to every page
        if (!this.verified || !this.ctx.container.running) {
          this.starting ??= this.ready().then(() => { this.verified = true; }).finally(() => { this.starting = null; });
          await this.starting;
        }
        const fwd = new Request("http://container" + url.pathname + url.search, attempt ? request.clone() : request);
        fwd.headers.set("X-Forwarded-Proto", "https");
        fwd.headers.set("X-Forwarded-Host", url.host);
        fwd.headers.set("X-Forwarded-For", request.headers.get("CF-Connecting-IP") || "");
        return await this.ctx.container.getTcpPort(PORT).fetch(fwd);
      } catch (e) {
        this.verified = false;
        console.log("app not reachable", attempt, String(e));
        if (!safe || attempt >= 2) return busy();
        await sleep(1500);
      }
    }
  }

  // the old instance: stop its app (and any background work in it) so only one copy runs
  async retire() {
    const c = this.ctx.container;
    if (c?.running) {
      await c.destroy("moved to the Asia-Pacific instance");
      return "stopped";
    }
    return "";
  }

  async tick() {
    const missing = NEEDED.filter((k) => !this.env[k]);
    if (missing.length) return "waiting for settings";
    this.starting ??= this.ready().finally(() => { this.starting = null; });
    await this.starting;
    const r = await this.ctx.container.getTcpPort(PORT).fetch("http://container/internal/tick", {
      method: "POST", headers: { "X-Cron-Token": await this.cronToken(), "User-Agent": "teamos-cloudflare-cron" },
    });
    return `${r.status} ${(await r.text()).slice(0, 200)}`;
  }
}

// One app instance, like Render. It is created in Asia-Pacific, next to the database (Supabase Singapore): every page
// makes many database calls, and from Europe each one took ~165 ms. (A location is fixed when an instance is first
// created, so moving it needs a new name; the old European instance "main" is shut down by the cron below.)
const app = (env) => env.APP.get(env.APP.idFromName("main-apac"), { locationHint: "apac" });

export default {
  async fetch(request, env) {
    return app(env).fetch(request);
  },
  async scheduled(controller, env, ctx) {
    ctx.waitUntil(app(env).tick().then((r) => console.log("tick", r)));
    ctx.waitUntil(env.APP.getByName("main").retire().then((r) => r && console.log("old instance", r)));
  },
};
