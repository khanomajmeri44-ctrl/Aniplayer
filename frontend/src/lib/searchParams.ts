// 搜索框 URL 参数（?q=）的读写约定。输入框本体由页面本地 state 控制（见
// LibraryPage），这里只负责把本地值单向同步到地址栏。
export function applySearchParam(params: URLSearchParams, value: string): URLSearchParams {
  if (value) params.set("q", value);
  else params.delete("q");
  return params;
}
