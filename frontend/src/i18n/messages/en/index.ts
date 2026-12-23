/** English catalog assembly: merge domain files, keys pinned to the source. */
import type { MessageBundle } from "../zh-Hans";
import { enCatalog } from "./catalog";
import { enCommon } from "./common";
import { enUi } from "./ui";
import { enAccount } from "./account";
import { enSettings } from "./settings";
import { enWatch } from "./watch";
import { enDetail } from "./detail";
import { enAgent } from "./agent";

export const en: MessageBundle = { ...enCommon, ...enCatalog, ...enUi, ...enAccount, ...enSettings, ...enWatch, ...enDetail, ...enAgent };
