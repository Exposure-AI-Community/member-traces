#!/usr/bin/env node
// Exposure Traces install wizard: npx -y github:Exposure-AI-Community/member-traces [add|remove|login|run]
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import http from 'node:http';
import crypto from 'node:crypto';
import { spawn, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { agents, which } from './config.mjs';
import { header } from './star.mjs';

const PKG_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const PKG = JSON.parse(fs.readFileSync(path.join(PKG_ROOT, 'package.json'), 'utf8'));
const NPX = 'npx -y github:Exposure-AI-Community/member-traces';
const REPO = 'Exposure-AI-Community/member-traces', MARKET = 'exposure-ai', PLUGIN = `member-traces@${MARKET}`;
const WIN = process.platform === 'win32';

const color = process.stdout.isTTY && !process.env.NO_COLOR;
const paint = (code) => (s) => (color ? `\x1b[${code}m${s}\x1b[0m` : s);
const bold = paint(1), dim = paint(2), green = paint(32), red = paint(31), yellow = paint(33);
// Lines go through the header once it is up, so its star knows how far below it they are.
let head = null;
const say = (s = '') => (head ? head.line(s) : process.stdout.write(s + '\n'));
const BAR = (left, right) => {
  const w = Math.min(process.stdout.columns || 80, 100), gap = Math.max(1, w - left.length - right.length - 2);
  const text = ` ${left}${' '.repeat(gap)}${right} `;
  return color ? `\x1b[48;2;3;57;166m\x1b[1;97m${text}\x1b[0m` : text;
};
/** The banner and the turning star. Animated only on a real terminal. */
function banner(sub) {
  process.stdout.write(BAR(`Exposure Traces v${PKG.version}`, 'exposureai.org') + '\n\n');
  head = header(process.stdout, ['', bold('Exposure Traces'), dim(sub), '', dim('Your chats are anonymized on this computer.'), dim('Only the anonymized copy is uploaded, for members who gave theirs.')], { animate: color && process.stdin.isTTY !== false });
  head.line();
  return head;
}

const mtHome = () => process.env.MT_HOME || path.join(os.homedir(), '.local', 'share', 'member-traces');
const tokenFile = () => path.join(mtHome(), 'token');
const appDir = () => path.join(mtHome(), 'app');

/** The Python to run the tool with, as an argv prefix: ['python3'], ['py', '-3'] or ['python']. */
function findPython() {
  let old = null;
  for (const cmd of [['python3'], ...(WIN ? [['py', '-3']] : []), ['python']]) {
    const r = spawnSync(cmd[0], [...cmd.slice(1), '--version'], { encoding: 'utf8' });
    const m = /Python (\d+)\.(\d+)/.exec(`${r.stdout || ''}${r.stderr || ''}`);
    if (!m) continue;
    if (+m[1] > 3 || (+m[1] === 3 && +m[2] >= 9)) return { cmd };
    old = `${m[1]}.${m[2]}`;
  }
  return { cmd: null, old };
}

function needPython() {
  const py = findPython();
  if (py.cmd) return py.cmd;
  say(red(py.old ? `Python ${py.old} is too old: Exposure Traces needs Python 3.9 or newer.` : 'Python is not installed: Exposure Traces needs Python 3.9 or newer.'));
  say('Install it from https://www.python.org/downloads/ and run this again.');
  process.exit(1);
}

/** npx runs from a cache that can vanish, so the tool gets a copy of its own under MT_HOME/app. */
function copyApp() {
  const dest = appDir();
  const real = (p) => { try { return fs.realpathSync(p); } catch { return p; } };
  if (real(PKG_ROOT) === real(dest)) return dest;
  const tmp = `${dest}.new-${process.pid}`;
  fs.rmSync(tmp, { recursive: true, force: true });
  fs.mkdirSync(tmp, { recursive: true });
  for (const f of ['package.json', ...PKG.files]) {
    const src = path.join(PKG_ROOT, f);
    if (fs.existsSync(src)) fs.cpSync(src, path.join(tmp, f), { recursive: true, filter: (p) => !p.includes('__pycache__') });
  }
  fs.rmSync(dest, { recursive: true, force: true });
  fs.renameSync(tmp, dest);
  return dest;
}

// Claude Code: the plugin (which carries the MCP server and the skill), through its own CLI.
// https://code.claude.com/docs/en/plugins/cli-reference  (subcommands checked against `claude plugin --help` here)
function claudeAgent() {
  const bin = which('claude');
  const run = (...a) => spawnSync(bin, a, { encoding: 'utf8', timeout: 180000, shell: WIN && /\.(cmd|bat)$/i.test(bin) });
  const listed = (args, test) => { try { return JSON.parse(run(...args, '--json').stdout).some(test); } catch { return false; } };
  const installed = () => listed(['plugin', 'list'], (p) => p.id === PLUGIN);
  const hasMarket = () => listed(['plugin', 'marketplace', 'list'], (m) => m.name === MARKET);
  const must = (...a) => {
    const r = run(...a);
    if (r.status !== 0) throw new Error((`${r.stderr || ''}${r.stdout || ''}`.trim().split('\n').pop() || `claude ${a.join(' ')} failed`).slice(0, 120));
  };
  return {
    name: 'Claude Code', kind: 'plugin + MCP', detected: !!bin,
    install() {
      if (installed()) {
        run('plugin', 'marketplace', 'update', MARKET);
        run('plugin', 'update', PLUGIN);
        return 'already';
      }
      if (!hasMarket()) must('plugin', 'marketplace', 'add', REPO);
      must('plugin', 'install', PLUGIN);
      return 'installed';
    },
    remove() {
      const was = installed();
      if (was) must('plugin', 'uninstall', PLUGIN);
      if (hasMarket()) run('plugin', 'marketplace', 'remove', MARKET);
      return was;
    },
  };
}

function allAgents(python) {
  let opencodeMajor = null;
  if (which('opencode')) {
    const r = spawnSync('opencode', ['--version'], { encoding: 'utf8', timeout: 15000, shell: WIN });
    opencodeMajor = +(/(\d+)\.\d+/.exec(r.stdout || '')?.[1] ?? 0) || null;
  }
  const py = python ?? ['python3'];
  const server = { command: py[0], args: [...py.slice(1), path.join(appDir(), 'server.py')] };
  return [claudeAgent(), ...agents({ server, python, opencodeMajor })].filter((a) => a.detected);
}

function rows(list) {
  const w = Math.max(...list.map((r) => r.name.length));
  for (const r of list) say(`  ${r.ok ? green('✓') : red('✗')} ${r.name.padEnd(w)} ${dim(r.kind.padEnd(14))} ${r.ok ? r.text : red(r.text)}`);
}

// ---------------------------------------------------------------- sign in

function saveToken(tok) {
  fs.mkdirSync(mtHome(), { recursive: true });
  fs.writeFileSync(tokenFile(), tok, { mode: 0o600 });
  fs.chmodSync(tokenFile(), 0o600);
}
const goodToken = (t) => typeof t === 'string' && /^exp_live_\S+$/.test(t) && t.length < 512;

/** Read one line from the terminal without showing it. */
function readSecret(prompt) {
  process.stdout.write(prompt);
  const stdin = process.stdin;
  return new Promise((resolve) => {
    let buf = '';
    const done = (v) => {
      stdin.off('data', onData); stdin.off('end', onEnd);
      if (stdin.isTTY) stdin.setRawMode(false);
      stdin.pause();
      process.stdout.write('\n');
      resolve(v.trim());
    };
    const onEnd = () => done(buf);
    const onData = (chunk) => {
      for (const c of chunk.toString('utf8')) {
        if (c === '\u0003') { if (stdin.isTTY) stdin.setRawMode(false); process.stdout.write('\n'); process.exit(130); }
        if (c === '\r' || c === '\n' || c === '\u0004') return done(buf);
        if (c === '\u007f' || c === '\b') buf = buf.slice(0, -1);
        else buf += c;
      }
    };
    if (stdin.isTTY) stdin.setRawMode(true);   // raw mode: nothing typed or pasted is echoed
    stdin.resume();
    stdin.on('data', onData); stdin.on('end', onEnd);
  });
}

function openBrowser(url) {
  const env = process.env;
  const cmd = env.BROWSER ? [env.BROWSER, url]
    : process.platform === 'darwin' ? ['open', url]
      : WIN ? ['cmd', '/c', 'start', '""', url.replace(/&/g, '^&')]
        : env.DISPLAY || env.WAYLAND_DISPLAY ? ['xdg-open', url] : null;
  if (!cmd) return false;                       // an SSH session, a server: nowhere to open a browser
  try {
    const p = spawn(cmd[0], cmd.slice(1), { stdio: 'ignore', detached: true });
    p.on('error', () => {});
    p.unref();
    return true;
  } catch { return false; }
}

/** Sign in through the browser; falls back to pasting the token. Returns true when a token was saved. */
async function signIn() {
  const api = (process.env.MT_API || 'https://exposureai.org').replace(/\/+$/, '');
  const state = crypto.randomBytes(16).toString('hex');
  const waitMs = (+process.env.MT_LOGIN_WAIT || 180) * 1000;
  const page = (msg) => `<!doctype html><meta charset="utf-8"><title>Exposure Traces</title><body style="font:16px system-ui;margin:20vh auto;max-width:28em;text-align:center"><p>${msg}</p>`;

  let got;
  const arrived = new Promise((resolve) => { got = resolve; });
  const server = http.createServer((req, res) => {
    const u = new URL(req.url, 'http://127.0.0.1');
    const tok = u.searchParams.get('token');
    const ok = req.method === 'GET' && u.pathname === '/cb' && u.searchParams.get('state') === state && goodToken(tok);
    res.writeHead(ok ? 200 : 400, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store', 'referrer-policy': 'no-referrer' });
    res.end(page(ok ? 'Connected. You can close this tab.' : 'This link is not valid. Go back to the terminal and try again.'));
    if (ok) got(tok);
  });
  await new Promise((resolve, reject) => server.once('error', reject).listen(0, '127.0.0.1', resolve));
  const url = `${api}/traces/connect?port=${server.address().port}&state=${state}`;

  let token = null;
  if (openBrowser(url)) {
    say(`  Opening your browser. If it does not open, go to:\n  ${url}`);
    say(dim('  Waiting for you to press Connect (Ctrl+C to stop) ...'));
    let timer;
    token = await Promise.race([arrived, new Promise((r) => { timer = setTimeout(r, waitMs, null); })]);
    clearTimeout(timer);
    if (!token) say(yellow('  Nothing arrived from the browser.'));
  } else {
    say('  No browser on this machine.');
  }
  server.close();
  server.closeAllConnections?.();

  if (!token) {
    head?.stop();                               // a prompt is coming: nothing may redraw above it
    // No port in this link: the page then shows the token to copy instead of sending it to a listener.
    say(`  Open this link on any device where you are signed in, press Connect, copy the token it shows, and paste it here:\n  ${api}/traces/connect?state=${state}`);
    const typed = await readSecret('  Token (hidden): ');
    if (!typed) return false;
    if (!goodToken(typed)) { say(red('  That is not an Exposure token (it starts with exp_live_).')); return false; }
    token = typed;
  }
  saveToken(token);
  return true;
}

// ---------------------------------------------------------------- commands

async function add(installOnly) {
  await banner('Install wizard').intro(900);
  head.stop();                                  // installing blocks the terminal; the star turns again while we wait for the browser
  say(bold(yellow('Step 1 of 3')) + ' · Coding agents');
  const python = needPython();
  copyApp();
  const failed = [];
  const list = allAgents(python).map((a) => {
    try {
      const s = a.install();
      return { ...a, ok: true, text: s === 'already' ? 'Already installed' : s === 'updated' ? 'Updated' : 'Installed' };
    } catch (e) {
      if (a.snippet) failed.push(a);
      return { ...a, ok: false, text: e.message };
    }
  });
  const n = list.filter((r) => r.ok).length;
  if (!list.length) say(yellow('No coding agent found on this computer.'));
  else {
    say(bold(n ? `The Exposure Traces MCP is ready in ${n} coding agent${n === 1 ? '' : 's'}` : 'The Exposure Traces MCP could not be installed'));
    say();
    rows(list);
  }
  for (const a of failed) say(`\n  To add it to ${a.name} by hand, put this in ${a.snippet().replace(/\n/g, '\n    ')}`);

  say();
  say(bold(yellow('Step 2 of 3')) + ' · Sign in (opens your browser)');
  head.spin();
  let signed = fs.existsSync(tokenFile());
  if (signed) say(`  ${green('✓')} Already signed in`);
  else {
    signed = await signIn().catch((e) => { say(red(`  Sign-in failed: ${e.message}`)); return false; });
    say(signed ? `  ${green('✓')} Signed in` : `  ${yellow('!')} Not signed in yet. Run: ${NPX} login`);
  }

  head.stop();
  say();
  let code = 0;
  if (signed && !installOnly) {                 // no more questions: installing it is asking to donate
    say(bold(yellow('Step 3 of 3')) + ' · Donate: anonymized here, then uploaded');
    code = await run();
  } else {
    say(`To donate once you are signed in, run: ${NPX} run`);
  }
  say(dim(`\nTo remove it, run: ${NPX} remove`));
  return code;
}

function remove(all) {
  say(bold(`Exposure Traces v${PKG.version}`));
  const python = findPython().cmd;
  const list = allAgents(python).map((a) => {
    try { return { ...a, ok: true, text: a.remove() ? 'Removed' : 'Was not installed' }; }
    catch (e) { return { ...a, ok: false, text: e.message }; }
  });
  if (list.length) rows(list);
  if (all) {
    fs.rmSync(tokenFile(), { force: true });
    fs.rmSync(appDir(), { recursive: true, force: true });
    say(`  ${green('✓')} Deleted the sign-in token and ${appDir()}`);
  } else {
    say(dim(`Your sign-in token and ${appDir()} were kept. To delete them too: ${NPX} remove --all`));
  }
  return list.some((r) => !r.ok) ? 1 : 0;
}

async function login() {
  banner('Sign in (opens your browser)').spin();
  const ok = await signIn();
  head.stop();
  say(ok ? `  ${green('✓')} Signed in` : `  ${red('✗')} Not signed in`);
  return ok ? 0 : 1;
}

// How much of the whole job each step is, by time measured on 12,000 chats.
const STEPS = [['scan', 'Reading your chats', 0.25], ['judge', 'Judging names', 0.25], ['apply', 'Redacting', 0.25], ['verify', 'Checking the copy', 0.15], ['upload', 'Uploading', 0.10]];
const GRAD = [[8, 55, 216], [106, 47, 208], [196, 55, 154], [234, 95, 85]];     // the star's colours

/** The bar for `frac` of the job done, `width` cells wide, in the star's gradient. */
export function bar(frac, width, colored = color) {
  const full = Math.round(Math.max(0, Math.min(1, frac)) * width);
  let s = '';
  for (let i = 0; i < width; i++) {
    if (!colored) { s += i < full ? '█' : '░'; continue; }
    const t = (i / Math.max(1, width - 1)) * (GRAD.length - 1), k = Math.min(GRAD.length - 2, Math.floor(t));
    const c = GRAD[k].map((v, j) => Math.round(v + (GRAD[k + 1][j] - v) * (t - k)));
    s += i < full ? `\x1b[38;2;${c.join(';')}m█` : '\x1b[38;2;60;60;70m░';
  }
  return colored ? s + '\x1b[0m' : s;
}

/** Anonymize and upload, all on this screen: one bar that fills step by step. */
async function run() {
  const python = needPython();
  const cli = [appDir(), PKG_ROOT].map((d) => path.join(d, 'cli.py')).find((p) => fs.existsSync(p));
  const live = !!process.stdout.isTTY, n = (v) => Number(v).toLocaleString('en-US');
  let at = 0, last = '', result = null, uploaded = null, errText = '';
  const show = (step, done, total) => {
    const i = STEPS.findIndex((x) => x[0] === step);
    if (i < 0) return;
    const before = STEPS.slice(0, i).reduce((a, x) => a + x[2], 0);
    at = Math.max(at, before + STEPS[i][2] * (total ? done / total : 1));
    const count = step === 'upload' ? `${(done / 1e6).toFixed(1)} / ${(total / 1e6).toFixed(1)} MB` : `${n(done)} / ${n(total)}`;
    const text = `  ${bar(at, 32)} ${String(Math.floor(at * 100)).padStart(3)}%  ${STEPS[i][1]} ${dim(count)}`;
    if (live) process.stdout.write(`\r${text}\x1b[K`);
    else if (STEPS[i][1] !== last) say(`  ${STEPS[i][1]} ...`);
    last = STEPS[i][1];
  };
  head?.spin();
  if (live) process.stdout.write('\x1b[?25l');          // no cursor on the bar
  const child = spawn(python[0], [...python.slice(1), cli, 'donate', '--wizard'], { stdio: ['ignore', 'pipe', 'pipe'] });
  child.stderr.on('data', (d) => { errText = (errText + d).slice(-2000); });
  let buf = '';
  child.stdout.on('data', (d) => {
    buf += d;
    const lines = buf.split('\n');
    buf = lines.pop();
    for (const l of lines) {
      const m = /^progress (\w+) (\d+)\/(\d+)/.exec(l);
      if (m) show(m[1], +m[2], +m[3]);
      else if (l.startsWith('result ')) result = JSON.parse(l.slice(7));
      else if (l.startsWith('uploaded ')) uploaded = JSON.parse(l.slice(9));
      else if (!result && l.trim()) errText = (errText + l + '\n').slice(-2000);   // "Sign in first" and the like
    }
  });
  const code = await new Promise((resolve) => child.on('close', resolve));
  if (live) process.stdout.write('\x1b[?25h');
  head?.stop();
  if (live && last) process.stdout.write(`\r  ${bar(uploaded?.uploaded ? 1 : at, 32)} ${String(Math.floor((uploaded?.uploaded ? 1 : at) * 100)).padStart(3)}%\x1b[K\n`);
  if (!result) { say(red(`  It stopped before the end.\n${errText.trim().split('\n').slice(-6).join('\n')}`)); return code || 1; }
  say();
  say(`  Replaced with [redacted]: ${n(result.secrets)} secrets, ${n(result.emails)} emails, ${n(result.phones)} phone numbers, ${n(result.names)} names`);
  say(dim(`  Anonymized copy  ${result.out}  (${n(result.chats)} chats)`));
  say(dim(`  Report           ${result.report}`));
  if (result.rotate.length) say(yellow(`  Rotate these keys, they appeared in your chats: ${result.rotate.join(', ')}`));
  if (!result.ok) { say(red(`  The check did not pass (${result.leftovers} left). Nothing was uploaded.`)); return 1; }
  if (uploaded?.uploaded) { say(`\n  ${green('✓')} ${bold(`Uploaded ${n(result.chats)} chats`)} (${(uploaded.bytes / 1e6).toFixed(1)} MB). Thank you.`);
    const link = `${(process.env.MT_API || 'https://exposureai.org').replace(/\/+$/, '')}/members/dashboard?section=traces`;
    say(`\n  The other members' traces are now open to you:\n  ${color ? `\x1b]8;;${link}\x1b\\${bold(paint('4;38;2;130;173;243')(link))}\x1b]8;;\x1b\\` : link}`);
    return 0;
  }
  say(red(`  Upload failed: ${uploaded?.reason || errText.trim().split('\n').pop() || 'no answer'}`));
  return 1;
}

async function main(argv) {
  const [cmd = 'add', ...rest] = argv;
  if (cmd === 'add') return add(rest.includes('--install-only'));
  if (cmd === 'remove') return remove(rest.includes('--all'));
  if (cmd === 'login') return login();
  if (cmd === 'run') { banner('Donate your chats'); return run(); }
  const help = cmd === '--help' || cmd === '-h' || cmd === 'help';
  say(`Exposure Traces v${PKG.version}\n\n  ${NPX}               install, sign in, anonymize and donate (add --install-only: stop before donating)\n  ${NPX} login         sign in again\n  ${NPX} run           anonymize and donate from this terminal\n  ${NPX} remove        undo the installs (--all: also the token and the tool's copy)`);
  return help ? 0 : 2;
}

process.on('exit', () => { if (process.stdout.isTTY) process.stdout.write('\x1b[?25h'); });
const direct = (() => { try { return fs.realpathSync(process.argv[1]) === fileURLToPath(import.meta.url); } catch { return false; } })();
if (direct) {
  main(process.argv.slice(2)).then((code) => process.exit(code), (e) => { say(red(`Error: ${e.message}`)); process.exit(1); });
}
