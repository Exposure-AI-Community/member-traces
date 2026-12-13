// Config-file editing for the install wizard: one MCP entry in, one out, the rest of the file untouched.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { isDeepStrictEqual } from 'node:util';

export const NAME = 'exposure-traces';

// ---------------------------------------------------------------- JSON with comments

/** Parse JSON that may hold comments and trailing commas. Returns a node tree with text positions. */
export function parseJsonc(text) {
  let i = 0;
  const fail = (m) => { throw new SyntaxError(`${m} at offset ${i}`); };
  const ws = () => {
    for (;;) {
      const c = text[i];
      if (c === ' ' || c === '\t' || c === '\n' || c === '\r' || c === '\uFEFF') i++;
      else if (c === '/' && text[i + 1] === '/') { while (i < text.length && text[i] !== '\n') i++; }
      else if (c === '/' && text[i + 1] === '*') {
        const e = text.indexOf('*/', i + 2);
        if (e < 0) fail('comment never closed');
        i = e + 2;
      } else return;
    }
  };
  const str = () => {
    const s = i++;
    while (i < text.length && text[i] !== '"') {
      if (text[i] === '\n') fail('line break in string');
      i += text[i] === '\\' ? 2 : 1;
    }
    if (i >= text.length) fail('string never closed');
    return JSON.parse(text.slice(s, ++i));
  };
  const put = (o, k, v) => Object.defineProperty(o, k, { value: v, enumerable: true, writable: true, configurable: true });
  const value = () => {
    ws();
    const start = i, c = text[i];
    if (c === '{') {
      i++;
      const members = [], v = {};
      for (;;) {
        ws();
        if (text[i] === '}') { i++; break; }
        if (text[i] !== '"') fail('expected a key');
        const keyStart = i, key = str();
        ws();
        if (text[i] !== ':') fail('expected ":"');
        i++;
        const node = value();
        members.push({ key, keyStart, node });
        put(v, key, node.value);
        ws();
        if (text[i] === ',') { i++; continue; }
        if (text[i] === '}') { i++; break; }
        fail('expected "," or "}"');
      }
      return { start, end: i, value: v, members };
    }
    if (c === '[') {
      i++;
      const v = [];
      for (;;) {
        ws();
        if (text[i] === ']') { i++; break; }
        v.push(value().value);
        ws();
        if (text[i] === ',') { i++; continue; }
        if (text[i] === ']') { i++; break; }
        fail('expected "," or "]"');
      }
      return { start, end: i, value: v };
    }
    if (c === '"') return { start, value: str(), end: i };
    const re = /-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null/y;
    re.lastIndex = i;
    const m = re.exec(text);
    if (!m) fail('unexpected character');
    i += m[0].length;
    return { start, end: i, value: JSON.parse(m[0]) };
  };
  const root = value();
  ws();
  if (i < text.length) fail('text after the end');
  return root;
}

const isStrict = (text) => { try { JSON.parse(text); return true; } catch { return false; } };
const nest = (keys, value) => keys.reduceRight((v, k) => ({ [k]: v }), value);
const member = (node, key) => node.members && [...node.members].reverse().find((m) => m.key === key);

function checked(before, after, expected) {
  // The edit is text surgery, so prove it: the new text must parse to exactly the value we meant.
  const ok = isDeepStrictEqual(parseJsonc(after).value, expected) && (!isStrict(before) || isStrict(after));
  if (!ok) throw new Error('could not edit the file safely');
  return after;
}

/** Text of `text` with `keys` (a path of object keys) set to `value`; everything else, comments included, stays. */
export function setEntry(text, keys, value) {
  if (!text.trim()) return JSON.stringify(nest(keys, value), null, 2) + '\n';
  const root = parseJsonc(text);
  if (!root.members) throw new Error('top level is not an object');
  const lineStart = (pos) => text.lastIndexOf('\n', pos - 1) + 1;
  const ownLineIndent = (pos) => { const pre = text.slice(lineStart(pos), pos); return /^[ \t]*$/.test(pre) ? pre : null; };
  const render = (v, indent) => JSON.stringify(v, null, 2).replace(/\n/g, '\n' + indent);
  const expected = structuredClone(root.value);
  let node = root, at = expected;
  for (let d = 0; d < keys.length; d++) {
    const last = d === keys.length - 1, m = member(node, keys[d]);
    if (m && !last) {
      if (!m.node.members) throw new Error(`"${keys[d]}" is not an object`);
      node = m.node; at = at[keys[d]];
      continue;
    }
    const sub = nest(keys.slice(d + 1), value);
    at[keys[d]] = sub;
    if (m) {  // the entry is there: replace its value
      const out = text.slice(0, m.node.start) + render(sub, ownLineIndent(m.keyStart) ?? '') + text.slice(m.node.end);
      return checked(text, out, expected);
    }
    // not there: add it as the first member, which leaves every comment where it was
    const first = node.members[0];
    const braceIndent = /^[ \t]*/.exec(text.slice(lineStart(node.start)))[0];
    const indent = first ? ownLineIndent(first.keyStart) : braceIndent + '  ';
    const ins = indent === null ? `${JSON.stringify(keys[d])}: ${JSON.stringify(sub)}, `   // a one-line object stays one line
      : `\n${indent}${JSON.stringify(keys[d])}: ${render(sub, indent)}` + (first ? ',' : '\n' + braceIndent);
    return checked(text, text.slice(0, node.start + 1) + ins + text.slice(node.start + 1), expected);
  }
}

/** Text of `text` without the entry at `keys` (and without containers this leaves empty); null when it is not there. */
export function removeEntry(text, keys) {
  const root = parseJsonc(text);
  let node = root;
  for (const k of keys.slice(0, -1)) { node = member(node, k)?.node; if (!node?.members) return null; }
  const m = member(node, keys.at(-1));
  if (!m) return null;
  const expected = structuredClone(root.value);
  delete keys.slice(0, -1).reduce((o, k) => o[k], expected)[keys.at(-1)];
  let s = m.keyStart, e = m.node.end;
  const comma = /^\s*,/.exec(text.slice(e));
  if (comma) {
    e += comma[0].length;
    const ls = text.lastIndexOf('\n', s - 1) + 1, nl = /^[ \t]*\r?\n/.exec(text.slice(e));
    if (nl && /^[ \t]*$/.test(text.slice(ls, s))) { s = ls; e += nl[0].length; }  // it had lines of its own
    else if (!nl) e += /^[ \t]*/.exec(text.slice(e))[0].length;
  } else {
    const before = /,\s*$/.exec(text.slice(node.start, s));
    if (before) s = node.start + before.index;
  }
  let out = text.slice(0, s) + text.slice(e);
  if (node.members.length === 1) {
    const inner = text.slice(node.start + 1, s) + text.slice(e, node.end - 1);
    if (!inner.trim()) out = text.slice(0, node.start + 1) + text.slice(node.end - 1);  // "{   }" -> "{}"
  }
  out = checked(text, out, expected);
  if (node.members.length === 1 && keys.length > 1) return removeEntry(out, keys.slice(0, -1)) ?? out;
  return out;
}

// ---------------------------------------------------------------- files

const read = (file) => { try { return fs.readFileSync(file, 'utf8'); } catch (e) { if (e.code === 'ENOENT') return null; throw e; } };

/** Write through a temp file and a rename, so a crash never leaves half a config. Follows a symlinked config. */
export function atomicWrite(file, text) {
  let target = file, mode = 0o644;
  try { target = fs.realpathSync(file); mode = fs.statSync(target).mode & 0o777; } catch { /* new file */ }
  fs.mkdirSync(path.dirname(target), { recursive: true });
  const tmp = `${target}.tmp-${process.pid}`;
  fs.writeFileSync(tmp, text, { mode });
  fs.renameSync(tmp, target);
}

const parsed = (file, text) => {
  try { return parseJsonc(text); } catch { throw new Error(`${path.basename(file)} is not valid JSON, left untouched`); }
};
const sameServer = (a, b) => !!a && typeof a === 'object' && isDeepStrictEqual(a.command, b.command) && isDeepStrictEqual(a.args, b.args);
const dig = (v, keys) => keys.reduce((o, k) => (o && typeof o === 'object' ? o[k] : undefined), v);

/** Put `entry` at `keys` in a JSON config file. Returns 'installed', 'updated' or 'already'. */
export function installJson(file, keys, entry) {
  const text = read(file) ?? '';
  const cur = text.trim() ? dig(parsed(file, text).value, keys) : undefined;
  if (sameServer(cur, entry)) return 'already';
  atomicWrite(file, setEntry(text, keys, entry));
  return cur === undefined ? 'installed' : 'updated';
}

/** Take the entry at `keys` out of a JSON config file. Returns whether it was there. */
export function removeJson(file, keys) {
  const text = read(file);
  if (!text?.trim()) return false;
  parsed(file, text);
  const out = removeEntry(text, keys);
  if (out === null) return false;
  atomicWrite(file, out);
  return true;
}

// ---------------------------------------------------------------- Codex (TOML)

const TOML_HEAD = new RegExp(`^\\s*\\[\\s*mcp_servers\\s*\\.\\s*["']?${NAME}["']?\\s*(\\.[^\\]]*)?\\]`);
const tomlBlock = (s) => `[mcp_servers.${NAME}]\ncommand = ${JSON.stringify(s.command)}\nargs = [${s.args.map((a) => JSON.stringify(a)).join(', ')}]\n`;

/** Ask Python's tomllib (3.11+) about a TOML text: {entry} | {error} | null when tomllib is not there. */
function tomlInfo(text, python) {
  const code = 'import sys,json\ntry:\n import tomllib\nexcept ImportError:\n print("null"); sys.exit(0)\n'
    + 'try:\n d=tomllib.loads(sys.stdin.buffer.read().decode("utf-8"))\nexcept Exception as e:\n print(json.dumps({"error":str(e)})); sys.exit(0)\n'
    + `s=d.get("mcp_servers"); s=s.get(${JSON.stringify(NAME)}) if isinstance(s,dict) else None\nprint(json.dumps({"entry":s},default=str))\n`;
  if (!python) return null;
  const r = spawnSync(python[0], [...python.slice(1), '-c', code], { input: text, encoding: 'utf8' });
  try { return r.status === 0 ? JSON.parse(r.stdout) : null; } catch { return null; }
}

function stripToml(text) {
  const lines = text.split('\n');
  const h = lines.findIndex((l) => TOML_HEAD.test(l));
  if (h < 0) return null;
  let e = h + 1;
  while (e < lines.length && (TOML_HEAD.test(lines[e]) || !/^\s*\[/.test(lines[e]))) e++;
  const atEnd = e === lines.length;
  while (!atEnd && e > h + 1 && !lines[e - 1].trim()) e--;       // keep the blank line before the next table
  const s = h > 0 && !lines[h - 1].trim() ? h - 1 : h;           // drop the blank line we put before ours
  lines.splice(s, e - s);
  if (atEnd && lines.length && lines.at(-1) !== '') lines.push('');
  return lines.join('\n');
}

export function installCodex(file, server, python) {
  let text = read(file) ?? '';
  const info = tomlInfo(text, python);
  if (info?.error) throw new Error('config.toml is not valid TOML, left untouched');
  const has = info ? info.entry != null : text.split('\n').some((l) => TOML_HEAD.test(l));
  if (has) {
    if (info ? sameServer(info.entry, server) : text.includes(tomlBlock(server))) return 'already';
    text = stripToml(text);
    if (text === null) throw new Error(`${NAME} is set in a form I cannot edit; change it by hand`);
  }
  const out = text + (text && !text.endsWith('\n') ? '\n' : '') + (text.trim() ? '\n' : '') + tomlBlock(server);
  const after = tomlInfo(out, python);
  if (after && !sameServer(after.entry, server)) throw new Error('could not edit config.toml safely');
  atomicWrite(file, out);
  return has ? 'updated' : 'installed';
}

export function removeCodex(file, python) {
  const text = read(file);
  if (text === null) return false;
  if (tomlInfo(text, python)?.error) throw new Error('config.toml is not valid TOML, left untouched');
  const out = stripToml(text);
  if (out === null) return false;
  if (tomlInfo(out, python)?.error) throw new Error('could not edit config.toml safely');
  atomicWrite(file, out);
  return true;
}

// ---------------------------------------------------------------- the agents

export function which(cmd, env = process.env, platform = process.platform) {
  const exts = platform === 'win32' ? (env.PATHEXT || '.EXE;.CMD;.BAT').split(';') : [''];
  for (const dir of (env.PATH || env.Path || '').split(path.delimiter)) {
    for (const ext of exts) {
      const p = path.join(dir, cmd + ext);
      try { if (dir && fs.statSync(p).isFile()) return p; } catch { /* next */ }
    }
  }
  return null;
}

/**
 * Every agent the wizard knows (Claude Code is handled by its own CLI, in wizard.mjs).
 * ctx: { server: {command, args}, home?, env?, platform?, python?, opencodeMajor? }
 * Each agent: { name, detected, install() -> state, remove() -> bool, snippet? }
 */
export function agents(ctx) {
  const env = ctx.env ?? process.env, platform = ctx.platform ?? process.platform, home = ctx.home ?? os.homedir();
  const { command, args } = ctx.server;
  const has = (cmd) => !!which(cmd, env, platform);
  const dir = (p) => fs.existsSync(p);
  const win = platform === 'win32', mac = platform === 'darwin';
  const appData = env.APPDATA || path.join(home, 'AppData', 'Roaming');
  const xdg = env.XDG_CONFIG_HOME || path.join(home, '.config');

  // A plain JSON agent: one or more (file, key path, entry) targets.
  const json = (name, detected, targets) => ({
    name, detected, kind: 'MCP',
    install() {
      const states = targets.map((t) => installJson(t.file, t.keys, t.entry));
      return states.find((s) => s !== 'already') ?? 'already';
    },
    remove() {
      let any = false;
      for (const t of targets) for (const keys of [t.keys, ...(t.alsoRemove ?? [])]) any = removeJson(t.file, keys) || any;
      return any;
    },
    snippet: () => `${targets[0].file}\n${JSON.stringify(nest(targets[0].keys, targets[0].entry), null, 2)}`,
  });

  // GitHub Copilot CLI: ~/.copilot/mcp-config.json (or $COPILOT_HOME), top-level "mcpServers", "type": "stdio", "tools": ["*"].
  // https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers
  // VS Code's Copilot harness reads the same file:
  // https://code.visualstudio.com/docs/copilot/reference/mcp-configuration
  const copilotHome = env.COPILOT_HOME || path.join(home, '.copilot');
  const copilot = { file: path.join(copilotHome, 'mcp-config.json'), keys: ['mcpServers', NAME], entry: { type: 'stdio', command, args, tools: ['*'] } };

  // Visual Studio Code: user-profile mcp.json beside settings.json, top-level "servers", "type": "stdio".
  // https://code.visualstudio.com/docs/copilot/reference/mcp-configuration (format; that page calls this file the
  // editor-managed one of the deprecated Local harness and ~/.copilot/mcp-config.json the native one, so we write both)
  // https://code.visualstudio.com/docs/configure/settings (the User folder per OS)
  const codeUser = win ? path.join(appData, 'Code', 'User')
    : mac ? path.join(home, 'Library', 'Application Support', 'Code', 'User')
      : path.join(home, '.config', 'Code', 'User');

  // Zed: "context_servers" in settings.json (JSON with comments), entry { command, args, env }.
  // https://zed.dev/docs/ai/mcp   paths: https://zed.dev/docs/configuring-zed
  const zedDir = win ? path.join(appData, 'Zed') : path.join(xdg, 'zed');

  // OpenCode: global ~/.config/opencode/opencode.json(c); entry { type: "local", command: [exe, ...args] }.
  // v2 puts servers under "mcp.servers", v1 put them directly under "mcp".
  // https://opencode.ai/docs/mcp-servers/   https://opencode.ai/docs/config/
  const ocDir = path.join(xdg, 'opencode');
  const ocFile = ['opencode.json', 'opencode.jsonc'].map((f) => path.join(ocDir, f)).find(dir) ?? path.join(ocDir, 'opencode.json');
  let ocV2 = ctx.opencodeMajor ? ctx.opencodeMajor >= 2 : true;
  if (!ctx.opencodeMajor) {
    try {
      const mcp = parseJsonc(read(ocFile) ?? '{}').value.mcp ?? {};
      const v1 = Object.entries(mcp).some(([k, v]) => k !== 'servers' && v && typeof v === 'object' && 'type' in v);
      ocV2 = !v1 || (!!mcp.servers && typeof mcp.servers === 'object' && !('type' in mcp.servers));
    } catch { /* install() reports the bad file */ }
  }
  const ocKeys = { v2: ['mcp', 'servers', NAME], v1: ['mcp', NAME] };

  // Codex CLI: ~/.codex/config.toml (or $CODEX_HOME), table [mcp_servers.<name>] with command and args.
  // https://developers.openai.com/codex/mcp
  const codexFile = path.join(env.CODEX_HOME || path.join(home, '.codex'), 'config.toml');

  return [
    {
      name: 'Codex', kind: 'MCP', detected: has('codex') || dir(path.dirname(codexFile)),
      install: () => installCodex(codexFile, { command, args }, ctx.python),
      remove: () => removeCodex(codexFile, ctx.python),
      snippet: () => `${codexFile}\n${tomlBlock({ command, args })}`,
    },
    json('Copilot CLI', has('copilot') || dir(copilotHome), [copilot]),
    json('Visual Studio Code', has('code') || dir(codeUser), [
      { file: path.join(codeUser, 'mcp.json'), keys: ['servers', NAME], entry: { type: 'stdio', command, args } },
      copilot,
    ]),
    json('Zed', has('zed') || has('zeditor') || dir(zedDir), [
      { file: path.join(zedDir, 'settings.json'), keys: ['context_servers', NAME], entry: { command, args, env: {} } },
    ]),
    {
      ...json('OpenCode', has('opencode') || dir(ocDir), [
        { file: ocFile, keys: ocV2 ? ocKeys.v2 : ocKeys.v1, alsoRemove: [ocV2 ? ocKeys.v1 : ocKeys.v2], entry: { type: 'local', command: [command, ...args] } },
      ]),
      install() {  // "command" here is one array, so the generic same-server test does not apply
        const t = { keys: ocV2 ? ocKeys.v2 : ocKeys.v1, entry: { type: 'local', command: [command, ...args] } };
        const text = read(ocFile) ?? '';
        const cur = text.trim() ? dig(parsed(ocFile, text).value, t.keys) : undefined;
        if (cur && isDeepStrictEqual(cur.command, t.entry.command)) return 'already';
        atomicWrite(ocFile, setEntry(text, t.keys, t.entry));
        return cur === undefined ? 'installed' : 'updated';
      },
    },
    // Cursor: ~/.cursor/mcp.json, top-level "mcpServers", entry { type: "stdio", command, args }.
    // https://cursor.com/docs/context/mcp
    json('Cursor', has('cursor') || dir(path.join(home, '.cursor')), [
      { file: path.join(home, '.cursor', 'mcp.json'), keys: ['mcpServers', NAME], entry: { type: 'stdio', command, args } },
    ]),
  ];
}
