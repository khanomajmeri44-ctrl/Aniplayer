import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import { DEFAULT_LOCALE, i18nStore } from "./i18n";
import { themeStore } from "./lib/theme";
import { recoverChunk } from "./lib/chunkRecovery";
import "./styles.css";
import "./browse.css";
import "./responsive.css";

// 首帧前同步恢复上次会话的主题与语言：启动屏/登录页跟随用户选择，
// 不闪默认（认证解析后再按账号精确校正）。
// 语言：显式选择/账号校正过的快照直接恢复；无快照的首次访问跟随浏览器
// 语言（不落快照，保持跟随模式，匹配不上回退简体中文）。
themeStore.loadLastSnapshot();
if (!i18nStore.loadLastSnapshot()) {
  const detected = i18nStore.browserLocale();
  i18nStore.setLocale(detected ?? DEFAULT_LOCALE, { persist: false });
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { staleTime: 30_000, retry: 1, refetchOnWindowFocus: false },
    mutations: { retry: 0 },
  },
});

window.addEventListener("vite:preloadError", recoverChunk);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
