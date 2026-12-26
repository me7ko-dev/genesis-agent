/**
 * Runs the agent: `genesis serve` on 127.0.0.1 in the chosen folder, and
 * turns its long-poll event log into a stream for the window.
 *
 * The desktop app carries no agent of its own — it is a window onto the same
 * genesis.exe the terminal runs, so both always have the same skills,
 * memory, keys and sandbox rules.
 */
import { execFile, spawn, type ChildProcess } from 'node:child_process';
import { EventEmitter } from 'node:events';
import { randomBytes } from 'node:crypto';
import { existsSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { canDictate, checkImages, limitsFrom, TRANSCRIBE_TIMEOUT_MS, VOICE_TIMEOUT_MS, type ImageAttachment } from '../shared/media';
import { compactDeltas } from '../shared/stream';
import type { BackendState, CommandResult, EventsBatch, GenesisEvent, SendResult, SpeakResult, TranscribeResult } from '../shared/types';
import { guardedFolder } from '../shared/workspace';
import { exeCandidates } from './exe';
import { logLine } from './logline';
import { b64d, GenesisClient, keyId, ProtocolError } from './protocol';

const START_TIMEOUT_MS = 90_000;
const LOG_LINES = 2000;
const EVENT_LOG = 3000;

export function genesisHome(): string {
  return process.env.GENESIS_HOME || join(homedir(), '.genesis');
}

/** Where genesis.exe is: see `exeCandidates` for the order. */
export async function findExe(preferred?: string): Promise<string | undefined> {
  const onPath = await new Promise<string[]>((resolve) => {
    // From home, not the window's own folder: `where` looks in the current
    // folder first, and that is where the window's Genesis.exe is (see exe.ts).
    execFile('where.exe', ['genesis'], { windowsHide: true, cwd: homedir() }, (err, out) => {
      resolve(err ? [] : String(out).split(/\r?\n/));
    });
  });
  return exeCandidates({ preferred, env: process.env, home: homedir(), onPath, self: process.execPath })
    .find((c) => existsSync(c));
}

const bindCache = new Map<string, { mtime: number; ok: boolean }>();

/** Newer builds take `--bind 127.0.0.1`; older ones listen on every interface. */
function supportsBind(exe: string): Promise<boolean> {
  const mtime = statSync(exe).mtimeMs;
  const hit = bindCache.get(exe);
  if (hit && hit.mtime === mtime) return Promise.resolve(hit.ok);
  return new Promise((resolve) => {
    execFile(exe, ['serve', '--help'], { windowsHide: true, timeout: 30_000, env: childEnv() }, (_e, out) => {
      const ok = String(out).includes('--bind');
      bindCache.set(exe, { mtime, ok });
      resolve(ok);
    });
  });
}

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = createServer();
    srv.once('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const addr = srv.address();
      const port = typeof addr === 'object' && addr ? addr.port : 0;
      srv.close(() => resolve(port));
    });
  });
}

function childEnv(): NodeJS.ProcessEnv {
  return {
    ...process.env,
    PYTHONUTF8: '1',
    PYTHONIOENCODING: 'utf-8',
    NO_COLOR: '1',
    TERM: 'dumb',
    COLUMNS: '120',
  };
}

function readKey(): Buffer | undefined {
  try {
    const data = JSON.parse(readFileSync(join(genesisHome(), 'remote.json'), 'utf8')) as { key?: string };
    const key = data.key ? b64d(data.key) : undefined;
    return key && key.length === 32 ? key : undefined;
  } catch {
    return undefined;
  }
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
// eslint-disable-next-line no-control-regex
const ANSI = /\x1b\[[0-9;?]*[A-Za-z]/g;
const PROTOCOL_FAILURES = 3;

function commandLineOf(pid: number): Promise<string> {
  return new Promise((resolve) => {
    execFile('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command',
      `(Get-CimInstance Win32_Process -Filter "ProcessId=${pid}").CommandLine`],
      { windowsHide: true, timeout: 15_000 }, (_e, out) => resolve(String(out ?? '').trim()));
  });
}

/**
 * A crashed or killed window leaves its `genesis serve` behind (Windows does
 * not end children with their parent). The next start ends it — but only if
 * that pid is still exactly the command we started, never a `genesis serve`
 * the user runs for the phone.
 */
export async function reapOrphan(pidFile: string): Promise<void> {
  let rec: { pid?: number; port?: number } = {};
  try {
    rec = JSON.parse(readFileSync(pidFile, 'utf8')) as typeof rec;
  } catch {
    return;
  }
  if (!rec.pid || !rec.port) return;
  const cmd = await commandLineOf(rec.pid);
  if (/genesis(\.exe)?"?\s+serve\b/i.test(cmd) && cmd.includes(`--port ${rec.port}`)) {
    await new Promise<void>((resolve) => {
      execFile('taskkill.exe', ['/pid', String(rec.pid), '/T', '/F'], { windowsHide: true }, () => resolve());
    });
  }
  try { rmSync(pidFile); } catch { /* gone already */ }
}

export class Backend extends EventEmitter {
  /** Where the running agent's pid is kept, for reapOrphan after a crash. */
  pidFile?: string;
  private proc?: ChildProcess;
  private client?: GenesisClient;
  private generation = 0;
  private after = 0;
  private epoch = '';
  private log: string[] = [];
  private eventLog: GenesisEvent[] = [];
  state: BackendState = { phase: 'idle', workspace: '', busy: false };

  // ── lifecycle ─────────────────────────────────────────────────────────────

  async start(workspace: string, preferredExe?: string): Promise<BackendState> {
    await this.shutdown();
    const gen = ++this.generation;
    this.after = 0;
    this.epoch = '';
    this.eventLog = [];
    this.emit('events', { events: [], last: 0, reset: true, busy: false, epoch: '' } satisfies EventsBatch);

    const exe = await findExe(preferredExe);
    if (!exe) return this.set({ phase: 'missing', workspace, busy: false, error: undefined });
    this.set({ phase: 'starting', workspace, exe, busy: false, error: undefined,
               model: undefined, agentWorkspace: undefined });

    try {
      const port = await freePort();
      const args = ['serve', '--port', String(port)];
      if (await supportsBind(exe)) args.push('--bind', '127.0.0.1');
      this.line(`▶ ${exe} ${args.join(' ')}   (в ${workspace})`);
      const proc = spawn(exe, args, { cwd: workspace, env: childEnv(), windowsHide: true });
      this.proc = proc;
      if (this.pidFile && proc.pid) {
        try { writeFileSync(this.pidFile, JSON.stringify({ pid: proc.pid, port })); } catch { /* best effort */ }
      }
      let exited: string | undefined;
      proc.stdout?.on('data', (d: Buffer) => this.chunk(d));
      proc.stderr?.on('data', (d: Buffer) => this.chunk(d));
      proc.on('exit', (code, signal) => {
        exited = `genesis спря (код ${code ?? signal})`;
        this.line(`■ ${exited}`);
        if (gen === this.generation && this.state.phase !== 'idle') {
          this.set({ ...this.state, phase: 'error', busy: false, error: exited });
        }
      });
      proc.on('error', (e) => { exited = e.message; this.line(`✖ ${e.message}`); });

      const client = await this.connect(`http://127.0.0.1:${port}`, () => exited, gen);
      if (gen !== this.generation) return this.state;
      this.client = client;
      await this.refreshStatus();
      this.set({ ...this.state, phase: 'ready' });
      void this.pump(gen);
    } catch (e) {
      if (gen === this.generation) {
        await this.shutdown(false);
        this.set({ ...this.state, phase: 'error', busy: false, error: (e as Error).message });
      }
    }
    return this.state;
  }

  private async connect(base: string, exited: () => string | undefined, gen: number): Promise<GenesisClient> {
    const deadline = Date.now() + START_TIMEOUT_MS;
    while (Date.now() < deadline) {
      if (gen !== this.generation) throw new Error('cancelled');
      const why = exited();
      if (why) throw new Error(`${why}. Виж дневника за подробности.`);
      try {
        const probe = new GenesisClient(base, Buffer.alloc(32));
        const hello = await probe.hello(1500);
        const key = readKey();
        if (!key) throw new Error('няма ключ');
        if (hello.app !== 'genesis' || hello.key_id !== keyId(key)) {
          throw new Error('на порта отговаря друг Genesis (ключът не съвпада)');
        }
        return new GenesisClient(base, key);
      } catch (e) {
        if ((e as Error).message.startsWith('на порта')) throw e;
        await sleep(350);
      }
    }
    throw new Error('Genesis не тръгна за 90 секунди. Виж дневника.');
  }

  async shutdown(markIdle = true): Promise<void> {
    const proc = this.proc;
    this.proc = undefined;
    this.client = undefined;
    if (markIdle) this.generation++;
    if (proc && this.pidFile) {
      try { rmSync(this.pidFile, { force: true }); } catch { /* best effort */ }
    }
    if (proc && proc.exitCode === null && proc.pid) {
      // The agent runs shell commands of its own: end the whole tree.
      await new Promise<void>((resolve) => {
        execFile('taskkill.exe', ['/pid', String(proc.pid), '/T', '/F'], { windowsHide: true }, () => resolve());
      });
    }
  }

  // ── the conversation ──────────────────────────────────────────────────────

  private async pump(gen: number): Promise<void> {
    let failures = 0;
    // Right after a (re)connect and while the server says "more": ask at once.
    let atOnce: boolean = true;
    while (gen === this.generation && this.client) {
      try {
        const reply: EventsBatch & { ok: boolean } = await this.client.call<EventsBatch & { ok: boolean }>(
          // stream: частите на отговора ("delta") идват само на който ги поиска (2026-11-23).
          'events', { after: this.after, wait: atOnce ? 0 : 20, stream: true }, 35_000);
        failures = 0;
        if (gen !== this.generation) return;
        // A restarted agent numbers its events from 1 again: what it just sent
        // was filtered by our old `after`, so start over from 0 (as mobile does).
        if (this.epoch !== '' && reply.epoch !== this.epoch) {
          this.epoch = reply.epoch;
          this.after = 0;
          this.eventLog = [];
          atOnce = true;
          continue;
        }
        // Over the size cap the server sends the oldest after `after` and
        // "more": fetch the rest at once instead of waiting 20 s per page.
        atOnce = !!reply.more;
        const reset = reply.reset;
        this.epoch = reply.epoch;
        this.after = reply.last;
        // Частите на завършен поток ("delta") не се пазят — крайният отговор е тук.
        this.eventLog = compactDeltas(reset ? reply.events : [...this.eventLog, ...reply.events]);
        if (this.eventLog.length > EVENT_LOG) this.eventLog = this.eventLog.slice(-EVENT_LOG);
        const wasBusy = this.state.busy;
        const next = { ...this.state, busy: reply.busy };
        if (reply.state) {
          next.plan = !!reply.state.plan;
          next.todos = Array.isArray(reply.state.todos) ? reply.state.todos : [];
        }
        if (wasBusy !== reply.busy || next.plan !== this.state.plan
            || JSON.stringify(next.todos) !== JSON.stringify(this.state.todos)) {
          this.set(next);
        }
        if (reply.events.length || reset) {
          this.emit('events', { ...reply, reset } satisfies EventsBatch);
        }
        if (wasBusy && !reply.busy) void this.refreshStatus();
      } catch (e) {
        if (gen !== this.generation) return;
        failures++;
        if (e instanceof ProtocolError && e.kind === 'unauthorized') {
          this.set({ ...this.state, phase: 'error', busy: false, error: `Отказан достъп: ${e.message}` });
          return;
        }
        // Network hiccups heal on their own; a reply that cannot be read will not.
        if (!(e instanceof ProtocolError && e.kind === 'network') && failures >= PROTOCOL_FAILURES) {
          this.set({ ...this.state, phase: 'error', busy: false, error: `Връзката с агента се развали: ${(e as Error).message}` });
          return;
        }
        await sleep(Math.min(5000, 400 * failures));
      }
    }
  }

  async refreshStatus(): Promise<void> {
    if (!this.client) return;
    try {
      const s = await this.client.call<{ model?: string; workspace?: string; version?: string; busy: boolean;
                                          features?: string[]; limits?: unknown }>('status');
      this.set({ ...this.state, model: s.model, agentWorkspace: s.workspace, version: s.version, busy: s.busy,
                 workspaceGuard: guardedFolder(this.state.workspace, homedir()),
                 commands: !!s.features?.includes('commands'),
                 images: !!s.features?.includes('images'), voice: !!s.features?.includes('voice'),
                 dictation: canDictate(s.features),
                 limits: limitsFrom(s.limits) });
    } catch {
      /* the next poll will tell */
    }
  }

  private async op(op: string, args: Record<string, unknown> = {}): Promise<SendResult> {
    if (!this.client) return { ok: false, error: 'not_ready' };
    try {
      return await this.client.call<SendResult>(op, args);
    } catch (e) {
      return { ok: false, error: (e as Error).message };
    }
  }

  /** `mid` names the message: a retry after a lost reply gets the first
   *  answer back instead of starting the turn twice (server 2026-10-11).
   *  `images` (2026-10-15): up to 4, ≤ 10 MiB — checked here too, so a
   *  refusal costs no network; a big envelope gets a minute, not 15 s. */
  async send(text: string, images: ImageAttachment[] = []): Promise<SendResult> {
    const mid = randomBytes(12).toString('base64url');
    if (images.length) {
      if (!this.state.images) return { ok: false, error: 'old_agent' };
      const check = checkImages(images, this.state.limits);
      if (!check.ok) return { ok: false, error: check.error, name: check.name };
    }
    const args = images.length ? { text, mid, images } : { text, mid };
    const timeout = images.length ? VOICE_TIMEOUT_MS : undefined;
    for (let attempt = 0; ; attempt++) {
      if (!this.client) return { ok: false, error: 'not_ready' };
      try {
        return await this.client.call<SendResult>('send', args, timeout);
      } catch (e) {
        if (e instanceof ProtocolError && e.kind === 'network' && attempt < 2) {
          await sleep(500 * (attempt + 1));
          continue;
        }
        return { ok: false, error: (e as Error).message };
      }
    }
  }
  /** Говор → текст (2026-10-15). Без "language": решава настройката на
   *  оператора (GENESIS_VOICE_LANGUAGE, по подразбиране bg). */
  async transcribe(mime: string, data: string): Promise<TranscribeResult> {
    if (!this.state.voice) return { ok: false, error: 'unknown_op' };
    const client = this.client;
    if (!client) return { ok: false, error: 'not_ready' };
    // Do not upload audio based on a stale capability from a prior session.
    try {
      const current = await client.call<{ features?: string[] }>('status');
      if (client !== this.client || !canDictate(current.features)) {
        return { ok: false, error: 'stt_failed', detail: 'Диктовката е недостъпна. Използвай текст.' };
      }
    } catch (e) {
      return { ok: false, error: (e as Error).message };
    }
    return this.voiceOp<TranscribeResult>('transcribe', { mime, data }, TRANSCRIBE_TIMEOUT_MS);
  }

  /** Текст → mp3 (2026-10-15). */
  async speak(text: string): Promise<SpeakResult> {
    if (!this.state.voice) return { ok: false, error: 'unknown_op' };
    return this.voiceOp<SpeakResult>('speak', { text });
  }

  private async voiceOp<T extends SendResult>(op: string, args: Record<string, unknown>,
                                               timeoutMs = VOICE_TIMEOUT_MS): Promise<T> {
    if (!this.client) return { ok: false, error: 'not_ready' } as T;
    try {
      return await this.client.call<T>(op, args, timeoutMs);
    } catch (e) {
      return { ok: false, error: (e as Error).message } as T;
    }
  }

  stop() { return this.op('stop'); }
  clear() { return this.op('clear'); }
  /** `session` — „За тази сесия“; sent only with allow, so an older agent sees the old request. */
  confirm(id: string, allow: boolean, session = false) {
    return this.op('confirm', session && allow ? { id, allow, session: true } : { id, allow });
  }

  /** A `/` command the agent answers without the model. Some ask the network
   *  (a provider's model list, GitHub for /update), hence the long timeout. */
  async command(name: string, arg: Record<string, unknown>): Promise<CommandResult> {
    if (!this.client) return { ok: false, error: 'Агентът още не е готов.' };
    if (!this.state.commands) {
      return { ok: false, error: 'old_agent' };
    }
    try {
      // /export runs the project's tests before it zips: give it minutes, not one.
      const r = await this.client.call<CommandResult>('command', { name, arg }, name === 'export' ? 600_000 : 60_000);
      if (name === 'set_model' || name === 'maxcoding' || name.startsWith('local_')) void this.refreshStatus();
      return r;
    } catch (e) {
      return { ok: false, error: (e as Error).message };
    }
  }

  events(): GenesisEvent[] {
    return this.eventLog;
  }

  // ── log ───────────────────────────────────────────────────────────────────

  private partial = '';

  private chunk(data: Buffer): void {
    const text = this.partial + data.toString('utf8').replace(ANSI, '');
    const lines = text.split(/\r?\n/);
    this.partial = lines.pop() ?? '';
    for (const l of lines) this.line(l);
  }

  private line(raw: string): void {
    const text = logLine(raw);
    if (text === null) return;
    this.log.push(text);
    if (this.log.length > LOG_LINES) this.log.splice(0, this.log.length - LOG_LINES);
    this.emit('log', text);
  }

  logText(): string {
    return this.log.join('\n');
  }

  private set(next: BackendState): BackendState {
    this.state = next;
    this.emit('state', next);
    return next;
  }
}
