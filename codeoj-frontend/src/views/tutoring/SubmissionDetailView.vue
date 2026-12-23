<template>
  <div id="submissionDetailView" class="list-page">
    <div class="page-head">
      <h2 class="page-title">提交详情 #{{ submissionId }}</h2>
      <a-space>
        <a-button @click="router.push('/question_submit')">
          <template #icon><icon-left /></template>
          返回提交记录
        </a-button>
        <a-button :loading="loading" @click="loadSubmission">
          <template #icon><icon-refresh /></template>
          刷新
        </a-button>
      </a-space>
    </div>

    <a-alert v-if="errorMessage" type="error" class="detail-alert">
      {{ errorMessage }}
    </a-alert>

    <a-spin :loading="loading" style="width: 100%">
      <div v-if="submission" class="app-card detail-card">
        <a-space wrap>
          <a-tag color="arcoblue">提交号 {{ submission.id }}</a-tag>
          <a-tag>题目 {{ submission.questionId }}</a-tag>
          <a-tag>{{ submission.language }}</a-tag>
          <a-tag :color="statusColor">{{
            statusText(submission.status)
          }}</a-tag>
          <a-tag v-if="submission.executionStatus" color="gray">
            {{ submission.executionStatus }}
          </a-tag>
          <span class="detail-time">{{
            formatTime(submission.createTime)
          }}</span>
        </a-space>

        <a-divider />

        <div class="detail-tutoring">
          <div>
            <h3 class="detail-title">AI 编程辅导</h3>
            <p class="detail-desc">{{ eligibilityText(submission) }}</p>
          </div>
          <a-tooltip :content="eligibilityText(submission)">
            <a-button
              type="primary"
              :disabled="!canTutor(submission)"
              @click="openTutoring"
            >
              {{ canTutor(submission) ? "AI 辅导" : "暂不可用" }}
            </a-button>
          </a-tooltip>
        </div>

        <template v-if="submission.judgeInfo">
          <a-divider />
          <div class="detail-section-title">判题信息</div>
          <pre class="detail-pre">{{
            formatJudgeInfo(submission.judgeInfo)
          }}</pre>
        </template>

        <template v-if="submission.code">
          <a-divider />
          <div class="detail-section-title">提交代码</div>
          <pre class="detail-pre">{{ submission.code }}</pre>
        </template>
      </div>

      <div v-else-if="!loading && !errorMessage" class="app-card detail-empty">
        未找到该提交，或你无权查看。
      </div>
    </a-spin>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, withDefaults, defineProps, watch } from "vue";
import { useRouter } from "vue-router";
import { QuestionControllerService } from "../../../generated";

interface Props {
  id: string;
}

const props = withDefaults(defineProps<Props>(), { id: "" });
const router = useRouter();

const loading = ref(false);
const errorMessage = ref("");
const submission = ref<any | null>(null);

const submissionId = computed(() => String(props.id || ""));

const canTutor = (record: any) =>
  record.status === 2 &&
  record.executionStatus === "COMPLETED" &&
  !record.contestId;

const eligibilityText = (record: any) => {
  if (canTutor(record)) return "该提交已通过判题，可发起或继续 AI 编程辅导。";
  if (record.contestId) return "赛事提交暂不支持 AI 辅导。";
  if (record.executionStatus === "NEEDS_ATTENTION") {
    return "平台判题异常，暂不支持 AI 辅导。";
  }
  if (record.executionStatus && record.executionStatus !== "COMPLETED") {
    return "判题尚未完成，完成后即可使用 AI 辅导。";
  }
  return "仅判题成功完成的普通练习提交可使用 AI 辅导。";
};

const statusText = (status?: number) => {
  if (status === 0) return "等待判题";
  if (status === 1) return "判题中";
  if (status === 2) return "判题完成";
  if (status === 3) return "判题失败";
  return "未知状态";
};

const statusColor = computed(() => {
  if (submission.value?.status === 2) return "green";
  if (submission.value?.status === 3) return "red";
  return "orange";
});

const formatTime = (value?: string) =>
  value ? new Date(value).toLocaleString() : "—";

const formatJudgeInfo = (value: unknown) => {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
};

const loadSubmission = async () => {
  loading.value = true;
  errorMessage.value = "";
  try {
    // 现有接口仅提供分页列表；按 id 在最近提交中查找，避免新增未约定的后端接口
    let found: any = null;
    for (let current = 1; current <= 10 && !found; current += 1) {
      const res =
        await QuestionControllerService.listQuestionSubmitByPageUsingPost({
          current,
          pageSize: 100,
        });
      if (res.code !== 0) {
        errorMessage.value = res.message || "加载提交失败";
        break;
      }
      const records: any[] = res.data?.records ?? [];
      found = records.find((item) => String(item.id) === submissionId.value);
      if (records.length < 100) break;
    }
    submission.value = found;
    if (!found && !errorMessage.value) {
      errorMessage.value = "未找到该提交，或你无权查看";
    }
  } catch (error) {
    const failure = error as { body?: { message?: string }; message?: string };
    errorMessage.value =
      failure?.body?.message ?? failure?.message ?? "加载提交失败";
  } finally {
    loading.value = false;
  }
};

const openTutoring = () => {
  router.push(`/tutoring/${encodeURIComponent(submissionId.value)}`);
};

watch(submissionId, loadSubmission, { immediate: true });
</script>

<style scoped>
.detail-card {
  padding: 20px;
}
.detail-alert {
  margin-bottom: 12px;
}
.detail-time {
  color: #86909c;
  font-size: 12px;
}
.detail-tutoring {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
}
.detail-title {
  margin: 0 0 4px;
  font-size: 16px;
}
.detail-desc {
  margin: 0;
  color: #4e5969;
}
.detail-section-title {
  font-weight: 600;
  margin-bottom: 8px;
}
.detail-pre {
  margin: 0;
  padding: 12px;
  background: #f7f8fa;
  border-radius: 8px;
  overflow: auto;
  max-height: 420px;
  white-space: pre-wrap;
  word-break: break-word;
}
.detail-empty {
  padding: 40px;
  text-align: center;
  color: #86909c;
}
</style>
