// node --test tests/test_wizard.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import http from 'node:http';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { NAME, agents, installCodex, installJson, parseJsonc, removeCodex, removeEntry, removeJson, setEntry } from '../wizard/config.mjs';

const WIZARD = fileURLToPath(new URL('../wizard/wizard.mjs', import.meta.url));
const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), 'mt-wizard-'));
const write = (file, text) => { fs.mkdirSync(path.dirname(file), { recursive: true }); fs.writeFileSync(file, text); return file; };
const read = (file) => fs.readFileSync(file, 'utf8');
const ENTRY = { type: 'stdio', command: 'python3', args: ['/app/server.py'] };

test('JSON: the merge keeps other servers, a second run is "already", remove restores the file byte for byte', () => {
  const before = '{\n  "mcpServers": {\n    "other": { "command": "npx", "args": ["x"] }\n  },\n  "theme": "dark"\n}\n';
  const file = write(path.join(tmp(), 'mcp.json'), before);
  assert.equal(installJson(file, ['mcpServers', NAME], ENTRY), 'installed');
  const v = JSON.parse(read(file));
  assert.deepEqual(v.mcpServers.other, { command: 'npx', args: ['x'] });
  assert.deepEqual(v.mcpServers[NAME], ENTRY);
  assert.equal(v.theme, 'dark');
  assert.equal(installJson(file, ['mcpServers', NAME], ENTRY), 'already');
  assert.equal(installJson(file, ['mcpServers', NAME], { ...ENTRY, args: ['/moved/server.py'] }), 'updated');
  assert.deepEqual(JSON.parse(read(file)).mcpServers[NAME].args, ['/moved/server.py']);
  assert.equal(removeJson(file, ['mcpServers', NAME]), true);
  assert.equal(read(file), before);
  assert.equal(removeJson(file, ['mcpServers', NAME]), false);
});

test('JSON: a missing file is created, and remove leaves an empty object', () => {
  const file = path.join(tmp(), 'deep', 'mcp.json');
  assert.equal(installJson(file, ['mcpServers', NAME], ENTRY), 'installed');
  assert.deepEqual(JSON.parse(read(file)), { mcpServers: { [NAME]: ENTRY } });
  assert.equal(removeJson(file, ['mcpServers', NAME]), true);
  assert.deepEqual(JSON.parse(read(file)), {});
});

test('JSON: an unparseable file is left untouched', () => {
  const bad = '{ "mcpServers": { "other": {  \n';
  const file = write(path.join(tmp(), 'mcp.json'), bad);
  assert.throws(() => installJson(file, ['mcpServers', NAME], ENTRY), /not valid JSON, left untouched/);
  assert.throws(() => removeJson(file, ['mcpServers', NAME]), /left untouched/);
  assert.equal(read(file), bad);
  assert.deepEqual(fs.readdirSync(path.dirname(file)), ['mcp.json']);   // no temp file left behind
});

test('JSON with comments (Zed): comments and trailing commas survive, remove restores the text', () => {
  const before = '// Zed settings\n{\n  // look\n  "theme": "One Dark", /* inline */\n  "context_servers": {\n    // mine\n    "other": { "command": "x", "args": [], },\n  },\n}\n';
  const out = setEntry(before, ['context_servers', NAME], { command: 'python3', args: ['/app/server.py'], env: {} });
  for (const c of ['// Zed settings', '// look', '/* inline */', '// mine']) assert.ok(out.includes(c), c);
  const v = parseJsonc(out).value;
  assert.deepEqual(v.context_servers.other, { command: 'x', args: [] });
  assert.equal(v.context_servers[NAME].command, 'python3');
  assert.equal(removeEntry(out, ['context_servers', NAME]), before);
  // no "context_servers" yet: it is added, and taken away again with its entry
  const bare = '// c\n{\n  "theme": "x"\n}\n';
  const added = setEntry(bare, ['context_servers', NAME], { command: 'python3' });
  assert.deepEqual(parseJsonc(added).value, { context_servers: { [NAME]: { command: 'python3' } }, theme: 'x' });
  assert.equal(removeEntry(added, ['context_servers', NAME]), bare);
});

test('JSON: strict files stay strict, odd shapes are refused', () => {
  const one = '{"mcpServers":{"a":{"command":"x"}}}';
  const out = setEntry(one, ['mcpServers', NAME], ENTRY);
  assert.deepEqual(JSON.parse(out), { mcpServers: { [NAME]: ENTRY, a: { command: 'x' } } });
  assert.deepEqual(JSON.parse(removeEntry(out, ['mcpServers', NAME])), JSON.parse(one));
  const last = '{\n  "a": 1,\n  "x": {\n    "k": 1\n  }\n}\n';
  assert.equal(removeEntry(last, ['x']), '{\n  "a": 1\n}\n');
  assert.throws(() => setEntry('[1, 2]', ['mcpServers', NAME], ENTRY), /not an object/);
  assert.throws(() => setEntry('{"mcpServers": 3}', ['mcpServers', NAME], ENTRY), /not an object/);
  assert.equal(removeEntry('{"mcpServers": 3}', ['mcpServers', NAME]), null);
});

test('Codex TOML: added as a table, "already" on a second run, remove restores the file, bad TOML untouched', () => {
  const py = ['python3'];
  const before = 'model = "gpt-5"\n\n[mcp_servers.other]\ncommand = "npx"\nargs = ["-y", "x"]\n\n[projects."/home/a"]\ntrust_level = "trusted"\n';
  const file = write(path.join(tmp(), 'config.toml'), before);
  const server = { command: 'python3', args: ['/app/server.py'] };
  assert.equal(installCodex(file, server, py), 'installed');
  assert.ok(read(file).startsWith(before));
  assert.match(read(file), /\[mcp_servers\.exposure-traces\]\ncommand = "python3"\nargs = \["\/app\/server\.py"\]\n$/);
  assert.equal(installCodex(file, server, py), 'already');
  assert.equal(installCodex(file, { ...server, args: ['/moved/server.py'] }, py), 'updated');
  assert.equal(read(file).match(/exposure-traces/g).length, 1);
  assert.equal(removeCodex(file, py), true);
  assert.equal(read(file), before);
  assert.equal(removeCodex(file, py), false);
  // without tomllib (python = null) the text path gives the same result
  assert.equal(installCodex(file, server, null), 'installed');
  assert.equal(installCodex(file, server, null), 'already');
  assert.equal(removeCodex(file, null), true);
  assert.equal(read(file), before);
  // ours in the middle of the file
  const mid = 'a = 1\n\n[mcp_servers.exposure-traces]\ncommand = "old"\n\n[mcp_servers.exposure-traces.env]\nX = "1"\n\n[z]\nb = 2\n';
  fs.writeFileSync(file, mid);
  assert.equal(removeCodex(file, py), true);
  assert.equal(read(file), 'a = 1\n\n[z]\nb = 2\n');

  const bad = 'model = \n[[[\n';
  fs.writeFileSync(file, bad);
  const hasTomllib = (() => { try { installCodex(file, server, py); return false; } catch { return true; } })();
  if (hasTomllib) assert.equal(read(file), bad);   // Python older than 3.11 cannot check TOML
});

function fakeHome() {
  const home = tmp();
  write(path.join(home, '.codex', 'config.toml'), 'model = "gpt-5"\n');
  write(path.join(home, '.copilot', 'mcp-config.json'), '{\n  "mcpServers": {\n    "playwright": { "type": "local", "command": "npx", "args": ["@playwright/mcp@latest"], "tools": ["*"] }\n  }\n}\n');
  write(path.join(home, '.config', 'Code', 'User', 'mcp.json'), '{\n\t"servers": {\n\t\t"github": { "type": "http", "url": "https://api.githubcopilot.com/mcp" }\n\t}\n}\n');
  write(path.join(home, '.config', 'zed', 'settings.json'), '// Zed settings\n{\n  "theme": "One Dark", // mine\n}\n');
  write(path.join(home, '.config', 'opencode', 'opencode.json'), '{\n  "$schema": "https://opencode.ai/config.json"\n}\n');
  write(path.join(home, '.cursor', 'mcp.json'), '{"mcpServers": {"ctx": {"command": "npx", "args": ["-y", "c7"]}}}\n');
  return home;
}
const snapshot = (dir) => Object.fromEntries(fs.readdirSync(dir, { recursive: true }).map(String).sort()
  .filter((f) => fs.statSync(path.join(dir, f)).isFile()).map((f) => [f, read(path.join(dir, f))]));

test('agents: each one gets its documented shape; a second run is "already"; remove restores every file', () => {
  const home = fakeHome(), before = snapshot(home);
  const ctx = { home, env: { PATH: '' }, platform: 'linux', python: ['python3'], opencodeMajor: 2, server: { command: 'python3', args: ['/app/server.py'] } };
  const list = agents(ctx).filter((a) => a.detected);
  assert.deepEqual(list.map((a) => a.name), ['Codex', 'Copilot CLI', 'Visual Studio Code', 'Zed', 'OpenCode', 'Cursor']);
  assert.deepEqual(list.map((a) => a.install()), Array(6).fill('installed'));
  assert.deepEqual(list.map((a) => a.install()), Array(6).fill('already'));

  const j = (...p) => parseJsonc(read(path.join(home, ...p))).value;
  const copilot = j('.copilot', 'mcp-config.json').mcpServers;
  assert.deepEqual(copilot[NAME], { type: 'stdio', command: 'python3', args: ['/app/server.py'], tools: ['*'] });
  assert.equal(copilot.playwright.command, 'npx');
  const code = j('.config', 'Code', 'User', 'mcp.json').servers;
  assert.deepEqual(code[NAME], { type: 'stdio', command: 'python3', args: ['/app/server.py'] });
  assert.equal(code.github.type, 'http');
  assert.deepEqual(j('.config', 'zed', 'settings.json'), { context_servers: { [NAME]: { command: 'python3', args: ['/app/server.py'], env: {} } }, theme: 'One Dark' });
  assert.ok(read(path.join(home, '.config', 'zed', 'settings.json')).includes('// mine'));
  assert.deepEqual(j('.config', 'opencode', 'opencode.json').mcp, { servers: { [NAME]: { type: 'local', command: ['python3', '/app/server.py'] } } });
  const cursor = j('.cursor', 'mcp.json').mcpServers;
  assert.deepEqual(cursor[NAME], { type: 'stdio', command: 'python3', args: ['/app/server.py'] });
  assert.equal(cursor.ctx.command, 'npx');
  assert.match(read(path.join(home, '.codex', 'config.toml')), /^model = "gpt-5"\n\n\[mcp_servers\.exposure-traces\]\n/);

  assert.deepEqual(list.map((a) => a.remove()), [true, true, true, true, true, true]);
  assert.deepEqual(snapshot(home), before);

  // OpenCode v1 keeps servers directly under "mcp"; an agent that is not on the machine is not listed
  const v1 = agents({ ...ctx, opencodeMajor: 1 }).find((a) => a.name === 'OpenCode');
  v1.install();
  assert.deepEqual(j('.config', 'opencode', 'opencode.json').mcp, { [NAME]: { type: 'local', command: ['python3', '/app/server.py'] } });
  assert.deepEqual(agents({ ...ctx, home: tmp() }).filter((a) => a.detected), []);
});

// ---------------------------------------------------------------- the wizard itself, end to end

function runWizard(args, env) {
  return new Promise((resolve) => {
    const p = spawn(process.execPath, [WIZARD, ...args], { env, stdio: ['ignore', 'pipe', 'pipe'] });
    let out = '';
    p.stdout.on('data', (d) => { out += d; });
    p.stderr.on('data', (d) => { out += d; });
    p.on('close', (code) => resolve({ code, out }));
  });
}

test('wizard end to end: temp HOME, a fake claude, and a local server playing the connect page', { skip: process.platform === 'win32' }, async () => {
  const home = fakeHome(), before = snapshot(home), bin = tmp();
  // a fake `claude` that remembers whether the plugin is installed
  write(path.join(bin, 'claude'), `#!/bin/sh
echo "$*" >> "${bin}/claude.log"
case "$*" in
  "plugin list --json") if [ -f "${bin}/on" ]; then echo '[{"id":"member-traces@exposure-ai"}]'; else echo '[]'; fi ;;
  "plugin marketplace list --json") echo '[]' ;;
  "plugin install member-traces@exposure-ai") touch "${bin}/on" ;;
  "plugin uninstall member-traces@exposure-ai") rm -f "${bin}/on" ;;
esac
`);
  // a fake browser: it just follows the link, as a signed-in member pressing Connect would
  write(path.join(bin, 'browser'), `#!${process.execPath}\nfetch(process.argv[2]).then((r) => r.text());\n`);
  for (const f of ['claude', 'browser']) fs.chmodSync(path.join(bin, f), 0o755);

  const TOKEN = 'exp_live_test_0123456789abcdef';
  const seen = [];
  const connect = http.createServer((req, res) => {   // plays https://exposureai.org/traces/connect
    const u = new URL(req.url, 'http://x');
    seen.push(u.pathname);
    res.writeHead(302, { location: `http://127.0.0.1:${u.searchParams.get('port')}/cb?state=${u.searchParams.get('state')}&token=${TOKEN}` });
    res.end();
  });
  await new Promise((r) => connect.listen(0, '127.0.0.1', r));
  const mt = path.join(home, '.local', 'share', 'member-traces');
  const env = {
    HOME: home, PATH: `${bin}:/usr/bin:/bin`, BROWSER: path.join(bin, 'browser'),
    MT_API: `http://127.0.0.1:${connect.address().port}`, MT_LOGIN_WAIT: '20', NO_COLOR: '1',
  };
  try {
    const first = await runWizard(['add', '--install-only'], env);
    if (process.env.MT_SHOW_SCREEN) console.log(first.out);
    assert.equal(first.code, 0, first.out);
    assert.match(first.out, /The Exposure Traces MCP is ready in 7 coding agents/);
    assert.match(first.out, /✓ Claude Code\s+plugin \+ MCP\s+Installed/);
    for (const a of ['Codex', 'Copilot CLI', 'Visual Studio Code', 'Zed', 'OpenCode', 'Cursor']) assert.match(first.out, new RegExp(`✓ ${a}\\s+MCP\\s+Installed`));
    assert.match(first.out, /✓ Signed in/);
    assert.ok(!first.out.includes(TOKEN), 'the token is never printed');
    assert.deepEqual(seen, ['/traces/connect']);
    assert.equal(read(path.join(mt, 'token')), TOKEN);
    assert.equal(fs.statSync(path.join(mt, 'token')).mode & 0o777, 0o600);
    for (const f of ['server.py', 'cli.py', 'mt/__main__.py', 'wizard/wizard.mjs', 'skills/donate/SKILL.md']) assert.ok(fs.existsSync(path.join(mt, 'app', f)), f);
    assert.deepEqual(JSON.parse(read(path.join(home, '.cursor', 'mcp.json'))).mcpServers[NAME].args, [path.join(mt, 'app', 'server.py')]);
    assert.match(read(path.join(bin, 'claude.log')), /plugin marketplace add Exposure-AI-Community\/member-traces\nplugin install member-traces@exposure-ai/);

    const second = await runWizard(['add', '--install-only'], env);
    if (process.env.MT_SHOW_SCREEN) console.log(second.out);
    assert.equal(second.code, 0, second.out);
    assert.equal(second.out.match(/Already installed/g).length, 7);
    assert.match(second.out, /✓ Already signed in/);
    assert.deepEqual(seen, ['/traces/connect']);   // no second sign-in

    const removed = await runWizard(['remove'], env);
    if (process.env.MT_SHOW_SCREEN) console.log(removed.out);
    assert.equal(removed.code, 0, removed.out);
    assert.equal(removed.out.match(/Removed/g).length, 7);
    assert.ok(fs.existsSync(path.join(mt, 'token')) && fs.existsSync(path.join(mt, 'app')));
    fs.rmSync(path.join(home, '.local'), { recursive: true });
    assert.deepEqual(snapshot(home), before);
  } finally {
    connect.close();
  }
});

test('wizard: no browser and no terminal means not signed in, but the install still ends with exit 0', { skip: process.platform === 'win32' }, async () => {
  const home = tmp();
  fs.mkdirSync(path.join(home, '.cursor'));
  const r = await runWizard([], { HOME: home, PATH: '/usr/bin:/bin', MT_API: 'http://127.0.0.1:9', NO_COLOR: '1' });
  assert.equal(r.code, 0, r.out);
  assert.match(r.out, /ready in 1 coding agent\n/);
  assert.match(r.out, /No browser on this machine/);
  assert.match(r.out, /Not signed in yet/);
  assert.ok(!fs.existsSync(path.join(home, '.local', 'share', 'member-traces', 'token')));
});
