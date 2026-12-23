import { describe, expect, it } from "vitest";
import {
  addManualShare,
  mergeShareOptions,
  smbMakePrimary,
  smbRootName,
  shareCreationQueue,
  toggleShare,
} from "./smbSharePicker";

describe("SMB 共享名多选", () => {
  it("点选切换: 追加未选, 移除已选, 忽略空白", () => {
    let selected: string[] = [];
    selected = toggleShare(selected, "Bangumi");
    selected = toggleShare(selected, "Home");
    expect(selected).toEqual(["Bangumi", "Home"]);
    selected = toggleShare(selected, "Bangumi");
    expect(selected).toEqual(["Home"]);
    expect(toggleShare(selected, "  ")).toEqual(["Home"]);
    expect(toggleShare(selected, "")).toEqual(["Home"]);
  });

  it("手动添加: 去空白, 拒绝空与重复, 接受新共享", () => {
    let selected: string[] = ["Bangumi"];
    const result = addManualShare(selected, "  DramaCD  ");
    expect(result).toEqual({ selected: ["Bangumi", "DramaCD"], accepted: true });
    selected = result.selected;
    expect(addManualShare(selected, "DramaCD").accepted).toBe(false);
    expect(addManualShare(selected, "   ").accepted).toBe(false);
    expect(selected).toEqual(["Bangumi", "DramaCD"]);
  });

  it("候选合并: 服务器列表在前, 手动输入的额外共享标注在后", () => {
    const shares = [{ name: "Bangumi", comment: "媒体" }, { name: "Home" }];
    const options = mergeShareOptions(shares, ["Bangumi", "MyShare"]);
    expect(options).toEqual([
      { name: "Bangumi", comment: "媒体" },
      { name: "Home" },
      { name: "MyShare", comment: "手动输入" },
    ]);
  });

  it("批量命名: 多选加共享名后缀, 单选保持原名", () => {
    expect(smbRootName("SMB 媒体目录", "Bangumi", true)).toBe("SMB 媒体目录 · Bangumi");
    expect(smbRootName("SMB 媒体目录", "Bangumi", false)).toBe("SMB 媒体目录");
    expect(smbRootName("  自定义名  ", "Home", false)).toBe("自定义名");
  });

  it("重试队列: 只保留未成功的共享", () => {
    expect(shareCreationQueue(["A", "B", "C"], ["B"])).toEqual(["A", "C"]);
    expect(shareCreationQueue(["A", "B"], [])).toEqual(["A", "B"]);
    expect(shareCreationQueue(["A"], ["A"])).toEqual([]);
  });

  it("主目录意图: 仅单选共享时生效, 批量创建不设主目录", () => {
    expect(smbMakePrimary(["Bangumi"], true)).toBe(true);
    expect(smbMakePrimary(["Bangumi"], false)).toBe(false);
    expect(smbMakePrimary(["Bangumi", "Home"], true)).toBe(false);
    expect(smbMakePrimary([], true)).toBe(false);
  });
});
