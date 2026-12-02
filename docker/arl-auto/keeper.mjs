// Keeps one client connected to the Deezer browser MCP server.
//
// Playwright MCP shares one browser between its clients and closes it when the
// last client leaves. LiteLLM's MCP gateway connects for each tool call and
// leaves right after, so without a client that stays, every call would start a
// new browser on a blank page and a sign-in could never span several calls.
// This session stays open (and is re-opened if the server restarts) and owns
// the page the gateway's calls work in: a page opened by a one-call connection
// is closed when that connection ends, while the keeper's page lives on and
// every new connection takes it as its current page. It never navigates.
const URL = process.env.BROWSER_MCP_URL || 'http://deezer-browser-mcp:8931/mcp';
const EVERY_MS = 240_000;

let session = null;

async function post(body) {
  const headers = { 'content-type': 'application/json', accept: 'application/json, text/event-stream' };
  if (session) headers['mcp-session-id'] = session;
  const res = await fetch(URL, { method: 'POST', headers, body: JSON.stringify(body) });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  session = res.headers.get('mcp-session-id') || session;
  return await res.text();
}

const call = (name, args) => post({ jsonrpc: '2.0', id: 2, method: 'tools/call', params: { name, arguments: args } });

// A page exists once a snapshot has run (it opens one when there is none).
async function keepPage() {
  const tabs = await call('browser_tabs', { action: 'list' });
  if (!/\(current\)/.test(tabs)) await call('browser_snapshot', {});
}

async function connect() {
  session = null;
  await post({ jsonrpc: '2.0', id: 1, method: 'initialize', params: {
    protocolVersion: '2025-03-26', capabilities: {}, clientInfo: { name: 'deezer-browser-keeper', version: '1' } } });
  await post({ jsonrpc: '2.0', method: 'notifications/initialized' });
  // The first tool call opens the shared browser; the snapshot opens the page.
  await keepPage();
  console.log('connected; the browser and its page stay open');
}

async function loop() {
  for (;;) {
    try {
      if (!session) await connect();
      else await keepPage();
    } catch (err) {
      console.log(`not connected (${err.message}); retrying`);
      session = null;
    }
    await new Promise((r) => setTimeout(r, session ? EVERY_MS : 15_000));
  }
}

loop();
