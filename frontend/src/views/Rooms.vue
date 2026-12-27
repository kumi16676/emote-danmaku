<script setup lang="ts">
import { computed, reactive, ref } from "vue";
import { NButton, NCard, NInput, NInputNumber, NSelect, NSpace, NSwitch, NTag, useMessage } from "naive-ui";
import { useAppStore } from "../stores/app";

const store = useAppStore();
const message = useMessage();
const editing = ref<number | null>(null);

const form = reactive({
  room_id: 0,
  name: "",
  profile_id: null as number | null,
  auto_record: false,
  auto_pipeline: true,
});

const profileOptions = computed(() =>
  store.profiles.map((p) => ({ label: p.name, value: p.id })),
);

function reset() {
  editing.value = null;
  form.room_id = 0;
  form.name = "";
  form.profile_id = null;
  form.auto_record = false;
  form.auto_pipeline = true;
}

function edit(row: Record<string, unknown>) {
  editing.value = Number(row.room_id);
  form.room_id = Number(row.room_id);
  form.name = String(row.name || "");
  form.profile_id = row.profile_id === null || row.profile_id === undefined
    ? null
    : Number(row.profile_id);
  form.auto_record = Boolean(row.auto_record);
  form.auto_pipeline = Boolean(row.auto_pipeline);
}

async function save() {
  if (!form.room_id) {
    message.warning("请输入房间号");
    return;
  }
  try {
    await store.saveRoom({ ...form });
    message.success("房间已保存");
    reset();
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  }
}

async function remove(id: number) {
  try {
    await store.deleteRoom(id);
    message.success("已删除");
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  }
}
</script>

<template>
  <div class="page">
    <h2>房间与自动化</h2>
    <n-card size="small" :title="editing ? `编辑房间 ${editing}` : '新增房间'" style="margin-bottom: 16px">
      <n-space align="center" :wrap="true">
        <n-input-number v-model:value="form.room_id" placeholder="房间号" :min="1" :show-button="false" style="width: 140px" />
        <n-input v-model:value="form.name" placeholder="主播 / 房间名" style="width: 180px" />
        <n-select v-model:value="form.profile_id" :options="profileOptions" clearable placeholder="绑定预设" style="width: 180px" />
        <span class="muted">自动录制</span>
        <n-switch v-model:value="form.auto_record" />
        <span class="muted">全自动流水线</span>
        <n-switch v-model:value="form.auto_pipeline" />
        <n-button type="primary" @click="save">保存</n-button>
        <n-button v-if="editing" @click="reset">取消</n-button>
      </n-space>
    </n-card>

    <n-card size="small" title="房间列表">
      <div v-if="!store.rooms.length" class="muted">暂无房间，请先添加一个房间</div>
      <table v-else class="data-table">
        <thead>
          <tr>
            <th>房间号</th><th>名称</th><th>预设</th><th>自动录制</th><th>全自动</th><th>最近画质</th><th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in store.rooms" :key="row.room_id">
            <td>{{ row.room_id }}</td>
            <td>{{ row.name || "-" }}</td>
            <td>{{ store.profiles.find((p) => p.id === row.profile_id)?.name || "-" }}</td>
            <td><n-tag size="small" :type="row.auto_record ? 'success' : 'default'">{{ row.auto_record ? "开" : "关" }}</n-tag></td>
            <td><n-tag size="small" :type="row.auto_pipeline ? 'success' : 'default'">{{ row.auto_pipeline ? "开" : "关" }}</n-tag></td>
            <td>{{ row.last_qn ?? "-" }}</td>
            <td>
              <n-space size="small">
                <n-button size="tiny" @click="edit(row)">编辑</n-button>
                <n-button size="tiny" type="error" @click="remove(row.room_id)">删除</n-button>
              </n-space>
            </td>
          </tr>
        </tbody>
      </table>
    </n-card>
  </div>
</template>

<style scoped>
.data-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.data-table th, .data-table td { text-align: left; padding: 8px 10px; border-bottom: 1px solid #262936; }
.data-table th { color: #8b93a7; font-weight: 500; }
</style>
