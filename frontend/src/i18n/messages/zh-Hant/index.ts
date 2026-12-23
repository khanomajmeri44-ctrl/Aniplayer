/** 繁體中文目录装配：合并各域文件并约束键位与源目录一致。 */
import type { MessageBundle } from "../zh-Hans";
import { zhHantCatalog } from "./catalog";
import { zhHantCommon } from "./common";
import { zhHantUi } from "./ui";
import { zhHantAccount } from "./account";
import { zhHantSettings } from "./settings";
import { zhHantWatch } from "./watch";
import { zhHantDetail } from "./detail";
import { zhHantAgent } from "./agent";

export const zhHant: MessageBundle = { ...zhHantCommon, ...zhHantCatalog, ...zhHantUi, ...zhHantAccount, ...zhHantSettings, ...zhHantWatch, ...zhHantDetail, ...zhHantAgent };
