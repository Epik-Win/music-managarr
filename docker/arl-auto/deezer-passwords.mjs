// Scoped Nextcloud Passwords MCP over streamable HTTP, for LiteLLM's MCP gateway.
//
// Wraps a build of nc_passwords-mcp (github.com/megamaced/nc_passwords-mcp, mounted read-only at
// PKG) and exposes only two read tools, limited to the vault entries whose label or URL contains
// one of PASSWORDS_ALLOW:
//   search_passwords  metadata of the allowed entries matching a query
//   get_password      username, password and URL of one allowed entry
// Every other entry is invisible here, so a web page that talks the agent into asking for
// another login gets "not available". Requests need "Authorization: Bearer <MCP_TOKEN>".
import http from 'node:http';
import crypto from 'node:crypto';

const PKG = process.env.PASSWORDS_MCP_DIR || '/opt/nc-passwords-mcp';
const SDK = `${PKG}/node_modules/@modelcontextprotocol/sdk/dist/esm`;
const { Server } = await import(`${SDK}/server/index.js`);
const { StreamableHTTPServerTransport } = await import(`${SDK}/server/streamableHttp.js`);
const { CallToolRequestSchema, ListToolsRequestSchema } = await import(`${SDK}/types.js`);
const { loadConfig } = await import(`${PKG}/dist/config.js`);
const { PasswordsClient } = await import(`${PKG}/dist/http.js`);
const { listPasswords, showPassword, passwordMatches } = await import(`${PKG}/dist/api.js`);

const PORT = Number(process.env.PORT || 8000);
const TOKEN = process.env.MCP_TOKEN || '';
const ALLOW = (process.env.PASSWORDS_ALLOW || '')
  .split(',').map((s) => s.trim().toLowerCase()).filter(Boolean);
if (TOKEN.length < 32) throw new Error('MCP_TOKEN must be set (32+ characters)');
if (!ALLOW.length) throw new Error('PASSWORDS_ALLOW must name at least one label or URL fragment');

const client = new PasswordsClient({ ...loadConfig(), readOnly: true });

const allowed = (p) => ALLOW.some((a) => p.label.toLowerCase().includes(a) || p.url.toLowerCase().includes(a));
const text = (data) => ({ content: [{ type: 'text', text: JSON.stringify(data, null, 2) }] });
const refuse = (message) => ({ isError: true, content: [{ type: 'text', text: message }] });

const TOOLS = [
  {
    name: 'search_passwords',
    description: `Find saved logins (${ALLOW.join(', ')} only) by a substring of their label, ` +
      'username or URL. Returns id, label, username and URL; use get_password with an id for the secret.',
    inputSchema: {
      type: 'object',
      properties: { query: { type: 'string', description: 'Substring to look for, e.g. the site name.' } },
      required: ['query'],
      additionalProperties: false,
    },
    annotations: { title: 'Search logins', readOnlyHint: true },
  },
  {
    name: 'get_password',
    description: 'Reveal one saved login by its id: username, password and URL.',
    inputSchema: {
      type: 'object',
      properties: { id: { type: 'string', description: 'The id from search_passwords.' } },
      required: ['id'],
      additionalProperties: false,
    },
    annotations: { title: 'Reveal one login', readOnlyHint: true },
  },
];

async function callTool(name, args) {
  if (name === 'search_passwords') {
    const query = typeof args?.query === 'string' ? args.query : '';
    const hits = (await listPasswords(client)).filter((p) => allowed(p) && passwordMatches(p, query));
    return text(hits.map((p) => ({ id: p.id, label: p.label, username: p.username, url: p.url })));
  }
  if (name === 'get_password') {
    const id = typeof args?.id === 'string' ? args.id : '';
    let p;
    try {
      p = await showPassword(client, id);
    } catch {
      return refuse('No such login.');
    }
    if (!allowed(p)) return refuse('That login is not available to this service.');
    return text({ id: p.id, label: p.label, username: p.username, password: p.password, url: p.url });
  }
  return refuse(`Unknown tool: ${name}`);
}

function authorized(req) {
  const given = Buffer.from(String(req.headers.authorization || ''));
  const wanted = Buffer.from(`Bearer ${TOKEN}`);
  return given.length === wanted.length && crypto.timingSafeEqual(given, wanted);
}

const httpServer = http.createServer(async (req, res) => {
  if (req.url === '/health') {
    res.writeHead(200).end('ok');
    return;
  }
  if (!req.url?.startsWith('/mcp')) {
    res.writeHead(404).end();
    return;
  }
  if (!authorized(req)) {
    res.writeHead(401).end();
    return;
  }
  // Stateless: a fresh MCP server per request, so nothing is kept between callers.
  const server = new Server({ name: 'deezer-passwords', version: '1.0.0' }, { capabilities: { tools: {} } });
  server.setRequestHandler(ListToolsRequestSchema, async () => ({ tools: TOOLS }));
  server.setRequestHandler(CallToolRequestSchema, async (r) => {
    try {
      return await callTool(r.params.name, r.params.arguments);
    } catch (err) {
      console.error(`tool ${r.params.name} failed: ${err?.name || 'Error'}`);
      return refuse('The password vault could not be read.');
    }
  });
  const transport = new StreamableHTTPServerTransport({ sessionIdGenerator: undefined, enableJsonResponse: true });
  res.on('close', () => {
    transport.close();
    server.close();
  });
  try {
    await server.connect(transport);
    await transport.handleRequest(req, res);
  } catch (err) {
    console.error(`request failed: ${err?.name || 'Error'}`);
    if (!res.headersSent) res.writeHead(500).end();
  }
});

async function shutdown() {
  await client.close();
  process.exit(0);
}
process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);

httpServer.listen(PORT, '0.0.0.0', () => console.log(`deezer-passwords MCP on :${PORT} (${ALLOW.length} allowed fragment(s))`));
