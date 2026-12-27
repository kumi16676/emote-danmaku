<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import {
  NButton, NCard, NInput, NSelect, NSpace, NSwitch, NTag, useMessage,
} from "naive-ui";
import { useAppStore } from "../stores/app";
import { api } from "../api";

const store = useAppStore();
const message = useMessage();
const qrResult = ref<Record<string, unknown> | null>(null);
const probeResult = ref<Record<string, unknown> | null>(null);
const probing = ref(false);

const form = reactive({
  role: "emote",
  cookie: "",
  mid: "",
  uname: "",
  verify: false,
});

const roleOptions = [
  { label: "表情（emote）", value: "emote" },
  { label: "投稿（upload）", value: "upload" },
  { label: "录制（record）", value: "record" },
];

async function saveCookie() {
  if (!form.cookie.trim()) {
    message.warning("请粘贴 Cookie");
    return;
  }
  try {
    await store.saveCookie({ ...form });
    message.success("Cookie 已保存到工作目录 secrets/（接口只返回脱敏结果）");
    form.cookie = "";
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  }
}

async function verify(id: number) {
  try {
    const res = await store.verifyAccount(id);
    message[res.last_check_ok ? "success" : "warning"](res.last_check_msg || "验证完成");
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  }
}

async function startQr() {
  try {
    qrResult.value = await api.post<Record<string, unknown>>("/api/accounts/biliup-qr", {});
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  }
}

async function probeLines() {
  probing.value = true;
  try {
    probeResult.value = await store.probeLines();
  } catch (err) {
    message.error(err instanceof Error ? err.message : String(err));
  } finally {
    probing.value = false;
  }
}

onMounted(() => {
  store.loadHealth().catch(() => undefined);
});
</script>

<template>
  <div class="page">
    <h2>账号与设置</h2>
    <n-space vertical :size="16">
      <n-card size="small" title="保存 Cookie（仅写入 .emote-app/secrets/）">
        <n-space align="center" :wrap="true">
          <n-select v-model:value="form.role" :options="roleOptions" style="width: 170px" />
          <n-input v-model:value="form.mid" placeholder="mid（可选）" style="width: 140px" />
          <n-input v-model:value="form.uname" placeholder="用户名（可选）" style="width: 150px" />
          <span class="muted">保存后立即验证</span>
          <n-switch v-model:value="form.verify" />
        </n-space>
        <n-input
          v-model:value="form.cookie"
          type="textarea"
          :rows="3"
          placeholder="SESSDATA=...; bili_jct=...; DedeUserID=..."
          style="margin-top: 10px"
        />
        <n-space style="margin-top: 10px">
          <n-button type="primary" @click="saveCookie">保存 Cookie</n-button>
          <n-button @click="startQr">biliup 扫码登录</n-button>
        </n-space>
        <div v-if="qrResult" class="mono result-box">{{ JSON.stringify(qrResult, null, 2) }}</div>
      </n-card>

      <n-card size="small" title="账号列表">
        <div v-if="!store.accounts.length" class="muted">暂无账号凭据</div>
        <table v-else class="data-table">
          <thead>
            <tr><th>角色</th><th>mid</th><th>用户名</th><th>凭据</th><th>状态</th><th>操作</th></tr>
          </thead>
          <tbody>
            <tr v-for="acc in store.accounts" :key="acc.id">
              <td>{{ acc.role }}</td>
              <td>{{ acc.mid || "-" }}</td>
              <td>{{ acc.uname || "-" }}</td>
              <td class="mono">{{ acc.secret_ref || "-" }}</td>
              <td>
                <n-tag size="small" :type="acc.last_check_ok ? 'success' : 'warning'">
                  {{ acc.last_check_ok ? "正常" : (acc.last_check_msg || "未验证") }}
                </n-tag>
              </td>
              <td><n-button size="tiny" @click="verify(acc.id)">验证</n-button></td>
            </tr>
          </tbody>
        </table>
      </n-card>

      <n-card size="small" title="工具体检与 UPOS 线路测速">
        <div class="tool-grid">
          <div v-for="(item, key) in store.health?.tools || {}" :key="key" class="tool-item">
            <b>{{ key }}</b>
            <n-tag size="small" :type="item.available ? 'success' : 'warning'">{{ item.available ? "可用" : "未找到" }}</n-tag>
            <span class="muted mono">{{ item.path || "-" }}</span>
          </div>
        </div>
        <n-space style="margin-top: 12px">
          <n-button :loading="probing" @click="probeLines">并发探测 UPOS 线路</n-button>
        </n-space>
        <div v-if="probeResult" class="mono result-box">{{ JSON.stringify(probeResult, null, 2) }}</div>
      </n-card>
    </n-space>
  </div>
</template>

<style scoped>
.data-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.data-table th, .data-table td { text-align: left; padding: 8px 10px; border-bottom: 1px solid #262936; }
.data-table th { color: #8b93a7; font-weight: 500; }
.tool-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
.tool-item { display: flex; flex-direction: column; gap: 4px; }
.result-box { background: #14161c; padding: 10px; border-radius: 8px; margin-top: 10px; max-height: 200px; overflow: auto; }
</style>
