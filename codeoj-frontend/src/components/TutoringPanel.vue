<template>
  <div class="tutoring-panel app-card">
    <div class="panel-head">
      <div>
        <h3 class="panel-title">AI 编程辅导</h3>
        <div v-if="session" class="panel-subtitle">
          {{ session.questionTitle }} · 提交 {{ session.submissionId }} ·
          当前提示级别 L{{ session.currentHintLevel || 0 }}
        </div>
      </div>
      <a-space>
        <a-tag v-if="activeTaskId && task" :color="taskTagColor">
          {{ statusLabel(task.status) }}
        </a-tag>
        <a-button size="small" :loading="loading" @click="init">刷新</a-button>
      </a-space>
    </div>

    <a-alert v-if="retryAlertText" type="error" class="panel-alert">
      {{ retryAlertText }}
      <template #action>
        <a-button
          v-if="canRetry"
          size="mini"
          type="primary"
          :loading="starting || sending"
          @click="retryFailed"
        >
          重试
        </a-button>
      </template>
    </a-alert>
    <a-alert v-if="notice" type="info" class="panel-alert">{{
      notice
    }}</a-alert>
    <a-alert v-if="pollTimedOut" type="warning" class="panel-alert">
      任务超时，请刷新或重新发起
    </a-alert>

    <a-spin :loading="loading" style="width: 100%">
      <!-- 尚无会话：首次发起 -->
      <div v-if="!loading && !session" class="empty-state">
        <p class="empty-title">向 AI 助教寻求这道题的分级提示</p>
        <ul class="empty-tips">
          <li>
            只基于公开题面、你的代码与公开判题结果分析，不读取隐藏测试数据；
          </li>
          <li>
            提示分 L1 / L2 / L3 三级逐步展开，不直接给出可提交的完整答案；
          </li>
          <li>赛事提交、未完成判题或代码过长的提交暂不支持辅导。</li>
        </ul>
        <a-button type="primary" :loading="starting" @click="startFirst">
          <template #icon><icon-send /></template>
          开始 AI 辅导
        </a-button>
      </div>

      <!-- 会话消息 -->
      <div v-else-if="session" class="conversation">
        <div v-if="session.messages.items.length === 0" class="waiting-hint">
          <template v-if="activeTaskId">
            {{ task ? statusLabel(task.status) : "正在创建任务" }}…
          </template>
          <template v-else
            >暂无辅导记录，可点击下方输入问题或刷新重试。</template
          >
        </div>

        <div
          v-for="message in session.messages.items"
          :key="message.sequenceNo"
          class="message-row"
          :class="message.role === 'USER' ? 'from-user' : 'from-assistant'"
        >
          <div class="message-meta">
            <span>{{ message.role === "USER" ? "我" : "AI 助教" }}</span>
            <a-tag size="small" color="gray">{{
              intentLabel(message.intent)
            }}</a-tag>
            <a-tag
              v-if="message.taskStatus === 'FAILED'"
              size="small"
              color="red"
            >
              未生成提示
            </a-tag>
            <a-button
              v-if="message.role === 'USER' && message.taskStatus === 'FAILED'"
              size="mini"
              type="primary"
              :loading="sending"
              :disabled="!!activeTaskId"
              @click="retryUserMessage(message)"
            >
              重试
            </a-button>
          </div>
          <div v-if="message.role === 'USER'" class="user-bubble">
            {{ message.content }}
          </div>
          <TutoringResultCard
            v-else-if="message.result"
            :result="message.result"
          />
        </div>

        <div v-if="!activeTaskId && session.activeTaskId" class="waiting-hint">
          检测到进行中的任务，正在恢复进度…
        </div>

        <!-- 追问输入 -->
        <div class="ask-box">
          <a-textarea
            v-model="input"
            placeholder="输入你的问题，例如：为什么累加结果不对？能再具体一点吗？"
            :max-length="2000"
            show-word-limit
            :auto-size="{ minRows: 2, maxRows: 5 }"
            :disabled="!!activeTaskId || sending"
          />
          <div class="ask-actions">
            <a-radio-group
              v-model="intent"
              type="button"
              size="small"
              :disabled="!!activeTaskId || sending"
            >
              <a-radio value="EXPLAIN">解释当前提示</a-radio>
              <a-radio value="MORE_HINT">需要更具体的提示</a-radio>
            </a-radio-group>
            <a-button
              type="primary"
              :loading="sending"
              :disabled="!!activeTaskId || !input.trim()"
              @click="submitFollowUp()"
            >
              发送
            </a-button>
          </div>
        </div>
      </div>
    </a-spin>
  </div>
</template>

<script setup lang="ts">
import {
  computed,
  defineProps,
  onBeforeUnmount,
  onMounted,
  ref,
  withDefaults,
} from "vue";
import { Message } from "@arco-design/web-vue";
import TutoringResultCard from "@/components/TutoringResultCard.vue";
import {
  TutoringApiError,
  TutoringMessage,
  TutoringSessionView,
  TutoringTaskStatus,
  TutoringTaskView,
  clearTutoringKey,
  createTutoringTask,
  getTutoringSession,
  getTutoringTask,
  intentLabel,
  listTutoringSessions,
  loadStoredTutoring,
  saveStoredTutoring,
  sendTutoringMessage,
  stableTutoringKey,
  statusLabel,
  tutoringErrorText,
} from "@/api/tutoring";

const props = withDefaults(
  defineProps<{
    submissionId: string;
    initialSessionId?: string;
  }>(),
  { initialSessionId: "" }
);

const session = ref<TutoringSessionView | null>(null);
const task = ref<TutoringTaskView | null>(null);
const activeTaskId = ref<string | null>(null);
const loading = ref(true);
const starting = ref(false);
const sending = ref(false);
const errorMessage = ref("");
const notice = ref("");
const pollTimedOut = ref(false);
const input = ref("");
const intent = ref<"EXPLAIN" | "MORE_HINT">("EXPLAIN");
const lastFailedTask = ref<TutoringTaskView | null>(null);
const lastFailedFirst = ref(false);
const lastFollowUp = ref<{
  content: string;
  intent: "EXPLAIN" | "MORE_HINT";
} | null>(null);

/** 7.4：刷新后从失败的 USER 消息恢复原始内容与意图，不依赖内存 */
const failedUserMessage = computed<TutoringMessage | null>(() => {
  const items = session.value?.messages.items ?? [];
  // 只有“当前最后一轮用户消息”失败时才提示重试；历史失败消息保留在记录中，但不覆盖后续成功结果。
  for (let i = items.length - 1; i >= 0; i -= 1) {
    const item = items[i];
    if (item.role === "USER") {
      return item.taskStatus === "FAILED" ? item : null;
    }
    if (item.role === "ASSISTANT") return null;
  }
  return null;
});

/** 首次任务失败：会话已创建但没有消息，且当前无活跃任务 */
const emptySessionNeedsRetry = computed(
  () =>
    !!session.value &&
    !activeTaskId.value &&
    !loading.value &&
    !starting.value &&
    !sending.value &&
    session.value.messages.items.length === 0 &&
    session.value.messages.hasMore === false
);

const showFirstRetry = computed(
  () => lastFailedFirst.value || emptySessionNeedsRetry.value
);

const canRetry = computed(
  () =>
    !!failedUserMessage.value ||
    !!lastFollowUp.value ||
    !!lastFailedTask.value ||
    showFirstRetry.value
);

const retryAlertText = computed(() => {
  if (errorMessage.value) return errorMessage.value;
  if (failedUserMessage.value) {
    return "该次追问未生成提示，可重试（将保留原始问题与意图）";
  }
  if (showFirstRetry.value) return "首次辅导未完成，可重试";
  return "";
});

let pollTimer: number | undefined;
let pollStartedAt = 0;

const TERMINAL: TutoringTaskStatus[] = ["SUCCEEDED", "FAILED"];
const POLL_MAX_MS = 10 * 60 * 1000;
const scopeFirst = () => `codeoj:tutoring:first:${props.submissionId}`;
const scopeFollow = (sessionId: string) =>
  `codeoj:tutoring:follow:${sessionId}`;

const taskTagColor = computed(() => {
  if (!task.value) return "gray";
  if (task.value.status === "SUCCEEDED") return "green";
  if (task.value.status === "FAILED") return "red";
  if (task.value.status === "RETRY_WAIT") return "orange";
  return "arcoblue";
});

const stopPolling = () => {
  if (pollTimer !== undefined) {
    window.clearTimeout(pollTimer);
    pollTimer = undefined;
  }
};

const loadAllMessages = async (sessionId: string) => {
  let view = await getTutoringSession(sessionId, 0, 50);
  let guard = 0;
  while (view.messages.hasMore && guard < 10) {
    const next = await getTutoringSession(
      sessionId,
      view.messages.nextAfterSequenceNo,
      50
    );
    view.messages.items = view.messages.items.concat(next.messages.items);
    view.messages.hasMore = next.messages.hasMore;
    view.messages.nextAfterSequenceNo = next.messages.nextAfterSequenceNo;
    guard += 1;
  }
  // 后端全局把 Long 序列化为字符串，这里统一还原为数字，避免追问时版本字段类型错误
  view.version = Number(view.version);
  view.messages.nextAfterSequenceNo = Number(view.messages.nextAfterSequenceNo);
  view.messages.items = view.messages.items.map((item) => ({
    ...item,
    sequenceNo: Number(item.sequenceNo),
  }));
  session.value = view;
  return view;
};

const loadSession = async (sessionId: string) => {
  try {
    return await loadAllMessages(sessionId);
  } catch (error) {
    if (
      error instanceof TutoringApiError &&
      error.errorCode === "AI_NOT_FOUND"
    ) {
      saveStoredTutoring(props.submissionId, null);
      session.value = null;
      return null;
    }
    throw error;
  }
};

const init = async () => {
  loading.value = true;
  errorMessage.value = "";
  notice.value = "";
  pollTimedOut.value = false;
  lastFailedTask.value = null;
  lastFailedFirst.value = false;
  stopPolling();
  try {
    const stored = loadStoredTutoring(props.submissionId);
    let sessionId = props.initialSessionId || stored?.sessionId || "";
    if (!sessionId) {
      const list = await listTutoringSessions(0, 50);
      const found = list.items.find(
        (item) => item.submissionId === props.submissionId
      );
      if (found) sessionId = found.sessionId;
    }
    if (!sessionId) {
      session.value = null;
      activeTaskId.value = null;
      saveStoredTutoring(props.submissionId, null);
      return;
    }
    const loaded = await loadSession(sessionId);
    if (!loaded) {
      activeTaskId.value = null;
      return;
    }
    const active =
      loaded.activeTaskId ||
      (stored?.sessionId === sessionId ? stored?.activeTaskId : null);
    if (active) {
      await resumeTask(active);
    } else {
      activeTaskId.value = null;
      task.value = null;
    }
  } catch (error) {
    errorMessage.value = tutoringErrorText(error);
  } finally {
    loading.value = false;
  }
};

const startPolling = (taskId: string) => {
  stopPolling();
  pollStartedAt = Date.now();
  pollTimedOut.value = false;
  const tick = async () => {
    if (Date.now() - pollStartedAt > POLL_MAX_MS) {
      pollTimedOut.value = true;
      stopPolling();
      return;
    }
    try {
      const view = await getTutoringTask(taskId);
      task.value = view;
      if (TERMINAL.includes(view.status)) {
        await handleTerminal(view);
        return;
      }
    } catch (error) {
      const apiError = error as TutoringApiError;
      if (
        apiError instanceof TutoringApiError &&
        apiError.errorCode === "AI_NOT_FOUND"
      ) {
        stopPolling();
        activeTaskId.value = null;
        errorMessage.value = tutoringErrorText(error);
        return;
      }
      // 临时网络错误继续轮询
    }
    const interval = Date.now() - pollStartedAt < 30000 ? 2000 : 5000;
    pollTimer = window.setTimeout(tick, interval);
  };
  tick();
};

const handleTerminal = async (view: TutoringTaskView) => {
  stopPolling();
  if (view.status === "SUCCEEDED") {
    activeTaskId.value = null;
    lastFailedTask.value = null;
    lastFailedFirst.value = false;
    saveStoredTutoring(props.submissionId, {
      sessionId: view.sessionId,
      activeTaskId: null,
    });
    clearTutoringKey(scopeFirst());
    clearTutoringKey(scopeFollow(view.sessionId));
    lastFollowUp.value = null;
    try {
      await loadSession(view.sessionId);
    } catch (error) {
      errorMessage.value = tutoringErrorText(error);
    }
  } else {
    activeTaskId.value = null;
    lastFailedTask.value = view;
    saveStoredTutoring(props.submissionId, {
      sessionId: view.sessionId || session.value?.sessionId || "",
      activeTaskId: null,
    });
    errorMessage.value = view.userMessage || "AI 辅导暂时不可用，请稍后重试";
    if (view.sessionId) {
      try {
        await loadSession(view.sessionId);
      } catch {
        // 失败状态以任务查询结果为准
      }
    }
  }
};

const resumeTask = async (taskId: string) => {
  activeTaskId.value = taskId;
  task.value = null;
  try {
    const view = await getTutoringTask(taskId);
    task.value = view;
    if (TERMINAL.includes(view.status)) {
      await handleTerminal(view);
    } else {
      startPolling(taskId);
    }
  } catch (error) {
    activeTaskId.value = null;
    errorMessage.value = tutoringErrorText(error);
  }
};

const startFirst = async (forceNewKey = false) => {
  if (starting.value) return;
  starting.value = true;
  errorMessage.value = "";
  notice.value = "";
  pollTimedOut.value = false;
  try {
    if (forceNewKey) clearTutoringKey(scopeFirst());
    const payload = { submissionId: props.submissionId };
    const key = await stableTutoringKey(scopeFirst(), payload);
    const result = await createTutoringTask(props.submissionId, key);
    clearTutoringKey(scopeFirst());
    lastFailedTask.value = null;
    lastFailedFirst.value = false;
    lastFollowUp.value = null;
    saveStoredTutoring(props.submissionId, {
      sessionId: result.sessionId,
      activeTaskId: result.taskId,
    });
    activeTaskId.value = result.taskId;
    await loadSession(result.sessionId);
    task.value = {
      taskId: result.taskId,
      sessionId: result.sessionId,
      submissionId: props.submissionId,
      turnNo: session.value?.messages.items.length ? 2 : 1,
      intent: "FIRST",
      status: result.status,
      allowedHintLevel: result.allowedHintLevel,
      createdAt: new Date().toISOString(),
      updatedAt: new Date().toISOString(),
    };
    startPolling(result.taskId);
  } catch (error) {
    if (
      error instanceof TutoringApiError &&
      error.errorCode === "AI_TASK_ACTIVE" &&
      error.reason
    ) {
      notice.value = "当前已有进行中的辅导任务，已为你恢复进度";
      await loadSession(sessionOfSubmission());
      await resumeTask(error.reason);
    } else if (
      error instanceof TutoringApiError &&
      error.errorCode === "AI_SESSION_VERSION_CONFLICT"
    ) {
      const loaded = await findAndLoadSession();
      if (loaded) {
        errorMessage.value = tutoringErrorText(error);
      } else {
        errorMessage.value = tutoringErrorText(error);
        lastFailedFirst.value = true;
      }
    } else {
      errorMessage.value = tutoringErrorText(error);
      const stored = loadStoredTutoring(props.submissionId);
      if (!stored?.sessionId && !session.value) {
        lastFailedFirst.value = true;
      }
    }
  } finally {
    starting.value = false;
  }
};

const sessionOfSubmission = () => {
  if (session.value?.sessionId) return session.value.sessionId;
  return loadStoredTutoring(props.submissionId)?.sessionId ?? "";
};

const findAndLoadSession = async () => {
  try {
    const list = await listTutoringSessions(0, 50);
    const found = list.items.find(
      (item) => item.submissionId === props.submissionId
    );
    if (!found) return null;
    return await loadSession(found.sessionId);
  } catch {
    return null;
  }
};

const submitFollowUp = async (options?: {
  content?: string;
  intent?: "EXPLAIN" | "MORE_HINT";
  forceNewKey?: boolean;
}) => {
  if (!session.value || sending.value || activeTaskId.value) return;
  const content = (options?.content ?? input.value).trim();
  const chosenIntent = options?.intent ?? intent.value;
  if (content.length < 1) {
    Message.warning("请输入你的问题");
    return;
  }
  if (content.length > 2000) {
    Message.warning("问题过长，请控制在 2000 字以内");
    return;
  }
  sending.value = true;
  errorMessage.value = "";
  notice.value = "";
  pollTimedOut.value = false;
  const sessionId = session.value.sessionId;
  const scope = scopeFollow(sessionId);
  try {
    if (options?.forceNewKey) clearTutoringKey(scope);
    const payload = { sessionId, content, intent: chosenIntent };
    const key = await stableTutoringKey(scope, payload);
    const result = await sendTutoringMessage(sessionId, {
      content,
      intent: chosenIntent,
      requestKey: key,
      expectedSessionVersion: Number(session.value.version),
    });
    clearTutoringKey(scope);
    lastFollowUp.value = { content, intent: chosenIntent };
    if (!options) input.value = "";
    lastFailedTask.value = null;
    lastFailedFirst.value = false;
    saveStoredTutoring(props.submissionId, {
      sessionId: result.sessionId,
      activeTaskId: result.taskId,
    });
    activeTaskId.value = result.taskId;
    await loadSession(result.sessionId);
    task.value = {
      taskId: result.taskId,
      sessionId: result.sessionId,
      submissionId: props.submissionId,
      turnNo: 0,
      intent: chosenIntent,
      status: result.status,
      allowedHintLevel: result.allowedHintLevel,
      createdAt: new Date().toISOString(),
      updatedAt: new Date().toISOString(),
    };
    startPolling(result.taskId);
  } catch (error) {
    if (
      error instanceof TutoringApiError &&
      error.errorCode === "AI_TASK_ACTIVE" &&
      error.reason
    ) {
      notice.value = "当前已有进行中的任务，已为你恢复进度";
      await resumeTask(error.reason);
    } else if (
      error instanceof TutoringApiError &&
      error.errorCode === "AI_SESSION_VERSION_CONFLICT"
    ) {
      clearTutoringKey(scope);
      await loadSession(sessionId);
      errorMessage.value = tutoringErrorText(error);
    } else if (
      error instanceof TutoringApiError &&
      error.errorCode === "AI_INTENT_NOT_ALLOWED"
    ) {
      clearTutoringKey(scope);
      errorMessage.value = tutoringErrorText(error);
    } else {
      errorMessage.value = tutoringErrorText(error);
    }
  } finally {
    sending.value = false;
  }
};

const retryUserMessage = async (message: TutoringMessage) => {
  if (message.intent !== "EXPLAIN" && message.intent !== "MORE_HINT") return;
  errorMessage.value = "";
  notice.value = "";
  await submitFollowUp({
    content: message.content ?? "",
    intent: message.intent,
    forceNewKey: true,
  });
};

const retryFailed = async () => {
  errorMessage.value = "";
  notice.value = "";
  // 优先使用会话历史中失败 USER 消息的原文与意图（刷新后仍可用）
  const failedMessage = failedUserMessage.value;
  if (failedMessage && failedMessage.content) {
    await retryUserMessage(failedMessage);
  } else if (lastFollowUp.value) {
    await submitFollowUp({
      content: lastFollowUp.value.content,
      intent: lastFollowUp.value.intent,
      forceNewKey: true,
    });
  } else if (showFirstRetry.value) {
    await startFirst(true);
  } else if (session.value) {
    await loadSession(session.value.sessionId);
  }
};

onMounted(init);
onBeforeUnmount(stopPolling);
</script>

<style scoped>
.tutoring-panel {
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.panel-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
.panel-title {
  margin: 0;
  font-size: 18px;
}
.panel-subtitle {
  margin-top: 4px;
  color: #86909c;
  font-size: 12px;
}
.panel-alert {
  margin-bottom: 4px;
}
.empty-state {
  padding: 24px 8px;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 12px;
}
.empty-title {
  margin: 0;
  font-weight: 600;
}
.empty-tips {
  margin: 0;
  padding-left: 18px;
  color: #4e5969;
  line-height: 1.8;
}
.conversation {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.waiting-hint {
  color: #4e5969;
  background: #f7f8fa;
  border-radius: 8px;
  padding: 12px 14px;
}
.message-row {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 14px;
  border-radius: 10px;
}
.from-assistant {
  background: #f7f8fa;
}
.from-user {
  background: #e8f3ff;
}
.message-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: #4e5969;
}
.user-bubble {
  white-space: pre-wrap;
  word-break: break-word;
  line-height: 1.7;
}
.ask-box {
  display: flex;
  flex-direction: column;
  gap: 10px;
  border-top: 1px solid #f2f3f5;
  padding-top: 12px;
}
.ask-actions {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
</style>
