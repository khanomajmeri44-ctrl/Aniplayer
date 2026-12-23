import { createContext, useContext, type ReactNode } from "react";
import { Activity, Bell, Bot, Captions, Cloud, Download, FolderOpen, Languages, MessageSquareText, Palette, SearchCheck, Server, ShieldCheck, Type, Users, Zap, type LucideIcon } from "lucide-react";
import { useT, type MessageKey } from "../i18n";
import { SETTINGS_TAB_LABELS, type SettingsTabKey } from "../lib/settingsSearch";

const TAB_ICONS: Record<SettingsTabKey, LucideIcon> = {
  profile: ShieldCheck, personal: Palette, media: FolderOpen, metadata: SearchCheck,
  ai: Bot, subtitles: Captions, danmaku: MessageSquareText, services: Server,
  push: Bell, diagnostics: Activity, users: Users,
};
interface TabGroup { title: MessageKey; tabs: SettingsTabKey[] }
export function settingsGroups(manageSettings: boolean, manageUsers: boolean): TabGroup[] {
  const groups: TabGroup[] = [
    { title: "account.group.personal", tabs: ["profile", "personal"] },
  ];
  if (manageSettings) {
    groups.push(
      { title: "set.nav.library", tabs: ["media", "metadata", "ai"] },
      { title: "set.nav.playback", tabs: ["subtitles", "danmaku"] },
    );
  }
  const admin: SettingsTabKey[] = [];
  if (manageSettings) admin.push("services", "push", "diagnostics");
  if (manageUsers) admin.push("users");
  if (admin.length) groups.push({ title: "account.group.admin", tabs: admin });
  return groups;
}

type Navigate = (tab: SettingsTabKey, anchor?: string) => void;
export function SettingsSidebar({ groups, tab, dirty, navigate }: {
  groups: TabGroup[]; tab: SettingsTabKey; dirty: boolean; navigate: Navigate;
}) {
  const t = useT();
  return <nav className="settings-tabs" aria-label={t("account.tabsAria")}>
    {groups.map(group => <div className="settings-tab-group" key={group.title}>
      <span className="settings-tab-group-label">{t(group.title)}</span>
      {group.tabs.map(key => {
        const Icon = TAB_ICONS[key];
        return <button type="button" key={key} className={tab === key ? "active" : ""}
          aria-current={tab === key ? "page" : undefined} onClick={() => navigate(key)}>
          <Icon size={18} aria-hidden="true" /><span>{t(SETTINGS_TAB_LABELS[key])}</span>
          {dirty && tab === key && <i className="dirty-dot" />}
        </button>;
      })}
    </div>)}
  </nav>;
}

const SHORTCUTS: Array<[SettingsTabKey, string, MessageKey, LucideIcon]> = [
  ["personal", "personal-theme", "account.theme.title", Palette],
  ["personal", "personal-language", "settings.language.title", Languages],
  ["personal", "personal-font-size", "account.fontSize.title", Type],
  ["personal", "personal-subtitle-style", "set.nav.style", Captions],
  ["media", "media-roots", "set.roots.title", FolderOpen],
  ["services", "services-qb", "acct.svc.qbTitle", Download],
  ["services", "services-openlist", "set.nav.cloud", Cloud],
  ["ai", "ai-providers", "set.nav.models", Bot],
];
export function SettingsShortcuts({ tabs, navigate }: { tabs: SettingsTabKey[]; navigate: Navigate }) {
  const t = useT();
  return <nav className="settings-shortcuts" aria-label={t("set.nav.frequent")}>
    <strong><Zap size={15} aria-hidden="true" />{t("set.nav.frequent")}</strong>
    {SHORTCUTS.filter(([tab]) => tabs.includes(tab)).map(([tab, anchor, label, Icon]) =>
      <button key={anchor} type="button" onClick={() => navigate(tab, anchor)}>
        <Icon size={16} aria-hidden="true" />{t(label)}
      </button>)}
  </nav>;
}

interface Pane {
  title: MessageKey;
  anchors: string[];
  adminOnly?: boolean;
  acoustic?: boolean;
  independent?: boolean;
}

/** The same membership selects a pane for sidebar, search and legacy links.
 * Independent cards have their own saves, outside the shared settings form. */
const PANES: Partial<Record<SettingsTabKey, Pane[]>> = {
  personal: [
    { title: "set.nav.appearance", anchors: ["personal-language", "personal-theme", "personal-font-size", "personal-ui-font"] },
    { title: "set.nav.style", anchors: ["personal-subtitle-style"] },
    { title: "set.nav.songs", anchors: ["personal-song-badge"], acoustic: true },
  ],
  ai: [
    { title: "set.nav.capabilities", anchors: ["ai-general", "ai-frame-identify", "ai-file-approval", "ai-download-delete-approval"] },
    { title: "set.nav.models", anchors: ["ai-providers"] },
    { title: "set.nav.resources", anchors: ["ai-resources", "ai-prompts"] },
    { title: "set.nav.tools", anchors: ["ai-mcp"], adminOnly: true, independent: true },
  ],
  subtitles: [
    { title: "set.nav.online", anchors: ["subtitles-source"] },
    { title: "acct.sub.aisubsTitle", anchors: ["subtitles-aisubs", "subtitles-elevenlabs", "subtitles-aisubs-advanced"] },
    { title: "acct.sub.hardsubTitle", anchors: ["subtitles-hardsub"] },
    { title: "set.nav.fonts", anchors: ["subtitles-fonts"] },
    { title: "set.nav.acoustic", anchors: ["subtitles-acoustic"], independent: true },
  ],
  services: [
    { title: "set.nav.downloads", anchors: ["services-qb", "services-downloads", "services-qbqueue"] },
    { title: "set.nav.cloud", anchors: ["services-openlist", "services-pikpak"] },
    { title: "set.nav.mail", anchors: ["services-smtp"] },
    { title: "set.nav.network", anchors: ["services-proxy"], adminOnly: true, independent: true },
    { title: "set.pcore.title", anchors: ["services-proxy-core", "services-proxy-subscription"], adminOnly: true, independent: true },
    { title: "set.nav.maintenance", anchors: ["services-hardware", "services-ports", "services-backup", "services-wizard"], independent: true },
  ],
  users: [
    { title: "set.nav.accounts", anchors: ["users-list"] },
    { title: "set.nav.access", anchors: ["users-guest", "users-invites"] },
  ],
};

const PaneContext = createContext<{ panes: Pane[]; current?: Pane; select: (anchor: string) => void }>({
  panes: [], select: () => undefined,
});
export function SettingsPanels({ tab, anchor, admin, acoustic, select, children }: {
  tab: SettingsTabKey; anchor?: string; admin: boolean; acoustic: boolean; select: (anchor: string) => void; children: ReactNode;
}) {
  const panes = (PANES[tab] ?? []).filter(p => (!p.adminOnly || admin) && (!p.acoustic || acoustic));
  const current = panes.find(p => anchor && p.anchors.includes(anchor)) ?? panes[0];
  return <PaneContext.Provider value={{ panes, current, select }}>{children}</PaneContext.Provider>;
}
export function SettingsPanelTabs() {
  const t = useT();
  const { panes, current, select } = useContext(PaneContext);
  if (panes.length < 2) return null;
  return <div className="settings-panes" role="group" aria-label={t("set.nav.sections")}>
    {panes.map(pane => <button type="button" key={pane.title} aria-pressed={current === pane}
      onClick={() => select(pane.anchors[0])}>{t(pane.title)}</button>)}
  </div>;
}

export function useIndependentPane() {
  return Boolean(useContext(PaneContext).current?.independent);
}

/** Keep the mounted form, draft, query and save registrations alive. */
export function SettingsArea({ anchor, children }: { anchor: string; children: ReactNode }) {
  const { current } = useContext(PaneContext);
  return <div className="settings-area" hidden={Boolean(current && !current.anchors.includes(anchor))}>{children}</div>;
}
