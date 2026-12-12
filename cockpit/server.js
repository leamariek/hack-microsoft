#!/usr/bin/env node
// Star Fleet mission control: serves the dashboard on localhost:1213.
// Its only data source is a read-only GET of http://localhost:1212/status.
// It keeps what the status endpoint does not: cash per tick and the rank the Treasurer reports.
'use strict';
const http = require('http');
const fs = require('fs');
const path = require('path');

const PORT = Number(process.env.PORT || 1213);
const HOST = process.env.HOST || '127.0.0.1';
const SOURCE = process.env.STATUS_URL || 'http://127.0.0.1:1212/status';
const POLL_MS = 1500;
const PUBLIC = path.join(__dirname, 'public');
const HISTORY_FILE = process.env.COCKPIT_HISTORY || path.join(__dirname, 'data', 'history.json');
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.woff2': 'font/woff2', '.jpg': 'image/jpeg', '.ttf': 'font/ttf' };

// cash: {tick: {c, src}}, rank: {tick: {r, n, nev}}, rulings: {decisionId: verdicts}
let history = { cash: {}, rank: {}, rulings: {} };
try { history = { ...history, ...JSON.parse(fs.readFileSync(HISTORY_FILE, 'utf8')) }; } catch { /* first start */ }

let latest = null;       // last good status
let lastOkAt = 0;
let lastError = 'no answer yet';
let dirty = false;
const clients = new Set();

function guardVerdicts(d) {
  // a planner order carries one verdict; a post-mortem or a steward carries one per rule change or action
  const o = d.output || {};
  const each = o.guard_on_rule_changes || o.guard_on_actions;
  // a hold without a guard reason is an agent waiting for Lea, not a ruling of guard.py
  const list = Array.isArray(each) ? each.map((g) => g.guard) : d.guard_reason ? String(d.guard || '').split(',') : [];
  return list.filter((v) => ['accepted', 'held', 'rejected'].includes(v));
}

function absorb(status) {
  const co = status.company;
  if (co && Number.isFinite(co.tick) && Number.isFinite(co.cash)) {
    // a lower tick than we hold is a server rollback: what came after it did not happen
    for (const t of Object.keys(history.cash)) if (Number(t) > co.tick) { delete history.cash[t]; dirty = true; }
    const prev = history.cash[co.tick];
    if (!prev || prev.c !== co.cash || prev.src !== 'live') { history.cash[co.tick] = { c: co.cash, src: 'live' }; dirty = true; }
  }
  const decisions = (status.swarm && status.swarm.decisions) || [];
  for (const d of decisions) {
    const v = guardVerdicts(d);
    if (v.length && !history.rulings[d.id]) { history.rulings[d.id] = v.join(','); dirty = true; }
    if (d.agent !== 'treasurer' || !d.output) continue;
    const text = String(d.output.reason || '');
    const cash = text.match(/Cash is ([\d,]+(?:\.\d+)?) USD/);
    if (cash && !history.cash[d.tick]) { history.cash[d.tick] = { c: Number(cash[1].replace(/,/g, '')), src: 'treasurer' }; dirty = true; }
    const rank = text.match(/rank (\d+) of (\d+)/i);
    if (rank && !history.rank[d.tick]) {
      const nev = text.match(/NEV ([\d.]+)M/);
      history.rank[d.tick] = { r: Number(rank[1]), n: Number(rank[2]), nev: nev ? Number(nev[1]) : null };
      dirty = true;
    }
  }
}

function payload() {
  const cash = Object.entries(history.cash).map(([t, v]) => ({ t: Number(t), c: v.c, src: v.src })).sort((a, b) => a.t - b.t);
  const rank = Object.entries(history.rank).map(([t, v]) => ({ t: Number(t), ...v })).sort((a, b) => a.t - b.t);
  const tally = { accepted: 0, held: 0, rejected: 0 };
  for (const v of Object.values(history.rulings)) for (const k of v.split(',')) if (k in tally) tally[k] += 1;
  return JSON.stringify({ status: latest, cash, rank, tally, source_ok: Date.now() - lastOkAt < 6000, last_ok_at: lastOkAt, error: lastError });
}

function broadcast() {
  const msg = `data: ${payload()}\n\n`;
  for (const res of clients) res.write(msg);
}

async function poll() {
  try {
    const r = await fetch(SOURCE, { signal: AbortSignal.timeout(4000) });
    if (!r.ok) throw new Error(`status endpoint answered ${r.status}`);
    const status = await r.json();
    latest = status;
    lastOkAt = Date.now();
    lastError = '';
    absorb(status);
  } catch (e) {
    lastError = e.name === 'TimeoutError' ? 'status endpoint timed out' : (e.cause && e.cause.code) || e.message;
  }
  broadcast();
}

setInterval(poll, POLL_MS);
poll();
setInterval(() => {
  if (!dirty) return;
  dirty = false;
  fs.writeFile(HISTORY_FILE + '.tmp', JSON.stringify(history), (err) => { if (!err) fs.rename(HISTORY_FILE + '.tmp', HISTORY_FILE, () => {}); });
}, 5000);

http.createServer((req, res) => {
  if (req.method !== 'GET') { res.writeHead(405).end(); return; }
  const url = req.url.split('?')[0];
  if (url === '/events') {
    res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache', Connection: 'keep-alive' });
    res.write(`retry: 1000\ndata: ${payload()}\n\n`);
    clients.add(res);
    req.on('close', () => clients.delete(res));
    return;
  }
  if (url === '/status' || url === '/health') {
    // Pass-through to the read-only status endpoint, so one public port serves the console and /status.
    http.get(new URL(url, SOURCE), (up) => { res.writeHead(up.statusCode, { 'Content-Type': up.headers['content-type'] || 'application/json' }); up.pipe(res); })
      .on('error', () => res.writeHead(502).end('status endpoint unreachable'));
    return;
  }
  if (url === '/state') { res.writeHead(200, { 'Content-Type': 'application/json' }).end(payload()); return; }
  const file = path.normalize(path.join(PUBLIC, url === '/' ? 'index.html' : url));
  if (!file.startsWith(PUBLIC)) { res.writeHead(403).end(); return; }
  fs.readFile(file, (err, body) => {
    if (err) { res.writeHead(404).end('not found'); return; }
    res.writeHead(200, { 'Content-Type': TYPES[path.extname(file)] || 'application/octet-stream', 'Cache-Control': 'no-cache' }).end(body);
  });
}).listen(PORT, HOST, () => console.log(`cockpit on http://${HOST}:${PORT}  (reading ${SOURCE})`));
