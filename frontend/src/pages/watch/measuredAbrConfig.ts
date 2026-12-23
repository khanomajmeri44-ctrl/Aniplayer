/** Phase A observation limits only. Playback policy must not read these. */
export const ABR_TRACE_EVENT_LIMIT = 1024;
export const ABR_REQUEST_LIMIT = 8;
/** Internal completion index; larger than the exported request window so a
 * presentation can still find an early fragment after deep prefetching. */
export const ABR_REQUEST_HISTORY_LIMIT = 64;
