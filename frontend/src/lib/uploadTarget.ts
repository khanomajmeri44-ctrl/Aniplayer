import type { EpisodeStatus } from "../types";

export type LocalUploadMode = "hash" | "source" | "episode";

export interface LocalUploadTarget {
  mode: LocalUploadMode;
  /** 兼容端点 (旧 UI/批量流仍用); 分片直传链只消费 preflight+intent。 */
  endpoint: "/api/upload" | "/api/upload-source" | "/api/upload-episode";
  preflight: Record<string, unknown>;
  query: URLSearchParams;
  intent: Record<string, unknown>;
}

function validQbHash(value: unknown): string {
  const normalized = typeof value === "string" ? value.trim().toLowerCase() : "";
  return /^[a-f0-9]{40}$/.test(normalized) ? normalized : "";
}

function hasUsableQbMetadata(episode: EpisodeStatus, hash: string): boolean {
  if (!hash) return false;
  if ((episode.upload_expected_size || 0) > 0 && episode.upload_target_hint) return true;
  const task = (episode.qb_tasks || []).find((candidate) => validQbHash(candidate.hash) === hash);
  return Boolean((task?.size || 0) > 0 && task?.content_path);
}

export function localUploadTarget(
  bangumiId: number,
  episode: EpisodeStatus,
  filename: string,
  contentLength: number,
): LocalUploadTarget {
  const qbHash = validQbHash(episode.primary_qb_hash)
    || (episode.qb_tasks || []).map((task) => validQbHash(task.hash)).find(Boolean)
    || "";
  const source = (episode.torrent_links || []).find((link) => {
    const linkHash = validQbHash(link.hash);
    return qbHash ? linkHash === qbHash : Boolean(link.url || link.torrent_id);
  }) || (episode.torrent_links || []).find((link) => Boolean(link.url || link.torrent_id));
  const common = {
    filename,
    content_length: contentLength,
    episode: episode.episode,
  };
  const query = new URLSearchParams({
    filename,
    overwrite: "1",
    conflict_policy: "replace",
  });

  if (hasUsableQbMetadata(episode, qbHash)) {
    query.set("hash", qbHash);
    return {
      mode: "hash",
      endpoint: "/api/upload",
      preflight: { ...common, mode: "hash", hash: qbHash },
      query,
      intent: { mode: "hash", hash: qbHash, overwrite: true, conflict_policy: "replace" },
    };
  }

  const sourceUrl = episode.retry_source_url || source?.url;
  if (sourceUrl) {
    query.set("bangumi_id", String(bangumiId));
    query.set("episode", String(episode.episode));
    const sourceHash = episode.retry_source_hash || source?.hash || qbHash;
    const torrentId = episode.retry_torrent_id || source?.torrent_id;
    if (sourceHash) query.set("source_hash", sourceHash);
    if (torrentId) query.set("torrent_id", String(torrentId));
    return {
      mode: "source",
      endpoint: "/api/upload-source",
      preflight: {
        ...common,
        mode: "source",
        bangumi_id: bangumiId,
        torrent_id: torrentId,
        source_url: sourceUrl,
        source_hash: sourceHash,
      },
      query,
      intent: {
        mode: "source",
        bangumi_id: bangumiId,
        episode: episode.episode,
        source_url: sourceUrl,
        source_hash: sourceHash,
        torrent_id: torrentId,
        overwrite: true,
        conflict_policy: "replace",
      },
    };
  }

  // 无 qB 任务且无种子来源 (常见于尚未放送/未收录的集): 直接落盘到该集,
  // 以用户上传为准 (2026-11-03), 媒体扫描按文件名归集。
  const episodeKind = episode.episode_kind === "sp" ? "sp" : "tv";
  query.set("bangumi_id", String(bangumiId));
  query.set("episode", String(episode.episode));
  query.set("episode_kind", episodeKind);
  return {
    mode: "episode",
    endpoint: "/api/upload-episode",
    preflight: { ...common, mode: "episode", bangumi_id: bangumiId, episode_kind: episodeKind },
    query,
    intent: {
      mode: "episode",
      bangumi_id: bangumiId,
      episode: episode.episode,
      episode_kind: episodeKind,
      conflict_policy: "replace",
    },
  };
}

/** 批量计划的目标选项 → 分片直传意图 (direct 是后端计划里的展示词, 语义=episode)。 */
export function bulkTargetIntent(
  bangumiId: number,
  target: { mode: "hash" | "source" | "direct"; hash?: string; source_url?: string; source_hash?: string; episode: number; episode_kind?: "tv" | "sp" },
  options: { conflictPolicy: "replace" | "keep_both"; overwrite: boolean; confirmSizeMismatch: boolean },
): Record<string, unknown> {
  const base = {
    conflict_policy: options.conflictPolicy,
    overwrite: options.overwrite,
    confirm_size_mismatch: options.confirmSizeMismatch,
  };
  if (target.mode === "hash") {
    return { ...base, mode: "hash", hash: target.hash || "" };
  }
  if (target.mode === "source") {
    return {
      ...base,
      mode: "source",
      bangumi_id: bangumiId,
      episode: target.episode,
      source_url: target.source_url || "",
      source_hash: target.source_hash || "",
    };
  }
  return {
    ...base,
    mode: "episode",
    bangumi_id: bangumiId,
    episode: target.episode,
    episode_kind: target.episode_kind === "sp" ? "sp" : "tv",
  };
}
