// Password gate for everything except /api/ingest (which has its own secret header).
// One shared password in env SITE_PASSWORD. After login a cookie holds an HMAC of the password,
// so the password itself is never stored in the browser. Comparisons are constant-time.
import { next } from "@vercel/functions";

export const config = { matcher: "/((?!api/ingest).*)" };

const COOKIE = "sr_ops";
const enc = new TextEncoder();

async function hmacHex(key, msg) {
  const k = await crypto.subtle.importKey("raw", enc.encode(key), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = await crypto.subtle.sign("HMAC", k, enc.encode(msg));
  return [...new Uint8Array(sig)].map((b) => b.toString(16).padStart(2, "0")).join("");
}
async function sha(s) {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", enc.encode(s)));
}
async function same(a, b) {
  const x = await sha(String(a || "")), y = await sha(String(b || ""));
  let d = 0;
  for (let i = 0; i < x.length; i++) d |= x[i] ^ y[i];
  return d === 0;
}
function cookie(req, name) {
  const m = (req.headers.get("cookie") || "").match(new RegExp("(?:^|; )" + name + "=([^;]+)"));
  return m ? m[1] : "";
}
function page(msg) {
  return new Response(`<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Star Fleet ops - sign in</title><style>body{font:17px -apple-system,Segoe UI,Roboto,Arial,sans-serif;background:#f4f5f7;color:#14181f;display:grid;place-items:center;min-height:100vh;margin:0}
form{background:#fff;border:2px solid #14181f;border-radius:6px;padding:1.5rem;width:min(92vw,360px)}input,button{font:inherit;width:100%;padding:.7rem;margin-top:.6rem;box-sizing:border-box}
button{background:#1f5fbf;color:#fff;border:0;border-radius:4px;font-weight:700;min-height:44px}p{color:#b3261e}</style></head>
<body><form method="post" action="/login"><b>Star Fleet ops portal</b><input type="password" name="password" placeholder="Shared password" autofocus required>
<button type="submit">Open portal</button>${msg ? "<p>" + msg + "</p>" : ""}</form></body></html>`,
    { status: 401, headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" } });
}

export default async function middleware(req) {
  const pw = process.env.SITE_PASSWORD;
  if (!pw) return new Response("SITE_PASSWORD not set", { status: 503 });
  const token = await hmacHex(pw, "spacerace-ops-v1");
  const url = new URL(req.url);
  if (url.pathname === "/login" && req.method === "POST") {
    const form = await req.formData();
    if (await same(form.get("password"), pw)) {
      return new Response(null, { status: 303, headers: { location: "/",
        "set-cookie": `${COOKIE}=${token}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=1209600` } });
    }
    return page("Wrong password.");
  }
  if (await same(cookie(req, COOKIE), token)) return next();
  return page("");
}
