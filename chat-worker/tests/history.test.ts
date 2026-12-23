import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  finalizeChatExchange,
  sanitizeErrorCode,
  startChatExchange,
  type D1DatabaseLike,
  type D1PreparedStatementLike,
} from '../src/history.ts';

interface FakeCall {
  query: string;
  values: unknown[];
  runCalls: number;
}

class FakeStatement implements D1PreparedStatementLike {
  readonly call: FakeCall;

  constructor(call: FakeCall) {
    this.call = call;
  }

  bind(...values: unknown[]): D1PreparedStatementLike {
    this.call.values = values;
    return this;
  }

  async run() {
    this.call.runCalls += 1;
    return { success: true, meta: { changes: 1 } };
  }
}

class FakeDatabase implements D1DatabaseLike {
  readonly calls: FakeCall[] = [];
  fail = false;

  prepare(query: string): D1PreparedStatementLike {
    if (this.fail) {
      throw new Error('D1 unavailable');
    }

    const call: FakeCall = { query, values: [], runCalls: 0 };
    this.calls.push(call);
    return new FakeStatement(call);
  }
}

afterEach(() => {
  vi.useRealTimers();
});

describe('chat exchange history persistence', () => {
  it('reserves one exchange without a persistent visitor ID or repeated messages', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-08-23T10:00:00.000Z'));
    const db = new FakeDatabase();

    const exchange = await startChatExchange(db, {
      environment: 'beta',
      pagePath: '/projects/helm',
      userMessage: 'How does it work?',
      sources: [{ title: 'Helm', href: '/projects/helm' }],
      model: 'gpt-5.6-luna',
      knowledgeVersion: '2026-08-18',
    });

    expect(exchange).toEqual({
      id: expect.any(String),
      startedAt: '2026-08-23T10:00:00.000Z',
    });
    expect(db.calls).toHaveLength(1);
    expect(db.calls[0]?.query).toMatch(/INSERT INTO chat_exchanges/);
    expect(db.calls[0]?.query).toContain('request_history');
    expect(db.calls[0]?.query).toContain('knowledge_version');
    expect(db.calls[0]?.values.slice(0, 15)).toEqual([
      exchange!.id,
      '',
      'beta',
      '/projects/helm',
      'How does it work?',
      '[]',
      null,
      '[{"title":"Helm","href":"/projects/helm"}]',
      'gpt-5.6-luna',
      '2026-08-18',
      'started',
      null,
      '2026-08-23T10:00:00.000Z',
      null,
      null,
    ]);
    expect(db.calls[0]?.query).not.toMatch(/ip|user.?agent|secret/i);
  });

  it('finalizes an exchange with status, safe error code, timestamp, and duration', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-08-23T10:00:00.000Z'));
    const db = new FakeDatabase();
    const exchange = await startChatExchange(db, {
      pagePath: '/',
      userMessage: 'Hi',
    });

    vi.setSystemTime(new Date('2026-08-23T10:00:01.250Z'));
    await finalizeChatExchange(db, exchange!, {
      status: 'error',
      assistantMessage: 'Sorry, I could not answer that.',
      errorCode: ' UPSTREAM_ERROR ',
    });

    expect(db.calls).toHaveLength(2);
    expect(db.calls[1]?.query).toMatch(/UPDATE chat_exchanges/);
    expect(db.calls[1]?.values).toEqual([
      'error',
      'Sorry, I could not answer that.',
      'upstream_error',
      '2026-08-23T10:00:01.250Z',
      1250,
      exchange!.id,
    ]);
  });

  it('fails closed on admission but treats finalization as best effort', async () => {
    const db = new FakeDatabase();
    db.fail = true;
    await expect(startChatExchange(db, {
      pagePath: '/', userMessage: 'Hi',
    })).rejects.toThrow();
    await expect(finalizeChatExchange(db, {
      id: 'fixture', startedAt: new Date().toISOString(),
    }, { status: 'completed', assistantText: 'Done' })).resolves.toBeUndefined();
  });

  it('rejects unsafe error details instead of persisting them', () => {
    expect(sanitizeErrorCode('upstream_error')).toBe('upstream_error');
    expect(sanitizeErrorCode('  UPSTREAM_ERROR  ')).toBe('upstream_error');
    expect(sanitizeErrorCode('secret=sk-test\nstack')).toBeNull();
    expect(sanitizeErrorCode('x'.repeat(65))).toBeNull();
  });
});
