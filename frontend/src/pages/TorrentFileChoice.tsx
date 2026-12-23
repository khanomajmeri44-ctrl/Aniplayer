import { useT } from "../i18n";

export type TorrentFile = { path: string; size: number };
export type TorrentManifest = { episode: number; token: string; unavailable: boolean; files: TorrentFile[] };
export type TorrentChoice = { episode: number; token: string; path?: string };

function variantName(path: string, episode: number): string {
  return path.normalize("NFKC").toLowerCase().replace(/\d+(?:\.\d{1,2}(?!\d))?/g, (value) =>
    Number(value) === episode ? "{episode}" : value);
}

function edition(path: string): string | undefined {
  const segments = path.normalize("NFKC").toLowerCase().split("/");
  const filename = segments.pop();
  if (filename) segments.push(filename.replace(/\.[^.]+$/, ""));
  for (const segment of segments.reverse()) {
    const uncut = /无修|無修|无删减|無刪減|\buncut\b|\buncensored\b/.test(segment);
    const broadcast = /tv\s*(?:版|[. _-]*ver\b)|\bbroadcast\b|放送版|[[(【]\s*tv\s*[\])】]|\btv[\s_.\])】）-]*$/.test(segment);
    if (uncut && broadcast) return undefined;
    if (uncut || broadcast) return uncut ? "uncut" : "broadcast";
  }
  return undefined;
}

export function preferenceChoices(manifests: TorrentManifest[], chosen: Record<number, string>): TorrentChoice[] {
  const first = manifests.find((manifest) => manifest.files.length > 1);
  const preferred = first && chosen[first.episode];
  return manifests.map((manifest) => {
    const manual = chosen[manifest.episode];
    let path = manifest.files.length > 1 && manual ? manual : undefined;
    if (!path && first && preferred && manifest.files.length > 1) {
      const signature = variantName(preferred, first.episode);
      const matches = manifest.files.filter((file) => variantName(file.path, manifest.episode) === signature);
      const preferredEdition = edition(preferred);
      const editionMatches = preferredEdition && !matches.length
        ? manifest.files.filter((file) => edition(file.path) === preferredEdition) : [];
      if (matches.length === 1) path = matches[0].path;
      else if (editionMatches.length === 1) path = editionMatches[0].path;
    }
    return { episode: manifest.episode, token: manifest.token, ...(path ? { path } : {}) };
  });
}

export function TorrentFileChoice({ manifests, selected, showEpisode, choose }: {
  manifests: TorrentManifest[];
  selected: TorrentChoice[];
  showEpisode: (episode: number) => string;
  choose: (episode: number, path: string) => void;
}) {
  const t = useT();
  const groups = manifests.filter((manifest) => manifest.files.length > 1);
  const unknown = manifests.filter((manifest) => manifest.unavailable);
  return <div className="replacement-modern">
    {groups.length > 1 && <p>{t("detail.torrent.multiGroup", { episode: showEpisode(groups[0].episode) })}</p>}
    {groups.map((group) => <fieldset key={group.episode}>
      <legend>{t("detail.torrent.pickFile", { episode: showEpisode(group.episode) })}</legend>
      <div className="replacement-preview-modern">
        {group.files.map((file) => <label key={file.path} style={{ display: "block", overflowWrap: "anywhere" }}>
          <input type="radio" name={`torrent-file-${group.episode}`} value={file.path}
            checked={selected.find((entry) => entry.episode === group.episode)?.path === file.path}
            onChange={() => choose(group.episode, file.path)} /> {file.path}
          {" · "}{(file.size / 1024 ** 2).toFixed(1)} MB
        </label>)}
      </div>
    </fieldset>)}
    {unknown.length > 0 && <p className="form-note">{t("detail.torrent.unavailable", { episodes: unknown.map((manifest) => showEpisode(manifest.episode)).join("、") })}</p>}
  </div>;
}
