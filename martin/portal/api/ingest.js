// POST /api/ingest  - the publisher on our Mac sends state.json here.
// Auth: header x-publish-secret must equal env PUBLISH_SECRET (constant-time compare).
import { put, list, del } from "@vercel/blob";
import { timingSafeEqual, createHash } from "node:crypto";

function same(a, b) {
  const ha = createHash("sha256").update(String(a || "")).digest();
  const hb = createHash("sha256").update(String(b || "")).digest();
  return timingSafeEqual(ha, hb);
}

export default async function handler(req, res) {
  if (req.method !== "POST") return res.status(405).json({ error: "POST only" });
  const secret = process.env.PUBLISH_SECRET;
  if (!secret || !same(req.headers["x-publish-secret"], secret)) return res.status(401).json({ error: "unauthorized" });
  const body = typeof req.body === "string" ? req.body : JSON.stringify(req.body);
  if (!body || body.length > 1_000_000) return res.status(413).json({ error: "empty or too large" });
  let parsed;
  try { parsed = JSON.parse(body); } catch { return res.status(400).json({ error: "not JSON" }); }
  if (!parsed.meta || typeof parsed.meta.now_tick !== "number") return res.status(400).json({ error: "missing meta" });
  // random suffix makes the public blob URL unguessable; older copies are deleted
  const blob = await put("state/state.json", body, { access: "public", contentType: "application/json", addRandomSuffix: true });
  const { blobs } = await list({ prefix: "state/" });
  const old = blobs.filter((b) => b.url !== blob.url).map((b) => b.url);
  if (old.length) await del(old);
  return res.status(200).json({ ok: true, tick: parsed.meta.now_tick });
}
