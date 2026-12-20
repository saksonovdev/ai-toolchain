import { execFile, spawn } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { cp, lstat, mkdir, mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import { dirname, isAbsolute, join } from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';
import { promisify } from 'node:util';

const exec = promisify(execFile);
const name = 'tutorial_mcp';
const skillID = 'mcp-label-check';
const preferences = '/Library/Managed Preferences';
const systemConfig = '/Library/Application Support/opencode';
let interrupted = false;
let serverGroup;

function stopGroup(pid) {
  try {
    process.kill(-pid, 'SIGKILL');
  } catch (error) {
    if (error.code !== 'ESRCH') throw error;
  }
}

for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) {
  process.on(signal, () => {
    interrupted = true;
    if (serverGroup) stopGroup(serverGroup);
  });
}

async function exists(path) {
  try {
    await lstat(path);
    return true;
  } catch (error) {
    if (error.code === 'ENOENT') return false;
    throw error;
  }
}

async function checkParents(directory) {
  for (;;) {
    for (const entry of ['.git', '.opencode', 'opencode.json', 'opencode.jsonc', 'AGENTS.md', '.agents', '.claude']) {
      if (await exists(join(directory, entry))) {
        throw new Error('Временный каталог наследует настройки проекта.');
      }
    }
    const parent = dirname(directory);
    if (parent === directory) return;
    directory = parent;
  }
}

async function startServer(cli, project, env, run) {
  if (interrupted) throw new Error('Проверка прервана.');
  const child = spawn(cli, ['serve', '--hostname', '127.0.0.1', '--port', '0'], {
    cwd: project, env, detached: true, stdio: ['ignore', 'pipe', 'ignore'],
  });
  serverGroup = child.pid;
  const done = new Promise((resolve) => {
    child.once('error', () => resolve('ошибка запуска'));
    child.once('exit', () => resolve('сервер завершился'));
  });
  const reader = createInterface({ input: child.stdout });
  try {
    const ready = new Promise((resolve) => {
      reader.on('line', (line) => {
        const match = /^server listening on (http:\/\/127\.0\.0\.1:\d+)$/u.exec(line);
        if (match) resolve(match[1]);
      });
    });
    const server = await Promise.race([ready, done, delay(8_000, 'тайм-аут запуска', { ref: false })]);
    if (!server.startsWith('http://127.0.0.1:')) throw new Error(server);
    return await run(server);
  } finally {
    reader.close();
    if (child.pid) stopGroup(child.pid);
    await done;
    child.stdout.destroy();
    serverGroup = undefined;
    const deadline = performance.now() + 3_000;
    while (child.pid) {
      try {
        process.kill(-child.pid, 0);
      } catch (error) {
        if (error.code === 'ESRCH') break;
        throw error;
      }
      if (performance.now() >= deadline) throw new Error('Группа процессов не завершилась.');
      await delay(50);
    }
  }
}

async function verify(cli, sandbox, mode) {
  const project = join(sandbox, 'project');
  const home = join(sandbox, 'home');
  await mkdir(join(project, 'scripts'), { recursive: true });
  await mkdir(home, { recursive: true });
  const config = JSON.parse(await readFile(new URL('../config/opencode.json', import.meta.url)));
  if (mode === 'removed') {
    delete config.mcp.servers[name];
  } else {
    config.mcp.servers[name].disabled = mode === 'disabled';
    const skill = join(project, '.opencode', 'skills', skillID);
    await mkdir(skill, { recursive: true });
    await cp(new URL(`../examples/${skillID}/SKILL.md`, import.meta.url), join(skill, 'SKILL.md'));
    await cp(new URL('./demo-mcp.mjs', import.meta.url), join(project, 'scripts', 'demo-mcp.mjs'));
  }
  await writeFile(join(project, 'opencode.json'), JSON.stringify(config));
  const password = randomBytes(24).toString('hex');
  const env = {
    HOME: home,
    TMPDIR: sandbox,
    PATH: `${dirname(process.execPath)}:/usr/bin:/bin`,
    XDG_CONFIG_HOME: join(home, 'config'),
    XDG_DATA_HOME: join(home, 'data'),
    XDG_CACHE_HOME: join(home, 'cache'),
    XDG_STATE_HOME: join(home, 'state'),
    OPENCODE_DB: ':memory:',
    OPENCODE_DISABLE_MODELS_FETCH: '1',
    OPENCODE_PASSWORD: password,
  };
  await startServer(cli, project, env, async (server) => {
    async function api(op, args = ['--param', `location[directory]=${project}`]) {
      try {
        const { stdout } = await exec(cli, ['--server', server, 'api', op, ...args], {
          cwd: project, env, timeout: 5_000,
        });
        return JSON.parse(stdout);
      } catch {
        throw new Error(`Не удалось выполнить локальный запрос ${op}.`);
      }
    }

    const session = await api('session.create', ['--data', JSON.stringify({
      location: { directory: project },
      title: 'Проверка подключения MCP и скилла',
    })]);
    if (typeof session.data?.id !== 'string') throw new Error('Не создана учебная сессия.');
    const required = ['opencode.config.mcp', 'opencode.config.skill'];
    const deadline = performance.now() + 5_000;
    for (;;) {
      const plugins = await api('plugin.list');
      if (required.every((id) =>
        plugins.data?.some((item) => item.id === id && item.state?.status === 'active'))) break;
      if (performance.now() >= deadline) throw new Error('Модули MCP и skills не готовы.');
      await delay(200);
    }

    const mcp = await api('mcp.list');
    const skills = await api('skill.list');
    if (interrupted || mcp.location?.directory !== project || skills.location?.directory !== project) {
      throw new Error('Не подтверждён каталог локальных запросов.');
    }
    const serverStatus = mcp.data.find((item) => item.name === name)?.status?.status ?? 'absent';
    const skill = skills.data.find((item) => item.id === skillID);
    if (skill && skill.path !== join(project, '.opencode', 'skills', skillID, 'SKILL.md')) {
      throw new Error('Скилл обнаружен не в учебном каталоге.');
    }
    const skillFound = Boolean(skill);
    const expected = { disabled: 'disabled', enabled: 'connected', removed: 'absent' }[mode];
    if (serverStatus !== expected || skillFound !== (mode !== 'removed')) {
      throw new Error(`${mode}: MCP=${serverStatus}, скилл=${skillFound}; проверка не пройдена.`);
    }
    console.log(`${mode}: MCP=${serverStatus}, скилл=${skillFound ? 'найден' : 'не найден'}`);
  });
}

async function main() {
  if (process.platform !== 'darwin' || await exists(systemConfig) || await exists(preferences)) {
    throw new Error('Проверка требует macOS без системных или управляемых настроек OpenCode.');
  }
  const path = process.argv[2];
  if (!path || !isAbsolute(path)) throw new Error('Укажите абсолютный путь к OpenCode.');
  const cli = await realpath(path);
  const parent = await realpath(process.env.TMPDIR || '/private/tmp');
  await checkParents(parent);
  const root = await mkdtemp(join(parent, 'opencode-mcp-'));
  try {
    const env = { HOME: root, PATH: `${dirname(process.execPath)}:/usr/bin:/bin` };
    const { stdout } = await exec(cli, ['--version'], { cwd: root, env, timeout: 5_000 });
    if (stdout.trim() !== 'opencode v2.4.4') throw new Error('Эта проверка рассчитана на OpenCode 2.4.4.');
    for (const mode of ['disabled', 'enabled', 'removed']) {
      await verify(cli, join(root, mode), mode);
    }
  } finally {
    await rm(root, { recursive: true, force: true });
  }
}

main().catch((error) => {
  console.error(`Проверка не прошла: ${error.message}`);
  process.exitCode = 1;
});
