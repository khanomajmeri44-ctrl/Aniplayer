// @vitest-environment happy-dom
import { act, type ComponentProps } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { SubtitleMenu } from './SubtitleMenu';

let root: Root, host: HTMLDivElement;
const refresh = vi.fn(async () => { await Promise.resolve();});
class Upload {
  static last: Upload;
  status = 200; responseText = ''; onload: (() => void) | null = null; onerror: (() => void) | null = null;
  abort = vi.fn(); open = vi.fn(); send = vi.fn();
  constructor() { Upload.last = this; }
}
const props: ComponentProps<typeof SubtitleMenu> = { bangumiId: 1, episode: 1, file: 0, selected: null, items: [], loading: false, catalogError: '',
  canUpload: true, canSearch: true, canAi: false, onAiGenerate() {}, canHardsub: false, onHardsubTranslate() {}, onSelect() {}, onRefresh: refresh };
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); vi.stubGlobal('XMLHttpRequest', Upload);
  refresh.mockClear(); host = document.createElement('div'); root = createRoot(host);
});
afterEach(async () => { await act(async () => { await Promise.resolve(); root.unmount(); }); vi.unstubAllGlobals(); });
async function render(next = props) { await act(async () => { await Promise.resolve(); root.render(<SubtitleMenu {...next} />); }); }
async function upload() {
  const input = host.querySelector<HTMLInputElement>('input[type=file]')!;
  Object.defineProperty(input, 'files', { configurable: true, value: [new File(['subtitle'], 'test.srt')] });
  await act(async () => { await Promise.resolve(); input.dispatchEvent(new Event('change', { bubbles: true })); });
}
it('aborts an upload and ignores its late callback after changing episode', async () => {
  await render(); await upload();
  const xhr = Upload.last, late = xhr.onload!;
  await render({ ...props, episode: 2 });
  expect(xhr.abort).toHaveBeenCalledOnce();
  await act(async () => { await Promise.resolve(); late(); });
  expect(refresh).not.toHaveBeenCalled();
});
it('aborts a search and ignores an ignored-abort transport after leaving', async () => {
  let resolve!: (value: Response) => void, signal: AbortSignal | undefined;
  vi.stubGlobal('fetch', (_url: string, init: RequestInit) => {
    signal = init.signal ?? undefined;
    return new Promise<Response>(done => { resolve = done; });
  });
  await render();
  await act(async () => { await Promise.resolve(); host.querySelector<HTMLButtonElement>('.subtitle-manage-link[type=button]')!.click(); });
  await act(async () => { await Promise.resolve(); root.unmount(); });
  expect(signal?.aborted).toBe(true);
  await act(async () => { await Promise.resolve(); resolve(new Response('{}', { headers: { 'Content-Type': 'application/json' } })); });
  expect(refresh).not.toHaveBeenCalled();
});
it('refreshes once after a successful upload and presents its failure without refreshing', async () => {
  await render(); await upload();
  await act(async () => { await Promise.resolve(); Upload.last.onload!(); });
  expect(refresh).toHaveBeenCalledOnce();
  await upload(); Upload.last.status = 403; Upload.last.responseText = 'fixture denied';
  await act(async () => { await Promise.resolve(); Upload.last.onload!(); });
  expect(host.textContent).toContain('fixture denied'); expect(refresh).toHaveBeenCalledOnce();
});
it('does not expose actions without the corresponding permissions', async () => {
  await render({ ...props, canUpload: false, canSearch: false });
  expect(host.querySelector('.subtitle-manage-link')).toBeNull();
});

it('explains an honestly empty catalog and points at the recovery actions', async () => {
  await render();
  expect(host.textContent).toContain('未在视频内嵌轨道与媒体目录中找到可用字幕');
});
it('keeps the loading note and hides the empty explanation while the catalog loads', async () => {
  await render({ ...props, loading: true });
  expect(host.textContent).toContain('正在读取字幕...');
  expect(host.textContent).not.toContain('未在视频内嵌轨道与媒体目录中找到可用字幕');
});

it('does not render subtitle style editor in player bottom menu and distinguishes AI vs fansub tracks', async () => {
  await render({
    ...props,
    selected: 'ai-1',
    items: [
      { id: 'ai-1', name: '[aniplayer生成]EP01.chs&jpn.ass', language: '简日双语', render_mode: 'track', ai_generated: true },
      { id: 'fan-1', name: 'EP01.chs.ass', language: '简体中文', render_mode: 'burn', high_fidelity: true, ai_generated: false },
    ],
  });
  expect(host.querySelector('.sub-style-editor')).toBeNull();
  expect(host.textContent).toContain('AI 字幕个性化样式');
  await render({
    ...props,
    selected: 'fan-1',
    items: [
      { id: 'ai-1', name: '[aniplayer生成]EP01.chs&jpn.ass', language: '简日双语', render_mode: 'track', ai_generated: true },
      { id: 'fan-1', name: 'EP01.chs.ass', language: '简体中文', render_mode: 'burn', high_fidelity: true, ai_generated: false },
    ],
  });
  expect(host.querySelector('.sub-style-editor')).toBeNull();
  expect(host.textContent).toContain('保留字幕原始设计');
});
