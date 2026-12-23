/** 日本語目录装配：合并各域文件并约束键位与源目录一致。 */
import type { MessageBundle } from "../zh-Hans";
import { jaCatalog } from "./catalog";
import { jaCommon } from "./common";
import { jaUi } from "./ui";
import { jaAccount } from "./account";
import { jaSettings } from "./settings";
import { jaWatch } from "./watch";
import { jaDetail } from "./detail";
import { jaAgent } from "./agent";

export const ja: MessageBundle = { ...jaCommon, ...jaCatalog, ...jaUi, ...jaAccount, ...jaSettings, ...jaWatch, ...jaDetail, ...jaAgent };
