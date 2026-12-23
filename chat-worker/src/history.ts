/** Admission is atomic at the D1 primary. Final response logging is best effort. */

export interface D1PreparedStatementLike {
  bind(...values: unknown[]): D1PreparedStatementLike;
  run(): Promise<{ success: boolean; meta?: { changes?: number } }>;
}

export interface D1DatabaseLike {
  prepare(query: string): D1PreparedStatementLike;
}

export type ChatExchangeTerminalStatus = 'completed' | 'error' | 'aborted';

export interface StartChatExchangeInput {
  environment?: string | null;
  pagePath: string;
  userMessage: string;
  sources?: readonly unknown[];
  model?: string | null;
  knowledgeVersion?: string | null;
}

export interface ChatExchangeHandle {
  id: string;
  startedAt: string;
}

export interface FinalizeChatExchangeInput {
  status: ChatExchangeTerminalStatus;
  assistantMessage?: string | null;
  /** Alias for callers that call the generated response text “assistant text”. */
  assistantText?: string | null;
  errorCode?: string | null;
}

const START_EXCHANGE_SQL = `
  INSERT INTO chat_exchanges (
    id,
    visitor_id,
    environment,
    page_path,
    user_message,
    request_history,
    assistant_message,
    sources,
    model,
    knowledge_version,
    status,
    error_code,
    started_at,
    completed_at,
    duration_ms
  )
  SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
  WHERE NOT EXISTS (SELECT 1 FROM chat_exchanges WHERE started_at >= ? LIMIT 1 OFFSET 11)
    AND NOT EXISTS (SELECT 1 FROM chat_exchanges WHERE started_at >= ? LIMIT 1 OFFSET 199)
`;

const FINALIZE_EXCHANGE_SQL = `
  UPDATE chat_exchanges
  SET status = ?,
      assistant_message = ?,
      error_code = ?,
      completed_at = ?,
      duration_ms = ?
  WHERE id = ?
`;

const ERROR_CODE_PATTERN = /^[a-z0-9][a-z0-9_-]{0,63}$/;

/**
 * Keep diagnostic values as short machine-readable codes. In particular, do
 * not accidentally persist an exception message, stack, or upstream payload.
 */
export function sanitizeErrorCode(errorCode: string | null | undefined): string | null {
  if (typeof errorCode !== 'string') {
    return null;
  }

  const normalized = errorCode.trim().toLowerCase();
  return ERROR_CODE_PATTERN.test(normalized) ? normalized : null;
}

function jsonArray(value: readonly unknown[] | undefined): string {
  return JSON.stringify(value ?? []);
}

function durationSince(startedAt: string): number {
  const startedMillis = Date.parse(startedAt);
  if (!Number.isFinite(startedMillis)) {
    return 0;
  }

  return Math.max(0, Date.now() - startedMillis);
}

const DAY_MS = 86_400_000;
export const RETENTION_DAYS = 30;
const RETENTION_MS = RETENTION_DAYS * DAY_MS;

// The counts and insert share one SQLite write statement. Count all attempts,
// even if the caller disconnects or the model later fails. A full window
// (12/minute or 200/day) leaves the database unchanged.
export async function startChatExchange(
  db: D1DatabaseLike,
  input: StartChatExchangeInput,
): Promise<ChatExchangeHandle | null> {
  const now = Date.now();
  const id = crypto.randomUUID();
  const startedAt = new Date(now).toISOString();
  const result = await db.prepare(START_EXCHANGE_SQL).bind(
    id,
    '', // Preserve the existing NOT NULL column without retaining visitor IDs.
    input.environment ?? 'unknown',
    input.pagePath,
    input.userMessage,
    '[]', // Do not duplicate previous turns in each transcript.
    null,
    jsonArray(input.sources),
    input.model ?? null,
    input.knowledgeVersion ?? null,
    'started',
    null,
    startedAt,
    null,
    null,
    new Date(now - 60_000).toISOString(),
    new Date(now - DAY_MS).toISOString(),
  ).run();
  if (!result.success || result.meta?.changes === undefined) throw new Error('Admission unavailable');
  if (result.meta.changes === 0) return null;
  if (result.meta.changes !== 1) throw new Error('Unexpected admission result');
  return { id, startedAt };
}

export async function expireHistory(db: D1DatabaseLike, now: number): Promise<void> {
  const activation = await db.prepare(
    'INSERT OR IGNORE INTO chat_retention (singleton, activated_at) VALUES (1, ?)',
  ).bind(new Date(now).toISOString()).run();
  if (!activation.success) throw new Error('Retention activation failed');

  const cutoff = new Date(now - RETENTION_MS).toISOString();
  const result = await db.prepare(`DELETE FROM chat_exchanges
    WHERE started_at < ? AND EXISTS (
      SELECT 1 FROM chat_retention WHERE singleton = 1 AND activated_at <= ?
    )`).bind(cutoff, cutoff).run();
  if (!result.success) throw new Error('Transcript expiry failed');
}

/**
 * Attempt to finalize an exchange. All database errors are intentionally
 * swallowed so this operation is safe to call from a response/error path.
 */
export async function finalizeChatExchange(
  db: D1DatabaseLike | null | undefined,
  exchange: ChatExchangeHandle,
  input: FinalizeChatExchangeInput,
): Promise<void> {
  if (!db) {
    return;
  }

  try {
    const assistantMessage = input.assistantMessage ?? input.assistantText ?? null;
    const completedAt = new Date().toISOString();

    await db
      .prepare(FINALIZE_EXCHANGE_SQL)
      .bind(
        input.status,
        assistantMessage,
        sanitizeErrorCode(input.errorCode),
        completedAt,
        durationSince(exchange.startedAt),
        exchange.id,
      )
      .run();
  } catch {
    // History is diagnostic only; a D1 failure must never fail chat.
  }
}
