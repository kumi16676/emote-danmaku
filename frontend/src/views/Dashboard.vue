<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { NAlert, NButton, NCard, NProgress, NSpace, NTag, useMessage } from "naive-ui";
import { useAppStore } from "../stores/app";

const store = useAppStore();
const message = useMessage();
const busy = ref(false);

const activeTasks = computed(() =>
  store.tasks.filter((t) => ["PENDING", "RUNNING", "RETRY_WAIT"].includes(t.status)),
);

const diskText = computed(() => {
  const disk = store.health?.disk;
  if (!disk || disk.free_gb === undefined) return "未知";
  return `${disk.free_gb} GB 可用`;
});

async function refresh() {
  busy.value = true;
  try {
    await Promise.all([store.loadAll(), store.loadHealth()]);
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  } finally {
    busy.value = false;
  }
}

onMounted(() => {
  store.loadHealth().catch(() => undefined);
});
</script>

<template>
  <div class="page">
    <div class="toolbar">
      <h2>总览仪表盘</h2>
      <n-button size="small" :loading="busy" @click="refresh">刷新</n-button>
    </div>

    <n-space vertical :size="16">
      <n-alert v-for="a in store.alerts" :key="a.id" :type="a.type === 'disk_low' ? 'error' : 'warning'">
        [{{ a.type }}] {{ a.message }} <span class="muted">{{ a.ts }}</span>
      </n-alert>

      <div class="stat-grid">
        <n-card title="工作目录" size="small">
          <div class="mono">{{ store.workspace.path }}</div>
          <div class="muted" style="margin-top: 8px">
            成品：{{ store.workspace.outputs }}
          </div>
          <div class="muted">表情库：{{ store.workspace.emotes }}</div>
        </n-card>
        <n-card title="磁盘水位" size="small">
          <div style="font-size: 22px; margin-bottom: 6px">{{ diskText }}</div>
          <div class="muted">录制与压制前会检查 1.3× 余量，不足自动挂起</div>
        </n-card>
        <n-card title="运行中任务" size="small">
          <div style="font-size: 22px">{{ activeTasks.length }}</div>
          <div class="muted">总任务 {{ store.tasks.length }} 个</div>
        </n-card>
      </div>

      <n-card title="依赖体检" size="small">
        <div class="tool-grid">
          <div v-for="(item, key) in store.health?.tools || {}" :key="key" class="tool-item">
            <div class="tool-name">{{ key }}</div>
            <n-tag :type="item.available ? 'success' : 'warning'" size="small">
              {{ item.available ? "可用" : "未找到" }}
            </n-tag>
            <div class="muted mono">{{ item.path || "-" }}</div>
          </div>
        </div>
      </n-card>

      <n-card title="进行中的任务" size="small">
        <div v-if="!activeTasks.length" class="muted">当前没有排队或运行中的任务</div>
        <div v-for="task in activeTasks" :key="task.id" class="task-row">
          <div class="task-head">
            <span>#{{ task.id }} · {{ task.step }}</span>
            <n-tag size="small">{{ task.status }}</n-tag>
            <span class="muted">{{ task.speed_text }} {{ task.eta_sec ? `ETA ${Math.round(task.eta_sec)}s` : "" }}</span>
          </div>
          <n-progress type="line" :percentage="Math.round((task.progress_float || 0) * 100)" />
        </div>
      </n-card>
    </n-space>
  </div>
</template>

<style scoped>
.stat-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: 14px;
}
.tool-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px;
}
.tool-item { display: flex; flex-direction: column; gap: 6px; }
.tool-name { font-weight: 600; }
.task-row { padding: 8px 0; border-bottom: 1px solid #262936; }
.task-head { display: flex; gap: 10px; align-items: center; margin-bottom: 6px; }
</style>
