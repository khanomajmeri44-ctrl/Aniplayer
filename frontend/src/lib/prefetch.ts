// 认证成功后并行加载片库和所选语言。其余常用路由
// 在浏览器空闲时预热。省流量模式或 2G 级网络跳过空闲预热，避免抢占带宽。
export interface ConnectionHint {
  saveData?: boolean;
  effectiveType?: string;
}

export function shouldPrefetchIdleRoutes(connection?: ConnectionHint): boolean {
  if (!connection) return true;
  if (connection.saveData) return false;
  return connection.effectiveType !== "slow-2g" && connection.effectiveType !== "2g" && connection.effectiveType !== "3g";
}

export function scheduleIdlePrefetch(load: () => void): () => void {
  if (typeof window.requestIdleCallback === "function") {
    const id = window.requestIdleCallback(() => load(), { timeout: 4000 });
    return () => window.cancelIdleCallback(id);
  }
  const timer = window.setTimeout(load, 1500);
  return () => window.clearTimeout(timer);
}
