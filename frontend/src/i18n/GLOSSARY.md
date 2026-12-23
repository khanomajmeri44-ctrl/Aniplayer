# AniPlayer 四语术语表（GLOSSARY）

> B1 全栈 i18n 的翻译基准。所有批次（前端目录 / 后端目录 / 邮件 / AI 提示词指令）的翻译必须遵循本表。新术语入表须同批更新本文件。
>
> 繁体遵循**台湾用语规范**：設定／伺服器／網路／影片／預設／軟體／帳號／儲存／佇列／執行緒／資料庫。日文采用自然なアプリ UI 日本語（アニメ用語はファン文化通用語）。英文 UI 简洁、句首大写仅限句首。

| 简体中文 (zh-Hans) | 繁體中文 (zh-Hant) | 日本語 (ja) | English (en) | 备注 |
|---|---|---|---|---|
| 追番 | 追番 | フォロー | Follow | 订阅追更一部番剧；动词「追番：{title}」任务名 |
| 番剧／动画 | 番劇／動畫 | アニメ／作品 | show / anime | 内容实体用 show，避免 series 与季混淆 |
| 片库 | 片庫 | ライブラリ | Library | 主页面 |
| 剧场版 | 劇場版 | 劇場版 | Movie | Bangumi 类型 |
| 弹幕 | 彈幕 | コメント / 弹幕 | danmaku | 播放器场景用「コメント」更自然；名词栏目可用弾幕 |
| 字幕组 | 字幕組 | 字幕グループ | subtitle group | |
| 刮削 | 刮削 | スクレイプ | scrape (metadata) | 元数据匹配 |
| 换源 | 換源 | ソース差し替え | replace source | |
| 缺集补全／补种 | 缺集補全／補種 | 欠落エピソード補完 | backfill missing episodes | |
| 网盘取回 | 網盤取回 | クラウドドライブから取得 | fetch from cloud drive | |
| 一起看 | 一起看 | 一緒に視聴 | Watch Together | 协同播放房间 |
| 后台任务 | 背景任務 | バックグラウンドタスク | background job | |
| 排队 | 排隊 | キュー / 待機中 | queued | |
| 队列 | 佇列 | キュー | queue | |
| 取消 | 取消 | キャンセル | cancel | |
| 已看完／完成 | 已看完／完成 | 視聴済み | watched | |
| 放送中／连载中 | 放送中／連載中 | 放送中 | airing | |
| 已完结 | 已完結 | 完結 | finished | |
| 季／季度 | 季／季度 | シーズン／クール | season | 「クール」仅限日文粉圈语境 |
| 转码 | 轉碼 | トランスコード | transcode | |
| 硬件解码 | 硬體解碼 | ハードウェアデコード | hardware decoding | |
| 做种／分享率 | 做種／分享率 | シード／シード比率 | seeding / share ratio | |
| 磁力链接 | 磁力連結 | マグネットリンク | magnet link | |
| 种子 | 種子 | トレント | torrent | |
| 邀请码 | 邀請碼 | 招待コード | invite code | |
| 验证码 | 驗證碼 | 認証コード | verification code | 邮件 6 位码 |
| 权限 | 權限 | 権限 | permission | |
| 流量限额 | 流量限額 | トラフィック上限 | traffic quota | |
| 主题 | 主題 | テーマ | theme | |
| 字号 | 字號 | 文字サイズ | font size | |
| 界面语言 | 介面語言 | 表示言語 | Language | B1 切换入口 |
| 声优／声优关系图 | 聲優／聲優關係圖 | 声優／声優関係図 | voice actor / Voice Actor Constellation | 页面名英文用 Constellation 避免 graph 歧义 |
| 共演／共同出演 | 共演／共同出演 | 共演 | co-star / shared roles | 关系图连线语义 |
| 主役 | 主役 | 主役 | lead role | Bangumi「主角」relation 的展示词 |

### 全量覆盖批新增（2026-12-16，B3–B7 各域回填）

| 简体中文 (zh-Hans) | 繁體中文 (zh-Hant) | 日本語 (ja) | English (en) | 备注 |
|---|---|---|---|---|
| 码率 | 位元率 | ビットレート | bitrate | 各域已统一按此选词 |
| 清晰度／画质 | 畫質 | 画質 | quality | 「解析度/解像度」仅指 resolution 数值语境 |
| 原画 | 原畫 | オリジナル画質 | original | 质量档位最高档 |
| 分片 | 分段 | セグメント | segment | HLS 语境 |
| 房主 | 房主 | ホスト | host | 一起看房间 |
| 救种 | 救種 | 自動救済 | auto-rescue | PikPak 云端兜底产品术语 |
| 羁押任务 | 羈押任務 | 保留タスク | held task | 救种流程中的暂存任务 |
| 智能追番 | 智慧追番 | スマートフォロー | Smart Follow | 功能名 |
| 画面文字翻译 | 畫面文字翻譯 | 画面文字翻訳 | On-screen Text Translation | hardsub OCR 域 |
| 换绑 | 換綁 | 再紐付け | rebind | 邮箱/账号绑定变更 |
| 追加源 | 追加來源 | ソース追加 | append source | 换源衍生：追加不删旧任务 |
| 待归季 | 待歸季 | 範囲外 | Unsorted | 集号范围页签 |
| 附加资源 | 附加資源 | 追加リソース | Extras | 声音特典 Audio extras／菜單 Menus（DVD メニュー）／其他特典 Other extras |
| 插话 | 插話 | 差し込み | interjection | 小寻会话定向指令 |
| 记忆 | 記憶 | メモリー | agent memory | 小寻跨会话记忆 |
| 额度 | 額度 | 上限 | quota | LLM/工具额度 |
| 礼让暂停 | 禮讓暫停 | 譲って一時停止 | yielded & paused | 硬件解码让位状态 |
| 内建代理核心 | 內建代理核心 | 内蔵プロキシコア | built-in proxy core | mihomo 内置功能名 |
| 机场 | 機場 | プロバイダー | provider | 代理订阅提供商 |
| 声学识别 | 聲學識別 | 音響認識 | acoustic recognition | OP/ED/剧中曲识别 |
| 插入曲／剧中曲 | 插入曲／劇中曲 | 挿入歌／劇中曲 | insert song | 时间线标记 |
| 二维码 | QR 碼 | QR コード | QR code | 四语规范写法 |

**不翻译（品牌/专有名词）**：AniPlayer、小寻、qBittorrent/qB、Mikan、Bangumi、bgm.tv、TMDB、OpenSubtitles、PikPak、夸克网盘（Quark；ja/en 用 Quark）、OpenList、弹弹play（dandanplay）、mihomo、SMB、RSS、APK、AI、ASR、网易云音乐（ja/en 用 NetEase Cloud Music）、CSS font-family 串中的字体名（微软雅黑/等线等是数据不是文案）。

**占位符约定**：`{title}` `{count}` `{max}` `{summary}` `{status}` `{field}` 等花括号参数在四语中保持同名原样，不做词形变化。

**日期/时长**：走 `i18n/date.ts`（Intl 按 locale）；日文用 `ja-JP`，繁体 `zh-TW`，英文 `en-US`。数字+单位短格式（「3 分」/「3分」/"3 min"）在各域文案批次内统一。
