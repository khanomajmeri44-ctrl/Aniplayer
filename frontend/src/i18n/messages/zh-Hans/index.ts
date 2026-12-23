/** 简体中文目录装配（源语言）：后续批次按域拆文件后在此合并，
 * MessageKey 联合类型由本对象推导，其他语言目录缺键在 tsc 编译期报错。 */
import { zhHansCatalog } from "./catalog";
import { zhHansCommon } from "./common";
import { zhHansUi } from "./ui";
import { zhHansAccount } from "./account";
import { zhHansSettings } from "./settings";
import { zhHansWatch } from "./watch";
import { zhHansDetail } from "./detail";
import { zhHansAgent } from "./agent";

export const zhHans = { ...zhHansCommon, ...zhHansCatalog, ...zhHansUi, ...zhHansAccount, ...zhHansSettings, ...zhHansWatch, ...zhHansDetail, ...zhHansAgent };
export type MessageKey = keyof typeof zhHans;
/** 键位钉死到源目录、值放宽为 string：其他语言目录缺键在编译期报错。 */
export type MessageBundle = { [K in MessageKey]: string };
