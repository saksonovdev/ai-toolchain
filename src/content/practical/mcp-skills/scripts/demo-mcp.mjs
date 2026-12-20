import { createInterface } from 'node:readline';

const tool = {
  name: 'check_label',
  description: 'Проверяет синтетическую метку demo.',
  inputSchema: {
    type: 'object',
    properties: { label: { type: 'string', const: 'demo' } },
    required: ['label'],
    additionalProperties: false,
  },
};

const isObject = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
const text = (value) => [{ type: 'text', text: value }];
const send = (payload) => process.stdout.write(`${JSON.stringify({ jsonrpc: '2.0', ...payload })}\n`);
const fail = (id, code, message) => send({ id, error: { code, message } });
let state = 'new';

for await (const line of createInterface({ input: process.stdin, crlfDelay: Infinity })) {
  let request;
  try {
    request = JSON.parse(line);
  } catch {
    fail(null, -32700, 'Parse error');
    continue;
  }
  if (!isObject(request) || request.jsonrpc !== '2.0' || typeof request.method !== 'string') {
    fail(null, -32600, 'Invalid request');
    continue;
  }
  const { id, method, params } = request;
  if (!Object.hasOwn(request, 'id')) {
    if (method === 'notifications/initialized' && state === 'initializing') state = 'ready';
    continue;
  }
  const reply = (result) => send({ id, result });

  if (method === 'initialize' && state === 'new') {
    if (typeof params?.protocolVersion !== 'string') {
      fail(id, -32602, 'Invalid params');
      continue;
    }
    state = 'initializing';
    reply({
      protocolVersion: '2025-11-25',
      capabilities: { tools: {} },
      serverInfo: { name: 'tutorial-mcp', version: '1.0.0' },
    });
  } else if (method === 'ping') {
    reply({});
  } else if (state === 'ready' && method === 'tools/list') {
    reply({ tools: [tool] });
  } else if (state === 'ready' && method === 'tools/call') {
    const args = params?.arguments;
    if (params?.name !== tool.name) {
      fail(id, -32602, 'Unknown tool');
    } else if (!isObject(args) || Object.keys(args).length !== 1 || args.label !== 'demo') {
      reply({ isError: true, content: text('Ожидается метка demo.') });
    } else {
      reply({ content: text('MCP_FIXTURE_OK') });
    }
  } else {
    fail(id, -32601, 'Method not available');
  }
}
