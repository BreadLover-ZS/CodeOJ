<template>
  <div class="tutoring-result">
    <div class="result-head">
      <a-tag :color="levelColor" class="level-tag">
        提示级别 L{{ result.hintLevel }}
      </a-tag>
      <a-tag v-if="result.templateDegraded" color="orange">受限模板提示</a-tag>
      <a-tag v-if="result.retrievalDegraded" color="gray"
        >未检索到可靠知识依据</a-tag
      >
    </div>

    <section class="result-section">
      <h4>诊断</h4>
      <p class="diagnosis">{{ result.diagnosis }}</p>
    </section>

    <section class="result-section">
      <h4>提示</h4>
      <p class="hint">{{ result.hint }}</p>
    </section>

    <section v-if="result.knowledgePoints?.length" class="result-section">
      <h4>涉及知识点</h4>
      <a-space wrap>
        <a-tag
          v-for="point in result.knowledgePoints"
          :key="point"
          color="arcoblue"
        >
          {{ point }}
        </a-tag>
      </a-space>
    </section>

    <section v-if="result.citations?.length" class="result-section">
      <h4>参考依据</h4>
      <a-collapse :bordered="false" class="citation-collapse">
        <a-collapse-item
          v-for="citation in result.citations"
          :key="citation.chunkId"
          :header="citation.title"
        >
          <div class="citation-meta">
            文档 {{ citation.documentId }} · 版本 v{{
              citation.documentVersion
            }}
          </div>
        </a-collapse-item>
      </a-collapse>
    </section>

    <section v-if="result.followUpQuestion" class="result-section follow-up">
      <h4>想一想</h4>
      <p>{{ result.followUpQuestion }}</p>
    </section>

    <section class="result-section limitations">
      <h4>分析范围说明</h4>
      <p>{{ result.limitations }}</p>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, defineProps } from "vue";
import type { TutoringResult } from "@/api/tutoring";

const props = defineProps<{ result: TutoringResult }>();

const levelColor = computed(() => {
  if (props.result.hintLevel === 1) return "green";
  if (props.result.hintLevel === 2) return "arcoblue";
  return "orangered";
});
</script>

<style scoped>
.tutoring-result {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.result-head {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.result-section h4 {
  margin: 0 0 4px;
  font-size: 13px;
  color: #4e5969;
  font-weight: 600;
}
.result-section p {
  margin: 0;
  line-height: 1.7;
  color: #1d2129;
  white-space: pre-wrap;
  word-break: break-word;
}
.diagnosis {
  font-weight: 600;
}
.limitations p,
.citation-meta {
  color: #86909c;
  font-size: 12px;
}
.follow-up p {
  color: #165dff;
}
.citation-collapse {
  margin-top: 4px;
}
</style>
