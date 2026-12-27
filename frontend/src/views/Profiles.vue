<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import {
  NButton, NCard, NInput, NSelect, NSpace, NTabPane, NTabs, useMessage,
} from "naive-ui";
import { useAppStore } from "../stores/app";

const store = useAppStore();
const message = useMessage();
const selectedId = ref<number | null>(null);
const previewUrl = ref("");
const saving = ref(false);
const sections = ["danmaku", "emote", "encode", "split", "upload", "post"] as const;
type Section = (typeof sections)[number];
const labels: Record<Section, string> = {
  danmaku: "弹幕",
  emote: "表情",
  encode: "压制",
  split: "切分",
  upload: "投稿",
  post: "备份 / 清理",
};

const form = reactive({
  name: "",
  danmaku: "{}",
  emote: "{}",
  encode: "{}",
  split: "{}",
  upload: "{}",
  post: "{}",
});

const options = computed(() =>
  store.profiles.map((p) => ({ label: p.name, value: p.id })),
);

function loadProfile(id: number | null) {
  if (id === null) return;
  const p = store.profiles.find((x) => x.id === id);
  if (!p) return;
  form.name = p.name;
  for (const sec of sections) {
    form[sec] = JSON.stringify(p[sec] || {}, null, 2);
  }
  if (previewUrl.value) {
    URL.revokeObjectURL(previewUrl.value);
    previewUrl.value = "";
  }
}

watch(selectedId, (id) => loadProfile(id));

onMounted(() => {
  if (store.profiles.length && selectedId.value === null) {
    selectedId.value = store.profiles[0].id;
  }
});

function newProfile() {
  selectedId.value = null;
  form.name = "新预设";
  for (const sec of sections) form[sec] = "{}";
}

async function save() {
  saving.value = true;
  try {
    const payload: Record<string, unknown> = { name: form.name || "未命名预设" };
    for (const sec of sections) {
      try {
        payload[sec] = JSON.parse(form[sec] || "{}");
      } catch (err) {
        message.error(`${labels[sec]} JSON 格式错误：${String(err)}`);
        return;
      }
    }
    await store.saveProfile(payload, selectedId.value ?? undefined);
    if (selectedId.value === null && store.profiles.length) {
      selectedId.value = store.profiles[store.profiles.length - 1].id;
    }
    message.success("预设已保存");
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  } finally {
    saving.value = false;
  }
}

async function remove() {
  if (selectedId.value === null) return;
  try {
    await store.deleteProfile(selectedId.value);
    selectedId.value = store.profiles.length ? store.profiles[0].id : null;
    message.success("已删除预设");
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  }
}

async function preview() {
  if (selectedId.value === null) {
    message.warning("请先保存预设");
    return;
  }
  try {
    if (previewUrl.value) URL.revokeObjectURL(previewUrl.value);
    previewUrl.value = await store.previewProfile(selectedId.value, {});
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  }
}
</script>

<template>
  <div class="page">
    <h2>预设中心</h2>
    <n-space align="center" style="margin-bottom: 14px">
      <n-select v-model:value="selectedId" :options="options" placeholder="选择预设" style="width: 220px" />
      <n-button @click="newProfile">新建预设</n-button>
      <n-button type="primary" :loading="saving" @click="save">保存</n-button>
      <n-button @click="preview">生成单帧预览</n-button>
      <n-button v-if="selectedId !== null" type="error" @click="remove">删除</n-button>
    </n-space>

    <n-card size="small" style="margin-bottom: 14px">
      <n-input v-model:value="form.name" placeholder="预设名称" style="max-width: 320px" />
    </n-card>

    <div class="layout">
      <n-card size="small" title="参数（JSON）" style="flex: 1; min-width: 0">
        <n-tabs type="line">
          <n-tab-pane v-for="sec in sections" :key="sec" :name="sec" :tab="labels[sec]">
            <n-input v-model:value="form[sec]" type="textarea" :rows="16" class="mono" />
          </n-tab-pane>
        </n-tabs>
      </n-card>
      <n-card size="small" title="实时单帧预览" style="width: 420px; flex-shrink: 0">
        <img v-if="previewUrl" :src="previewUrl" alt="preview" style="width: 100%; border-radius: 8px" />
        <div v-else class="muted">点击「生成单帧预览」查看效果</div>
        <div class="muted" style="margin-top: 10px">
          标题模板：{{ (JSON.parse(form.upload || "{}").titleTemplate) || "（未配置）" }}
        </div>
      </n-card>
    </div>
  </div>
</template>

<style scoped>
.layout { display: flex; gap: 14px; align-items: flex-start; flex-wrap: wrap; }
.mono :deep(textarea) { font-family: Consolas, "Courier New", monospace; font-size: 12px; }
</style>
