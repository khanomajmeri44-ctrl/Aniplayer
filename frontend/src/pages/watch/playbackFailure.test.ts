import { describe, expect, it } from "vitest";
import { ApiError } from "../../lib/api";
import { formatPlaybackErrorMessage, playbackFailureActions } from "./playbackFailure";

describe("playback recovery actions", () => {
  it("offers sign-in for either HTTP or HLS authentication failure", () => {
    expect(playbackFailureActions(new ApiError("Unauthorized", 401), true, true)).toEqual(["sign-in"]);
    expect(playbackFailureActions("登录状态已过期，请重新登录后继续播放", true, true)).toEqual(["sign-in"]);
  });
  it("does not offer media changes while offline or on permission failures", () => {
    expect(playbackFailureActions("视频流暂时中断", false, true)).toEqual(["wait-network"]);
    expect(playbackFailureActions(new ApiError("Forbidden", 403), true, true)).toEqual([]);
  });
  it("offers a different source when media cannot be read", () => {
    expect(playbackFailureActions(new ApiError("Missing", 404), true, true)).toEqual(["source", "retry"]);
  });
  it("offers a compatibility path for a decoder failure", () => {
    expect(playbackFailureActions("视频解码出现异常", true, false)).toEqual(["compatibility", "retry"]);
  });
  it("strips technical Python exception prefixes and avoids futile retry on truncated source files", () => {
    expect(formatPlaybackErrorMessage("ValueError: 源文件不完整，请重新取回完整的媒体文件")).toBe(
      "源文件不完整，请重新取回完整的媒体文件",
    );
    expect(formatPlaybackErrorMessage("普通错误提示")).toBe("普通错误提示");
    expect(playbackFailureActions("ValueError: 源文件不完整，请重新取回完整的媒体文件", true, true)).toEqual(["source"]);
    expect(playbackFailureActions("ValueError: 源文件不完整，请重新取回完整的媒体文件", true, false)).toEqual([]);
  });
});
