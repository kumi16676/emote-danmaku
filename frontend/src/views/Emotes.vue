<script setup lang="ts">
import { computed, ref } from "vue";
import { NButton, NCard, NInput, NInputNumber, NSpace, useMessage } from "naive-ui";
import { useAppStore } from "../stores/app";
import { authToken } from "../api";

const store = useAppStore();
const message = useMessage();
const search = ref("");
const roomId = ref<number | null>(12345);
const missingTokens = ref("");
const missingResult = ref<Record<string, unknown> | null>(null);
const importing = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);

const filtered = computed(() => {
  const q = search.value.trim().toLowerCase();
  if (!q) return store.emotes;
  return store.emotes.filter((e) =>
    `${e.name || ""} ${e.unique || ""} ${e.id}`.toLowerCase().includes(q),
  );
});

function imageSrc(entry: { id: string; image_url?: string }) {
  const base = entry.image_url || `/api/emotes/${entry.id}/image`;
  const token = authToken();
  return token ? `${base}?token=${encodeURIComponent(token)}` : base;
}

function pickFiles() {
  fileInput.value?.click();
}

async function onFiles(event: Event) {
  const input = event.target as HTMLInputElement;
  if (!input.files || !input.files.length) return;
  importing.value = true;
  try {
    const res = await store.importEmoteFiles(input.files);
    message.success(`已导入 ${res.count} 个表情`);
    input.value = "";
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  } finally {
    importing.value = false;
  }
}

async function fetchRoom() {
  if (!roomId.value) {
    message.warning("请输入房间号");
    return;
  }
  try {
    const res = await store.fetchRoom(roomId.value);
    message.success(`拉取完成：新增 ${res.added ?? 0}，已存在 ${res.updated ?? 0}`);
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  }
}

async function fetchMissing() {
  const tokens = missingTokens.value
    .split(/[\s,，]+/)
    .map((x) => x.trim())
    .filter(Boolean)
    .map((x) => (x.startsWith("[") ? x : `[${x}]`));
  if (!tokens.length) {
    message.warning("请输入缺失表情名，例如 [doge] [妙啊]");
    return;
  }
  try {
    missingResult.value = await store.fetchMissing(tokens);
    message.success("补齐查询完成");
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  }
}

async function remove(id: string) {
  try {
    await store.deleteEmote(id);
    message.success("已删除");
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  }
}
</script>

<template>
  <div class="page">
    <h2>表情库</h2>
    <n-card size="small" style="margin-bottom: 16px">
      <n-space vertical :size="12">
        <n-space align="center" :wrap="true">
          <n-input v-model:value="search" placeholder="搜索表情名 / unique / id" style="width: 240px" />
          <n-button type="primary" :loading="importing" @click="pickFiles">导入图片</n-button>
          <input ref="fileInput" type="file" multiple accept="image/*" style="display:none" @change="onFiles" />
          <span class="muted">拖拽补图：导入一次永久复用</span>
        </n-space>
        <n-space align="center" :wrap="true">
          <n-input-number v-model:value="roomId" :min="1" placeholder="房间号" style="width: 140px" :show-button="false" />
          <n-button @click="fetchRoom">拉取直播间表情</n-button>
          <n-input v-model:value="missingTokens" placeholder="缺失表情，如 [doge] [妙啊]" style="width: 260px" />
          <n-button @click="fetchMissing">补齐缺失表情</n-button>
        </n-space>
        <div v-if="missingResult" class="mono result-box">{{ JSON.stringify(missingResult, null, 2) }}</div>
      </n-space>
    </n-card>

    <div v-if="!filtered.length" class="muted">表情库为空</div>
    <div class="card-grid">
      <div v-for="entry in filtered" :key="entry.id" class="emote-card">
        <img v-if="entry.exists !== false" :src="imageSrc(entry)" :alt="entry.name || entry.id" loading="lazy" />
        <div v-else class="missing-box">图片缺失</div>
        <div class="emote-name">{{ entry.name || "(未命名)" }}</div>
        <div class="muted">{{ entry.unique || entry.id.slice(0, 10) }}</div>
        <n-button size="tiny" type="error" style="margin-top: 6px" @click="remove(entry.id)">删除</n-button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.missing-box {
  height: 96px; display: flex; align-items: center; justify-content: center;
  background: #2a1f24; color: #e88080; border-radius: 6px; font-size: 12px;
}
.result-box { background: #14161c; padding: 10px; border-radius: 8px; max-height: 180px; overflow: auto; }
</style>
