import { OpenAPI } from "../../generated/core/OpenAPI";
import { request } from "../../generated/core/request";

/** 9.3 结构化辅导结果 */
export interface TutoringCitation {
  documentId: string;
  documentVersion: number;
  chunkId: string;
  title: string;
}

export interface TutoringResult {
  diagnosis: string;
  hintLevel: 1 | 2 | 3;
  hint: string;
  knowledgePoints: string[];
  citations: TutoringCitation[];
  followUpQuestion: string;
  limitations: string;
  retrievalDegraded: boolean;
  templateDegraded: boolean;
}

export type TutoringTaskStatus =
  | "QUEUED"
  | "RUNNING"
  | "RETRY_WAIT"
  | "SUCCEEDED"
  | "FAILED";

export type TutoringIntent = "FIRST" | "EXPLAIN" | "MORE_HINT";

export interface TutoringTaskView {
  taskId: string;
  sessionId: string;
  submissionId: string;
  turnNo: number;
  intent: TutoringIntent;
  status: TutoringTaskStatus;
  allowedHintLevel: number;
  queuedAt?: string;
  result?: TutoringResult;
  assistantMessageId?: string;
  errorCode?: string;
  userMessage?: string;
  createdAt: string;
  updatedAt: string;
}

export interface TutoringMessage {
  sequenceNo: number;
  role: "USER" | "ASSISTANT";
  taskId: string;
  taskStatus: string;
  intent: TutoringIntent;
  content?: string;
  result?: TutoringResult;
  createdAt?: string;
}

export interface TutoringSessionView {
  sessionId: string;
  questionId: string;
  questionTitle: string;
  submissionId: string;
  currentHintLevel: number;
  activeTaskId: string | null;
  version: number;
  createdAt: string;
  messages: {
    items: TutoringMessage[];
    nextAfterSequenceNo: number;
    hasMore: boolean;
  };
}

export interface TutoringSessionListItem {
  sessionId: string;
  questionId: string;
  questionTitle: string;
  submissionId: string;
  currentHintLevel: number;
  activeTaskId: string | null;
  lastMessageAt?: string;
  updatedAt: string;
}

export interface TutoringSessionList {
  items: TutoringSessionListItem[];
  total: number;
  hasMore: boolean;
}

export interface TutoringTaskCreateResponse {
  taskId: string;
  sessionId: string;
  status: TutoringTaskStatus;
  sessionVersion: number;
  allowedHintLevel: number;
}

export class TutoringApiError extends Error {
  status: number;
  errorCode: string;
  reason?: string;

  constructor(
    status: number,
    errorCode: string,
    message: string,
    reason?: string
  ) {
    super(message);
    this.status = status;
    this.errorCode = errorCode;
    this.reason = reason;
  }
}

interface RawFailure {
  status?: number;
  body?: { errorCode?: string; message?: string; reason?: string };
  message?: string;
}

function normalizeError(error: unknown): TutoringApiError {
  const failure = error as RawFailure;
  const status = failure?.status ?? 0;
  const body = failure?.body;
  const errorCode = body?.errorCode ?? "UNKNOWN";
  const message =
    body?.message ?? failure?.message ?? "AI 辅导服务暂不可用，请稍后重试";
  return new TutoringApiError(status, errorCode, message, body?.reason);
}

async function tutoringRequest<T>(
  path: string,
  method: "GET" | "POST",
  body?: unknown,
  query?: Record<string, string | number | undefined>
): Promise<T> {
  let url = `/api/question/ai/tutoring${path}`;
  if (query) {
    const qs = Object.entries(query)
      .filter(([, value]) => value !== undefined && value !== null)
      .map(
        ([key, value]) =>
          `${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`
      )
      .join("&");
    if (qs) url += `?${qs}`;
  }
  try {
    return await request<T>(OpenAPI, {
      method,
      url,
      body,
      mediaType: body === undefined ? undefined : "application/json",
    });
  } catch (error) {
    throw normalizeError(error);
  }
}

export function createTutoringTask(submissionId: string, requestKey: string) {
  return tutoringRequest<TutoringTaskCreateResponse>("/tasks", "POST", {
    submissionId,
    requestKey,
  });
}

export function sendTutoringMessage(
  sessionId: string,
  payload: {
    content: string;
    intent: "EXPLAIN" | "MORE_HINT";
    requestKey: string;
    expectedSessionVersion: number;
  }
) {
  return tutoringRequest<TutoringTaskCreateResponse>(
    `/sessions/${encodeURIComponent(sessionId)}/messages`,
    "POST",
    payload
  );
}

export function getTutoringTask(taskId: string) {
  return tutoringRequest<TutoringTaskView>(
    `/tasks/${encodeURIComponent(taskId)}`,
    "GET"
  );
}

export function getTutoringSession(
  sessionId: string,
  afterSequenceNo = 0,
  limit = 20
) {
  return tutoringRequest<TutoringSessionView>(
    `/sessions/${encodeURIComponent(sessionId)}`,
    "GET",
    undefined,
    { afterSequenceNo, limit }
  );
}

export function listTutoringSessions(page = 0, size = 20) {
  return tutoringRequest<TutoringSessionList>("/sessions", "GET", undefined, {
    page,
    size,
  });
}

/** 13.4 排序于 7.4：同一请求内容在未确认前复用同一 requestKey（仅存会话存储，不含代码）。 */
const keyMemory = new Map<string, { fingerprint: string; key: string }>();

export async function stableTutoringKey(
  scope: string,
  payload: unknown
): Promise<string> {
  const digest = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(JSON.stringify(payload))
  );
  const fingerprint = Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
  let pending = keyMemory.get(scope);
  try {
    const saved = sessionStorage.getItem(scope);
    if (saved) pending = JSON.parse(saved);
  } catch {
    // 浏览器禁用存储时使用内存中的请求标识
  }
  if (pending?.fingerprint !== fingerprint) {
    pending = {
      fingerprint,
      key: Array.from(crypto.getRandomValues(new Uint8Array(16)))
        .map((b) => b.toString(16).padStart(2, "0"))
        .join(""),
    };
  }
  keyMemory.set(scope, pending);
  try {
    sessionStorage.setItem(scope, JSON.stringify(pending));
  } catch {
    // ignore
  }
  return pending.key;
}

export function clearTutoringKey(scope: string) {
  keyMemory.delete(scope);
  try {
    sessionStorage.removeItem(scope);
  } catch {
    // ignore
  }
}

export interface StoredTutoring {
  sessionId: string;
  activeTaskId?: string | null;
}

export function loadStoredTutoring(
  submissionId: string
): StoredTutoring | null {
  try {
    const raw = localStorage.getItem(`codeoj:tutoring:${submissionId}`);
    return raw ? (JSON.parse(raw) as StoredTutoring) : null;
  } catch {
    return null;
  }
}

export function saveStoredTutoring(
  submissionId: string,
  value: StoredTutoring | null
) {
  try {
    if (value === null) {
      localStorage.removeItem(`codeoj:tutoring:${submissionId}`);
    } else {
      localStorage.setItem(
        `codeoj:tutoring:${submissionId}`,
        JSON.stringify(value)
      );
    }
  } catch {
    // ignore
  }
}

export function intentLabel(intent: TutoringIntent | string): string {
  switch (intent) {
    case "FIRST":
      return "首次辅导";
    case "EXPLAIN":
      return "解释提示";
    case "MORE_HINT":
      return "更具体的提示";
    default:
      return intent;
  }
}

export function statusLabel(status: string): string {
  switch (status) {
    case "QUEUED":
      return "排队中，请稍候";
    case "RUNNING":
      return "AI 正在分析你的代码";
    case "RETRY_WAIT":
      return "平台重试中，请稍候";
    case "SUCCEEDED":
      return "已完成";
    case "FAILED":
      return "未能生成提示";
    default:
      return status;
  }
}

/** 13.4 错误展示：统一映射为面向用户的提示，不暴露内部细节。 */
export function tutoringErrorText(error: unknown): string {
  const failure =
    error instanceof TutoringApiError
      ? error
      : new TutoringApiError(0, "UNKNOWN", "AI 辅导服务暂不可用，请稍后重试");
  switch (failure.errorCode) {
    case "AI_TASK_ACTIVE":
      return "当前会话已有进行中的任务，请等待它完成";
    case "AI_SESSION_VERSION_CONFLICT":
      return "会话已更新，已为你刷新，请重新发送";
    case "AI_INTENT_NOT_ALLOWED":
      return "该提交已通过，本次会话不提供更具体的修改提示，可以请求解释正确性";
    case "AI_SUBMISSION_NOT_ELIGIBLE": {
      const reasons: Record<string, string> = {
        CONTEST_SUBMISSION: "赛事提交暂不支持 AI 辅导",
        LEGACY_SUBMISSION: "该提交为旧版判题记录，暂不支持 AI 辅导",
        NOT_COMPLETED: "判题尚未完成，完成后即可使用 AI 辅导",
        PLATFORM_FAILED: "该提交因平台异常未完成判题，暂不支持 AI 辅导",
      };
      return reasons[failure.reason ?? ""] ?? "当前提交暂不支持 AI 辅导";
    }
    case "AI_QUESTION_UNAVAILABLE":
      return "题目不存在或暂不可公开，无法发起辅导";
    case "AI_CODE_TOO_LONG":
      return "代码过长，暂不支持辅导，请精简后重试";
    case "AI_RATE_LIMITED":
      return "辅导次数达到本小时上限，请稍后再试";
    case "AI_BUSY":
      return "当前排队较多，请稍后重试";
    case "AI_DISABLED":
      return "AI 辅导功能暂未开放";
    case "AI_UNAVAILABLE":
      return "AI 辅导服务暂不可用，请稍后重试";
    case "AI_NOT_FOUND":
      return "资源不存在或无权访问";
    case "NOT_LOGIN":
      return "请先登录后再使用 AI 辅导";
    default:
      return failure.message || "AI 辅导服务暂不可用，请稍后重试";
  }
}
