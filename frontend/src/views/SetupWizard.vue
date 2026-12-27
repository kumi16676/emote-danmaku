<script setup lang="ts">
import { ref } from "vue";
import { useRouter } from "vue-router";
import { NAlert, NButton, NCard, NInput, NSpace, NTag, useMessage } from "naive-ui";
import { useAppStore } from "../stores/app";

const store = useAppStore();
const router = useRouter();
const message = useMessage();
const path = ref("D:/emote-workspace");
const busy = ref(false);

async function initialize() {
  if (!path.value.trim()) {
    message.warning("请输入工作目录路径");
    return;
  }
  busy.value = true;
  try {
    await store.initWorkspace(path.value.trim());
    await store.loadHealth().catch(() => undefined);
    message.success("工作目录已初始化");
    router.push("/");
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="setup-wrap">
    <n-card title="首次启动向导" style="max-width: 720px; width: 100%">
      <p class="muted">
        选择一个工作目录（可复用录播姬现有目录）。程序会在其中创建
        <code>recordings/</code>、<code>outputs/</code>、<code>emotes/</code> 与
        <code>.emote-app/</code>（数据库、日志、临时目录、凭据）。
      </p>
      <n-space vertical :size="14">
        <n-input v-model:value="path" placeholder="例如 D:/直播录播" />
        <n-button type="primary" :loading="busy" @click="initialize">
          初始化并进入控制台
        </n-button>
        <n-alert v-if="store.lastError" type="error">{{ store.lastError }}</n-alert>
        <div v-if="store.health" class="tools">
          <div v-for="(item, key) in store.health.tools || {}" :key="key" class="tool-row">
            <span>{{ key }}</span>
            <n-tag :type="item.available ? 'success' : 'warning'" size="small">
              {{ item.available ? "可用" : "未找到" }}
            </n-tag>
            <span class="muted">{{ item.path || "" }}</span>
          </div>
        </div>
      </n-space>
    </n-card>
  </div>
</template>

<style scoped>
.setup-wrap {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  box-sizing: border-box;
}
.tools { display: flex; flex-direction: column; gap: 8px; }
.tool-row { display: flex; gap: 10px; align-items: center; font-size: 13px; }
</style>
