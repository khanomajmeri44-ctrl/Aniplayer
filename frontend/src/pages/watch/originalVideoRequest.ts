/** Keep the selected file version across all playback transports. */
export function originalVideoRequest(
  bangumiId: number, episode: number, file: number, kind: "tv" | "sp", requestedVersion?: string,
) {
  const base = `/api/video?bangumi_id=${bangumiId}&episode=${episode}&file=${file}${kind === "sp" ? "&kind=sp" : ""}`;
  let sourceVersion: string | undefined;
  return {
    bind(version?: string) {
      sourceVersion = version;
    },
    version() {
      return sourceVersion;
    },
    url() {
      const version = sourceVersion ?? requestedVersion;
      return version === undefined ? base : `${base}&source_version=${encodeURIComponent(version)}`;
    },
  };
}
