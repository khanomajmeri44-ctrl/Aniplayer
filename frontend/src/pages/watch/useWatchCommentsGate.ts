import { useEffect, useRef, useState } from "react";
import { PlaybackDataGate } from "../../lib/playbackDataGate";

/** Only the excluded comments section waits for media or explicit interest. */
export function useWatchCommentsGate(identity: string) {
  const [readyIdentity, setReadyIdentity] = useState<string | null>(null);
  const dataGateRef = useRef<PlaybackDataGate | null>(null);
  useEffect(() => {
    const gate = new PlaybackDataGate(() => setReadyIdentity(identity));
    dataGateRef.current = gate;
    const revealComments = () => {
      if (window.scrollY <= 0) return;
      const section = document.querySelector(".watch-comments");
      if (section && section.getBoundingClientRect().top < window.innerHeight) gate.demand();
    };
    window.addEventListener("scroll", revealComments, { passive: true });
    return () => {
      gate.cancel();
      window.removeEventListener("scroll", revealComments);
      if (dataGateRef.current === gate) dataGateRef.current = null;
    };
  }, [identity]);
  return { commentsReady: readyIdentity === identity, dataGateRef };
}
