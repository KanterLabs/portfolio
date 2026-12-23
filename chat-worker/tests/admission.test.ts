/// <reference types="node" />
import { readFileSync } from 'node:fs';
import { DatabaseSync, type SQLInputValue } from 'node:sqlite';
import { afterEach, describe, expect, it, vi } from 'vitest';
import worker from '../src/index.ts';
import { expireHistory } from '../src/history.ts';
import { MAX_BODY_BYTES } from '../src/validation.ts';

const origin = 'https://shanekanterman.dev';
const ctx = { waitUntil: (work: Promise<unknown>) => void work } as ExecutionContext;
const day = 86_400_000;

function fixture() {
  const sql = new DatabaseSync(':memory:');
  function migrate(name: string) {
    sql.exec(readFileSync(new URL('../migrations/' + name + '.sql', import.meta.url), 'utf8'));
  }
  migrate('0001_chat_exchanges');
  function seed(id: string, started: number) {
    sql.prepare(`INSERT INTO chat_exchanges
      (id,visitor_id,environment,page_path,user_message,model,knowledge_version,status,started_at)
      VALUES (?, 'old-id', 'production', '/', 'fixture', 'model', 'v', 'completed', ?)`)
      .run(id, new Date(started).toISOString());
  }
  seed('legacy', Date.now() - 100 * day);
  migrate('0002_chat_limits');
  const database = {
    prepare(query: string) {
      const stmt = sql.prepare(query);
      let args: SQLInputValue[] = [];
      return {
        bind(...values: unknown[]) { args = values as SQLInputValue[]; return this; },
        async run() { return { success: true, meta: { changes: Number(stmt.run(...args).changes) } }; },
      };
    },
  };
  const limit = vi.fn(async (_input: {key: string}) => ({ success: true }));
  const env = {
    APP_ENV: 'production', ALLOWED_ORIGIN: origin, OPENAI_API_KEY: 'test-key',
    CHAT_HISTORY: database, CHAT_RATE: { limit },
  };
  const fetchMock = vi.fn(async () => new Response('event: response.completed\ndata: {"type":"response.completed"}\n\n'));
  vi.stubGlobal('fetch', fetchMock);
  const rows = () => sql.prepare('SELECT * FROM chat_exchanges ORDER BY started_at').all();
  const changes = () => sql.prepare('SELECT total_changes() n').get()?.n;
  return { sql, seed, env, rows, changes, fetchMock, limit };
}

function post(ip = '192.0.2.1') {
  return new Request(origin + '/api/chat', {
    method: 'POST', headers: { 'CF-Connecting-IP': ip, 'Content-Type': 'application/json', Origin: origin },
    body: JSON.stringify({
      message: 'Hello', pagePath: '/', history: [{ role: 'assistant', content: 'Earlier' }],
      visitorId: crypto.randomUUID(),
    }),
  });
}

afterEach(() => vi.unstubAllGlobals());

describe('production admission and data lifetime', () => {
  it('rejects rotating visitor IDs at the edge before any D1 change or model call', async () => {
    const { env, limit, changes, fetchMock } = fixture();
    const before = changes();
    limit.mockResolvedValue({ success: false });
    for (let i = 0; i < 2; i++) {
      const response = await worker.fetch(post(), env, ctx);
      expect(response.status).toBe(429);
      expect(response.headers.get('retry-after')).toBeTruthy();
    }
    expect(limit.mock.calls.map(([arg]) => arg.key)).toEqual(['192.0.2.1', '192.0.2.1']);
    expect(changes()).toBe(before);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('fails closed if client identity, admission controls, model setup or D1 are unavailable', async () => {
    const { env, changes, fetchMock, limit, sql } = fixture();
    const before = changes();
    for (const overrides of [{ CHAT_RATE: undefined }, { CHAT_HISTORY: undefined }, { OPENAI_API_KEY: '' }]) {
      expect((await worker.fetch(post(), { ...env, ...overrides }, ctx)).status).toBe(503);
    }
    const anonymous = post();
    anonymous.headers.delete('CF-Connecting-IP');
    expect((await worker.fetch(anonymous, env, ctx)).status).toBe(503);
    limit.mockRejectedValueOnce(new Error('edge unavailable'));
    expect((await worker.fetch(post(), env, ctx)).status).toBe(503);
    expect(changes()).toBe(before);
    sql.close();
    expect((await worker.fetch(post(), env, ctx)).status).toBe(503);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('admits only 12 concurrent requests globally and stores no stable ID or repeated history', async () => {
    const { env, rows, fetchMock } = fixture();
    const responses = await Promise.all(Array.from({ length: 15 }, (_, n) =>
      worker.fetch(post('192.0.2.' + (n + 1)), env, ctx)));
    await Promise.all(responses.map(r => r.text()));
    expect(responses.filter(r => r.status === 429)).toHaveLength(3);
    expect(fetchMock).toHaveBeenCalledTimes(12);
    expect(rows()).toHaveLength(13);
    expect(rows()[1]).toMatchObject({ visitor_id: '', request_history: '[]', user_message: 'Hello' });
  });

  it('stops at 200 per rolling day across clients, including failed and in-progress attempts', async () => {
    const { env, seed, changes, fetchMock, sql } = fixture();
    for (let i = 0; i < 200; i++) seed(String(i), Date.now() - 3_600_000);
    sql.exec("UPDATE chat_exchanges SET status='error' WHERE id='2'");
    const before = changes();
    expect((await worker.fetch(post(), env, ctx)).status).toBe(429);
    expect(changes()).toBe(before);
    expect(fetchMock).not.toHaveBeenCalled();
    sql.exec("UPDATE chat_exchanges SET started_at='2020-01-01T00:00:00.000Z' WHERE id='2'");
    const accepted = await worker.fetch(post(), env, ctx);
    expect(accepted.status).toBe(200);
    await accepted.text();
  });

  it('cancels an oversized stream without buffering or charging it', async () => {
    const { env, fetchMock, changes } = fixture();
    const before = changes();
    const cancel = vi.fn();
    const request = post();
    const body = new ReadableStream({
      start(controller) {
        controller.enqueue(new Uint8Array(MAX_BODY_BYTES));
        controller.enqueue(new Uint8Array(1));
      }, cancel,
    });
    Object.defineProperty(request, 'body', { value: body });
    expect((await worker.fetch(request, env, ctx)).status).toBe(413);
    expect(cancel).toHaveBeenCalledOnce();
    expect(changes()).toBe(before);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('preserves existing transcripts through a full 30-day grace period and expires only old records', async () => {
    const { seed, rows, env } = fixture();
    const launch = Date.now();
    seed('first', launch + 60_000);
    seed('new', launch + 29 * day);
    const sweep = (now: number) => expireHistory(env.CHAT_HISTORY, now);
    await sweep(launch);
    await sweep(launch + 30 * day - 1);
    expect(rows().map(r => r.id)).toEqual(['legacy', 'first', 'new']);
    await sweep(launch + 30 * day);
    expect(rows().map(r => r.id)).toEqual(['first', 'new']);
    await sweep(launch + 30 * day + 60_001);
    await sweep(launch + 30 * day + 60_001);
    expect(rows().map(r => r.id)).toEqual(['new']);
  });
});
