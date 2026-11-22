#!/usr/bin/env node
// memo0-bridge: stdio MCP <-> memo0 MCP (Streamable HTTP, stateless, JSON responses).
// No dependencies. Plain-HTTP requests go to the HTTP proxy as absolute-URI requests
// (like curl), NOT via CONNECT: the OneCLI gateway injects the Bearer token only on
// forwarded requests and answers a CONNECT tunnel to a plain-HTTP port with TLS.
// The agent never sees the token. Usage: node memo0-bridge.mjs <mcp url>
import http from 'node:http';
import readline from 'node:readline';

const TARGET = new URL(process.argv[2]);
const proxyEnv = process.env.HTTP_PROXY || process.env.http_proxy || '';
const PROXY = proxyEnv ? new URL(proxyEnv) : null;
const log = (...a) => process.stderr.write(`[memo0-bridge] ${a.join(' ')}\n`);
// Own agent: with NODE_USE_ENV_PROXY=1 Node's global agent would proxy our
// already-proxied request a second time (hangs). We address the proxy ourselves.
const AGENT = new http.Agent({ keepAlive: true, proxyEnv: {} });

function post(body) {
  return new Promise((resolve, reject) => {
    const headers = {
      'content-type': 'application/json',
      accept: 'application/json, text/event-stream',
      'content-length': Buffer.byteLength(body),
    };
    let opts;
    if (PROXY) {
      if (PROXY.username || PROXY.password) {
        const cred = `${decodeURIComponent(PROXY.username)}:${decodeURIComponent(PROXY.password)}`;
        headers['proxy-authorization'] = 'Basic ' + Buffer.from(cred).toString('base64');
      }
      headers.host = TARGET.host;
      opts = { host: PROXY.hostname, port: PROXY.port || 80, method: 'POST', path: TARGET.href, headers };
    } else {
      opts = { host: TARGET.hostname, port: TARGET.port || 80, method: 'POST', path: TARGET.pathname, headers };
    }
    opts.agent = AGENT;
    const req = http.request(opts, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => resolve({ status: res.statusCode, ctype: res.headers['content-type'] || '', text: Buffer.concat(chunks).toString('utf8') }));
    });
    req.setTimeout(60000, () => req.destroy(new Error('timeout')));
    req.on('error', reject);
    req.end(body);
  });
}

// SSE fallback: collect "data:" lines into JSON messages.
function parseBody(r) {
  if (!r.text.trim()) return [];
  if (r.ctype.includes('text/event-stream')) {
    return r.text.split(/\n\n/).map((ev) => ev.split('\n').filter((l) => l.startsWith('data:')).map((l) => l.slice(5).trim()).join('\n'))
      .filter(Boolean).map((d) => JSON.parse(d));
  }
  const j = JSON.parse(r.text);
  return Array.isArray(j) ? j : [j];
}

const out = (msg) => process.stdout.write(JSON.stringify(msg) + '\n');
const rl = readline.createInterface({ input: process.stdin });
let pending = Promise.resolve();

rl.on('line', (line) => {
  if (!line.trim()) return;
  // Keep request order; stateless server, so no session headers needed.
  pending = pending.then(async () => {
    let msg;
    try { msg = JSON.parse(line); } catch { log('invalid JSON from client'); return; }
    const isRequest = msg && msg.id !== undefined && msg.method;
    try {
      const r = await post(line);
      if (r.status === 202 || (!isRequest && r.status < 300)) return;
      if (r.status >= 400) {
        let detail = r.text.slice(0, 200);
        try { const j = JSON.parse(r.text); detail = j.unlock_url ? `${j.error}, unlock at ${j.unlock_url}` : j.error || detail; } catch {}
        throw new Error(`HTTP ${r.status}: ${detail}`);
      }
      for (const m of parseBody(r)) out(m);
    } catch (e) {
      log(String(e && e.message || e));
      if (isRequest) out({ jsonrpc: '2.0', id: msg.id, error: { code: -32000, message: `memo0: ${e.message || e}` } });
    }
  });
});
rl.on('close', () => { pending.finally(() => process.exit(0)); });
