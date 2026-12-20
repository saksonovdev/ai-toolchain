import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const messages = [
  { id: 1, method: 'initialize', params: {
    protocolVersion: '2025-11-25',
    capabilities: {},
    clientInfo: { name: 'tutorial-smoke', version: '1.0.0' },
  } },
  { method: 'notifications/initialized' },
  { id: 2, method: 'tools/list' },
  { id: 3, method: 'tools/call', params: { name: 'check_label', arguments: { label: 'demo' } } },
  { id: 4, method: 'tools/call', params: { name: 'check_label', arguments: { label: 123 } } },
  { id: 5, method: 'tools/call', params: { name: 'missing', arguments: {} } },
];
const input = messages.map((message) => JSON.stringify({ jsonrpc: '2.0', ...message })).join('\n');
const serverPath = fileURLToPath(new URL('./demo-mcp.mjs', import.meta.url));

try {
  const run = spawnSync(process.execPath, [serverPath], {
    input: `${input}\n`,
    encoding: 'utf8',
    env: {},
    timeout: 5000,
  });
  if (run.error) throw run.error;
  assert.equal(run.status, 0, 'Код выхода MCP-процесса');
  assert.equal(run.stderr, '', 'Диагностика MCP-процесса');

  const responses = run.stdout.trimEnd().split('\n').map((line) => JSON.parse(line));
  assert.deepEqual(responses.map(({ jsonrpc, id }) => [jsonrpc, id]),
    [1, 2, 3, 4, 5].map((id) => ['2.0', id]));
  for (const response of responses) {
    assert.notEqual(Object.hasOwn(response, 'result'), Object.hasOwn(response, 'error'),
      `Ответ ${response.id} должен содержать ровно одно поле: result или error`);
  }

  const [init, list, success, rejected, missing] = responses;
  assert.equal(init.result.protocolVersion, '2025-11-25');
  assert.deepEqual(init.result.capabilities, { tools: {} });
  assert.equal(list.result.tools.length, 1);
  const [tool] = list.result.tools;
  assert.equal(tool.name, 'check_label');
  assert.deepEqual(tool.inputSchema, {
    type: 'object',
    properties: { label: { type: 'string', const: 'demo' } },
    required: ['label'],
    additionalProperties: false,
  });
  assert.deepEqual(success.result, { content: [{ type: 'text', text: 'MCP_FIXTURE_OK' }] });
  assert.deepEqual(rejected.result, {
    isError: true,
    content: [{ type: 'text', text: 'Ожидается метка demo.' }],
  });
  assert.equal(missing.error.code, -32602);
  console.log('MCP_FIXTURE_OK — неверный аргумент и неизвестный инструмент отклонены');
} catch (error) {
  console.error(`Проверка MCP не пройдена: ${error.message}`);
  process.exitCode = 1;
}
