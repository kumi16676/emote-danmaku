<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import {
  NButton, NCard, NInput, NModal, NProgress, NSelect, NSpace, NTag, useMessage,
} from "naive-ui";
import { useAppStore } from "../stores/app";
import type { Task } from "../api";

const store = useAppStore();
const message = useMessage();
const logTaskId = ref<number | null>(null);
const showLog = ref(false);

const manual = reactive({
  video: "",
  xml: "",
  profile_id: null as number | null,
});

const profileOptions = computed(() =>
  store.profiles.map((p) => ({ label: p.name, value: p.id })),
);
const logLines = computed(() => (logTaskId.value ? store.logs[logTaskId.value] || [] : []));

const tagType: Record<string, "default" | "info" | "success" | "warning" | "error"> = {
  PENDING: "default",
  RUNNING: "info",
  RETRY_WAIT: "warning",
  SUCCEEDED: "success",
  FAILED: "error",
  CANCELLED: "warning",
  SKIPPED: "default",
};

async function submitManual() {
  if (!manual.video && !manual.xml) {
    message.warning("请填写视频或 XML 路径");
    return;
  }
  try {
    await store.createManualTask({
      video: manual.video || null,
      xml: manual.xml || null,
      profile_id: manual.profile_id,
    });
    message.success("任务已创建");
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  }
}

async function openLog(task: Task) {
  logTaskId.value = task.id;
  showLog.value = true;
  try {
    await store.loadTaskLog(task.id);
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  }
}

async function cancel(task: Task) {
  try {
    await store.cancelTask(task.id);
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  }
}

async function retry(task: Task) {
  try {
    await store.retryTask(task.id);
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  }
}

onMounted(() => {
  store.refreshTasks().catch(() => undefined);
});
</script>

<template>
  <div class="page">
    <h2>任务队列</h2>
    <n-card size="small" title="拖入 / 手动创建任务" style="margin-bottom: 16px">
      <n-space align="center" :wrap="true">
        <n-input v-model:value="manual.video" placeholder="视频路径（可留空）" style="width: 300px" />
        <n-input v-model:value="manual.xml" placeholder="弹幕 XML 路径（可留空）" style="width: 300px" />
        <n-select v-model:value="manual.profile_id" :options="profileOptions" clearable placeholder="预设" style="width: 160px" />
        <n-button type="primary" @click="submitManual">创建任务</n-button>
        <n-button @click="store.refreshTasks()">刷新</n-button>
      </n-space>
    </n-card>

    <n-card size="small" title="任务列表">
      <div v-if="!store.tasks.length" class="muted">暂无任务</div>
      <table v-else class="data-table">
        <thead>
          <tr>
            <th>#</th><th>步骤</th><th>状态</th><th>进度</th><th>速度 / ETA</th><th>尝试</th><th>错误 / BV</th><th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="task in store.tasks" :key="task.id">
            <td>{{ task.id }}</td>
            <td>{{ task.step }}</td>
            <td><n-tag size="small" :type="tagType[task.status] || 'default'">{{ task.status }}</n-tag></td>
            <td style="min-width: 120px">
              <n-progress type="line" :percentage="Math.round((task.progress_float || 0) * 100)" :show-indicator="true" />
            </td>
            <td>{{ task.speed_text || "-" }} {{ task.eta_sec ? `${Math.round(task.eta_sec)}s` : "" }}</td>
            <td>{{ task.attempt }}/{{ task.max_attempts }}</td>
            <td class="mono">{{ task.external_id || task.error_msg || "-" }}</td>
            <td>
              <n-space size="small">
                <n-button size="tiny" @click="openLog(task)">日志</n-button>
                <n-button v-if="['PENDING','RUNNING','RETRY_WAIT'].includes(task.status)" size="tiny" @click="cancel(task)">取消</n-button>
                <n-button v-if="['FAILED','CANCELLED','RETRY_WAIT'].includes(task.status)" size="tiny" type="primary" @click="retry(task)">重试</n-button>
              </n-space>
            </td>
          </tr>
        </tbody>
      </table>
    </n-card>

    <n-modal v-model:show="showLog" preset="card" :title="`任务 #${logTaskId} 日志`" style="width: 820px">
      <div class="log-box mono">{{ logLines.length ? logLines.join("\n") : "暂无日志" }}</div>
    </n-modal>
  </div>
</template>

<style scoped>
.data-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.data-table th, .data-table td { text-align: left; padding: 8px 10px; border-bottom: 1px solid #262936; vertical-align: middle; }
.data-table th { color: #8b93a7; font-weight: 500; }
.log-box { max-height: 60vh; overflow: auto; background: #14161c; padding: 12px; border-radius: 8px; }
</style>
