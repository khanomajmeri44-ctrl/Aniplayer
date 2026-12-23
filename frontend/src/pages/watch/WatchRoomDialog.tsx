import { useMemo, useState } from "react";
import { ArrowLeft, Film, Search, Users } from "lucide-react";
import { useT } from "../../i18n";
import { endpoints } from "../../lib/api";
import { useCatalogQuery } from "../../lib/catalogQuery";
import { coverOf } from "../../lib/coverImage";
import { episodeDisplayLabel, episodeDisplayNumber } from "../../lib/episodeNumber";
import type { BangumiItem, EpisodeMedia, WatchRoom } from "../../types";
import { GlassButton, Modal } from "../../components/Ui";
import "./WatchRoomDialog.css";

type Props = {
  accountId: string;
  bangumiId: number;
  episode: number;
  currentEpisode?: EpisodeMedia;
  roomId: string;
  roomInfo: WatchRoom | null;
  roomMembers: number;
  roomRole: "host" | "guest" | null;
  roomName: string;
  roomBusy: boolean;
  roomError: string;
  onRoomNameChange: (value: string) => void;
  onCreateRoom: () => void;
  onLeaveRoom: () => void;
  onSwitchAnime: (target: { bangumiId: number; episode: number; file: number; kind: "tv" | "sp"; title: string }) => Promise<void>;
  onBrowseLibrary: () => void;
  onClose: () => void;
};

function isPlayableBangumi(item: BangumiItem): boolean {
  if ((item.local?.video_count || 0) > 0) return true;
  return (item.episode_statuses || []).some((row) => row.status === "complete");
}

function matchesAnimeQuery(item: BangumiItem, query: string): boolean {
  if (!query) return true;
  const hay = `${item.title || ""} ${item.raw_title || ""} ${item.bangumi_tv?.subject?.name_cn || ""} ${item.bangumi_tv?.subject?.name || ""}`.toLowerCase();
  return hay.includes(query);
}

export function WatchRoomDialog({
  accountId, bangumiId, episode, currentEpisode, roomId, roomInfo, roomMembers, roomRole,
  roomName, roomBusy, roomError, onRoomNameChange, onCreateRoom, onLeaveRoom,
  onSwitchAnime, onBrowseLibrary, onClose,
}: Props) {
  const t = useT();
  const [pickerOpen, setPickerOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [selectedAnime, setSelectedAnime] = useState<BangumiItem | null>(null);
  const [episodes, setEpisodes] = useState<EpisodeMedia[]>([]);
  const [loadingEpisodes, setLoadingEpisodes] = useState(false);
  const [switching, setSwitching] = useState(false);
  const [switchError, setSwitchError] = useState("");

  const catalog = useCatalogQuery(accountId, { enabled: pickerOpen && roomRole === "host" });
  const playableAnimes = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (catalog.data?.items || [])
      .filter((item) => isPlayableBangumi(item) && matchesAnimeQuery(item, q))
      .slice(0, 40);
  }, [catalog.data?.items, query]);

  const openAnime = async (item: BangumiItem) => {
    setSelectedAnime(item);
    setEpisodes([]);
    setSwitchError("");
    setLoadingEpisodes(true);
    try {
      const payload = await endpoints.episodeMedia(item.id);
      const playable = (payload.items || []).filter((entry) => entry.playable);
      setEpisodes(playable);
      if (!playable.length) setSwitchError(t("watch.room.noPlayableEpisodes"));
    } catch (error) {
      setSwitchError(error instanceof Error ? error.message : t("watch.room.loadEpisodesFailed"));
    } finally {
      setLoadingEpisodes(false);
    }
  };

  const pickEpisode = async (item: BangumiItem, target: EpisodeMedia) => {
    setSwitching(true);
    setSwitchError("");
    const kind = target.kind === "sp" ? "sp" : "tv";
    const epLabel = kind === "sp"
      ? t("watch.common.spLabel", { ep: episodeDisplayNumber(target) })
      : t("watch.common.epLabel", { ep: episodeDisplayNumber(target) });
    const roomTitle = `${item.title || item.raw_title || t("watch.common.watchTogether")} · ${epLabel}`;
    try {
      await onSwitchAnime({
        bangumiId: item.id,
        episode: target.episode,
        file: target.file || 0,
        kind,
        title: roomTitle,
      });
      onClose();
    } catch (error) {
      setSwitchError(error instanceof Error ? error.message : t("watch.room.switchFailed"));
    } finally {
      setSwitching(false);
    }
  };

  return (
    <Modal title={roomId ? t("watch.room.title") : t("watch.room.createTitle")} onClose={onClose}>
      {roomId ? (
        <div className="watch-room-dialog">
          <div className="watch-room-identity">
            <i><Users /></i>
            <span>
              <b>{roomInfo?.name || t("watch.room.connecting")}</b>
              <small>{roomInfo?.title || episodeDisplayLabel(currentEpisode?.kind ?? roomInfo?.episode_kind, currentEpisode, episode)}</small>
            </span>
          </div>
          <dl>
            <dt>{t("watch.room.host")}</dt><dd>{roomInfo?.host_username || "-"}</dd>
            <dt>{t("watch.room.members")}</dt><dd>{t("watch.room.memberCount", { count: roomMembers || 1 })}</dd>
            <dt>{t("watch.room.myRole")}</dt><dd>{roomRole === "host" ? t("watch.room.host") : roomRole === "guest" ? t("watch.room.roleGuest") : t("watch.room.roleConnecting")}</dd>
          </dl>
          <p>{roomRole === "guest"
            ? t("watch.room.guestNote")
            : t("watch.room.hostNote")}</p>

          {roomRole === "host" && pickerOpen && (
            <div className="watch-room-switcher" aria-label={t("watch.room.switchAria")}>
              <div className="watch-room-switcher-head">
                {selectedAnime ? (
                  <GlassButton onClick={() => { setSelectedAnime(null); setSwitchError(""); }}>
                    <ArrowLeft size={14} />{t("watch.room.backToList")}
                  </GlassButton>
                ) : (
                  <strong>{t("watch.room.pickTitle")}</strong>
                )}
                <GlassButton onClick={() => { setPickerOpen(false); setSelectedAnime(null); setSwitchError(""); }}>{t("watch.room.collapse")}</GlassButton>
              </div>
              {!selectedAnime ? (
                <>
                  <input
                    className="watch-room-switcher-search"
                    type="search"
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                    placeholder={t("watch.room.searchPlaceholder")}
                    aria-label={t("watch.room.searchAria")}
                  />
                  {catalog.isPending ? (
                    <small>{t("watch.room.loadingCatalog")}</small>
                  ) : playableAnimes.length === 0 ? (
                    <small>{t("watch.room.noPlayableAnime")}</small>
                  ) : (
                    <div className="watch-room-switcher-list">
                      {playableAnimes.map((item) => (
                        <button
                          key={item.id}
                          type="button"
                          className={`watch-room-switcher-item ${item.id === bangumiId ? "active" : ""}`}
                          onClick={() => void openAnime(item)}
                        >
                          <img src={coverOf(item)} alt="" loading="lazy" />
                          <span className="watch-room-switcher-meta">
                            <b>{item.title || item.raw_title}</b>
                            <small>{item.id === bangumiId ? t("watch.room.watchingNow") : ""}{t("watch.room.storedCount", { count: item.local?.video_count || (item.episode_statuses || []).filter((r) => r.status === "complete").length })}</small>
                          </span>
                        </button>
                      ))}
                    </div>
                  )}
                </>
              ) : (
                <>
                  <strong>{selectedAnime.title || selectedAnime.raw_title}</strong>
                  {loadingEpisodes ? (
                    <small>{t("watch.room.loadingEpisodes")}</small>
                  ) : (
                    <div className="watch-room-switcher-episodes">
                      {episodes.map((ep) => (
                        <button
                          key={`${ep.kind || "tv"}:${ep.episode}:${ep.file}`}
                          type="button"
                          className="watch-room-switcher-ep"
                          disabled={switching}
                          onClick={() => void pickEpisode(selectedAnime, ep)}
                        >
                          {ep.kind === "sp" ? t("watch.common.spLabel", { ep: episodeDisplayNumber(ep) }) : t("watch.common.epLabel", { ep: episodeDisplayNumber(ep) })}
                        </button>
                      ))}
                    </div>
                  )}
                </>
              )}
              {switchError && <div className="form-error">{switchError}</div>}
            </div>
          )}

          {roomError && <div className="form-error">{roomError}</div>}
          <div className="watch-room-actions">
            {roomRole === "host" && !pickerOpen && (
              <>
                <GlassButton className="primary" disabled={roomBusy} onClick={() => setPickerOpen(true)}>
                  <Film size={15} />{t("watch.room.switchOther")}
                </GlassButton>
                <GlassButton disabled={roomBusy} onClick={onBrowseLibrary}>
                  <Search size={15} />{t("watch.room.goLibrary")}
                </GlassButton>
              </>
            )}
            <GlassButton className="danger" disabled={roomBusy || switching} onClick={onLeaveRoom}>
              {roomBusy ? t("watch.room.busy") : roomRole === "host" ? t("watch.room.endRoom") : t("watch.room.leaveRoom")}
            </GlassButton>
          </div>
        </div>
      ) : (
        <div className="watch-room-dialog">
          <label className="field-block">
            <span>{t("watch.room.nameLabel")}</span>
            <input
              autoFocus
              maxLength={40}
              value={roomName}
              onChange={(event) => onRoomNameChange(event.target.value)}
              onKeyDown={(event) => { if (event.key === "Enter") onCreateRoom(); }}
              placeholder={t("watch.room.namePlaceholder")}
            />
          </label>
          <p>{t("watch.room.createHint")}</p>
          {roomError && <div className="form-error">{roomError}</div>}
          <GlassButton className="primary" disabled={roomBusy || !roomName.trim()} onClick={onCreateRoom}>
            {roomBusy ? t("watch.room.creating") : t("watch.room.createButton")}
          </GlassButton>
        </div>
      )}
    </Modal>
  );
}
