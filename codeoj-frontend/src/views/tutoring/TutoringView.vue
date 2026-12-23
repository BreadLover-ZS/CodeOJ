<template>
  <div id="tutoringView" class="list-page">
    <div class="page-head">
      <h2 class="page-title">
        {{ submissionId ? "AI 编程辅导" : "我的辅导会话" }}
      </h2>
      <a-space>
        <a-button v-if="submissionId" @click="router.push('/question_submit')">
          <template #icon><icon-left /></template>
          返回提交记录
        </a-button>
        <a-button v-if="!submissionId" :loading="loading" @click="loadSessions">
          <template #icon><icon-refresh /></template>
          刷新
        </a-button>
      </a-space>
    </div>

    <TutoringPanel
      v-if="submissionId"
      :submission-id="submissionId"
      :initial-session-id="initialSessionId"
    />

    <div v-else class="app-card table-card">
      <a-alert v-if="errorMessage" type="error" class="list-alert">{{
        errorMessage
      }}</a-alert>
      <a-table
        :columns="columns"
        :data="items"
        :loading="loading"
        :pagination="{
          showTotal: true,
          pageSize,
          current: page + 1,
          total,
          showJumper: true,
        }"
        @page-change="onPageChange"
      >
        <template #currentHintLevel="{ record }">
          <a-tag color="arcoblue">L{{ record.currentHintLevel }}</a-tag>
        </template>
        <template #status="{ record }">
          <a-tag v-if="record.activeTaskId" color="orange">进行中</a-tag>
          <span v-else>-</span>
        </template>
        <template #actions="{ record }">
          <a-button size="small" type="primary" @click="openSession(record)">
            {{ record.activeTaskId ? "继续辅导" : "查看辅导" }}
          </a-button>
        </template>
        <template #updatedAt="{ record }">
          {{ formatTime(record.lastMessageAt ?? record.updatedAt) }}
        </template>
      </a-table>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import TutoringPanel from "@/components/TutoringPanel.vue";
import {
  TutoringSessionListItem,
  listTutoringSessions,
  tutoringErrorText,
} from "@/api/tutoring";

const route = useRoute();
const router = useRouter();

const submissionId = computed(() => {
  const value = route.params.submissionId;
  return typeof value === "string" ? value : "";
});
const initialSessionId = computed(() => {
  const value = route.query.sessionId;
  return typeof value === "string" ? value : "";
});

const loading = ref(false);
const errorMessage = ref("");
const items = ref<TutoringSessionListItem[]>([]);
const total = ref(0);
const page = ref(0);
const size = ref(10);

const columns = [
  { title: "题目", dataIndex: "questionTitle" },
  { title: "提交号", dataIndex: "submissionId" },
  { title: "当前提示级别", slotName: "currentHintLevel" },
  { title: "辅导状态", slotName: "status" },
  { title: "最近更新", slotName: "updatedAt" },
  { title: "操作", slotName: "actions" },
];

const formatTime = (value?: string) =>
  value ? new Date(value).toLocaleString() : "—";

const loadSessions = async () => {
  loading.value = true;
  errorMessage.value = "";
  try {
    const result = await listTutoringSessions(page.value, size.value);
    items.value = result.items;
    total.value = result.total;
  } catch (error) {
    errorMessage.value = tutoringErrorText(error);
  } finally {
    loading.value = false;
  }
};

const onPageChange = (nextPage: number) => {
  page.value = nextPage - 1;
  loadSessions();
};

const openSession = (record: TutoringSessionListItem) => {
  router.push({
    path: `/tutoring/${encodeURIComponent(record.submissionId)}`,
    query: { sessionId: record.sessionId },
  });
};

watch(
  () => submissionId.value,
  (value) => {
    if (!value) {
      page.value = 0;
      loadSessions();
    }
  },
  { immediate: true }
);
</script>

<style scoped>
.list-alert {
  margin-bottom: 12px;
}
</style>
