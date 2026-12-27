<script setup lang="ts">
import { computed, onMounted, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  NConfigProvider,
  NLayout,
  NLayoutContent,
  NLayoutSider,
  NMenu,
  darkTheme,
  type MenuOption,
} from "naive-ui";
import { useAppStore } from "./stores/app";

const store = useAppStore();
const route = useRoute();
const router = useRouter();

const menuOptions: MenuOption[] = [
  { label: "总览仪表盘", key: "/" },
  { label: "房间与自动化", key: "/rooms" },
  { label: "预设中心", key: "/profiles" },
  { label: "任务队列", key: "/tasks" },
  { label: "表情库", key: "/emotes" },
  { label: "账号与设置", key: "/accounts" },
];

const activeKey = computed(() => route.path);

onMounted(async () => {
  try {
    await store.loadWorkspace();
  } catch (err) {
    store.lastError = String(err);
  }
  if (store.workspace.initialized) {
    await store.loadAll();
    store.connectWs();
  } else if (route.path !== "/setup") {
    router.replace("/setup");
  }
});

watch(
  () => store.workspace.initialized,
  (ok) => {
    if (ok) {
      store.connectWs();
      if (route.path === "/setup") router.replace("/");
    }
  },
);

function navigate(key: string) {
  router.push(key);
}
</script>

<template>
  <n-config-provider :theme="darkTheme">
    <n-layout v-if="store.workspace.initialized" style="height: 100vh" has-sider>
      <n-layout-sider bordered :width="210" content-style="display:flex;flex-direction:column;height:100%">
        <div class="brand">emote-danmaku</div>
        <n-menu :options="menuOptions" :value="activeKey" @update:value="navigate" />
        <div class="side-foot">
          <span :class="['dot', store.wsConnected ? 'ok' : 'bad']" />
          {{ store.wsConnected ? "WebSocket 已连接" : "WebSocket 未连接" }}
        </div>
      </n-layout-sider>
      <n-layout-content style="height: 100vh; overflow: auto">
        <router-view />
      </n-layout-content>
    </n-layout>
    <router-view v-else />
  </n-config-provider>
</template>

<style scoped>
.brand {
  padding: 18px 18px 12px;
  font-size: 17px;
  font-weight: 700;
  letter-spacing: 0.4px;
  color: #7fb7ff;
}
.side-foot {
  margin-top: auto;
  padding: 14px 18px;
  font-size: 12px;
  color: #8b93a7;
  border-top: 1px solid #262936;
}
.dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  margin-right: 6px;
}
.dot.ok { background: #3ddc97; }
.dot.bad { background: #e88080; }
</style>
