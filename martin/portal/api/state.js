// GET /api/state  - returns the latest state.json (behind the password middleware).
import { list } from "@vercel/blob";

export default async function handler(req, res) {
  res.setHeader("Cache-Control", "no-store");
  const { blobs } = await list({ prefix: "state/" });
  if (!blobs.length) return res.status(404).json({ error: "no state published yet" });
  blobs.sort((a, b) => new Date(b.uploadedAt) - new Date(a.uploadedAt));
  const r = await fetch(blobs[0].url, { cache: "no-store" });
  if (!r.ok) return res.status(502).json({ error: "blob fetch failed" });
  res.setHeader("Content-Type", "application/json");
  return res.status(200).send(await r.text());
}
