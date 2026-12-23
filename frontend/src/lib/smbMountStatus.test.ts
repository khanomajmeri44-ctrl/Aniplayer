import { describe, expect, it } from "vitest";
import { smbMountPresentation } from "./smbMountStatus";

describe("SMB mount presentation", () => {
  it("shows a mismatched or unresponsive share without offering remount", () => {
    expect(smbMountPresentation({ mounted: false, mount_state: "mismatch" })).toEqual({
      label: "SMB 挂载来源不符", canChangeMount: false,
    });
    expect(smbMountPresentation({ mounted: false, mount_state: "unknown" })).toEqual({
      label: "SMB 状态暂未确认", canChangeMount: false,
    });
  });

  it("shows confirmed states and reads older server responses", () => {
    expect(smbMountPresentation({ mounted: false, mount_state: "unmounted" })).toEqual({
      label: "SMB 未挂载", canChangeMount: true,
    });
    expect(smbMountPresentation({ mounted: true })).toEqual({
      label: "SMB 已挂载", canChangeMount: true,
    });
  });
});
