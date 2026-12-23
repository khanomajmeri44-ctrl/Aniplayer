/**
 * 登录会话代次（B1 全栈 i18n 偏好防线）。
 *
 * 单调计数：注销开始、401 触发的登出、登录成功（含换号与同账号重登）时 +1。
 * 排队中的偏好 PATCH 在「发送前」与「处理响应前」比对代次——A 注销后重新
 * 登录 A（账号 ID 相同）也必须拦下旧会话请求；当前安装版 MutationCache 无
 * cancel()，代次是权威防线。
 *
 * 迟到 401 隔离：请求携带发送时的代次，api 封装发现 401 响应的请求代次 ≠
 * 当前代次时抑制 UNAUTHORIZED_EVENT 广播（仅向调用方上抛），旧会话的迟到
 * 401 不得把新会话登出。
 */
let epoch = 0;

export function currentSessionEpoch(): number {
  return epoch;
}

export function bumpSessionEpoch(): void {
  epoch += 1;
}
