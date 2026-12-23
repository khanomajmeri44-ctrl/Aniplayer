import { Compass, Download, Library, LogOut, Settings, Sparkles, UserRound } from "lucide-react";
import { NavLink, useLocation } from "react-router-dom";
import { useSyncExternalStore } from "react";
import { useT, type MessageKey } from "../i18n";
import { logoKeyOf, themeStore } from "../lib/theme";
import type { PropsWithChildren } from "react";
import type { User } from "../types";
import { AgentSparkle } from "./AgentSparkle";
import { GlassButton } from "./Ui";

const baseNavItems: ReadonlyArray<{
  to: string;
  labelKey: MessageKey;
  icon: React.ComponentType<{ size?: number }>;
  agentOnly?: boolean;
}> = [
  { to: "/library", labelKey: "nav.library", icon: Library },
  { to: "/discover", labelKey: "nav.discover", icon: Compass },
  { to: "/agent", labelKey: "nav.agent", icon: AgentSparkle, agentOnly: true },
  { to: "/tasks", labelKey: "nav.tasks", icon: Download },
  { to: "/account", labelKey: "nav.account", icon: UserRound },
];

export default function Shell({ user, activeJobs, onLogout, children }: PropsWithChildren<{ user: User; activeJobs: number; onLogout: () => void }>) {
  const t = useT();
  const location = useLocation();
  const watching = location.pathname === "/watch";
  // 品牌 logo 随主题切换：预设用对应变体；小寻自定义按主色取最近内置变体（同安卓启动图标）。
  const snapshot = useSyncExternalStore(
    (listener) => themeStore.subscribe(listener),
    () => themeStore.snapshot,
  );
  const logoKey = logoKeyOf(snapshot);
  const logoSrc = logoKey ? `/static/logo/logo-${logoKey}.png` : "/static/app-icon-64.png";
  if (watching) return <>{children}</>;
  const canUseAgent = user.is_admin || user.permissions.includes("agent.use");
  const navItems = user.role === "guest"
    ? baseNavItems.filter((item) => item.to === "/library")
    : baseNavItems.filter((item) => !item.agentOnly || canUseAgent);
  return (
    <div className={`app-shell${location.pathname === "/agent" ? " agent-shell" : ""}`}>
      <header className="app-header">
        <div className="brand-lockup">
          <img src={logoSrc} alt="" onError={(event) => { event.currentTarget.src = "/static/app-icon-64.png"; }} />
          <div><span>Private Sync Board</span><strong>AniPlayer</strong></div>
        </div>
        <nav className="desktop-nav" aria-label={t("nav.main")}>
          {navItems.map(({ to, labelKey, icon: Icon }) => (
            <NavLink key={to} to={to} className={({ isActive }) => isActive ? "active" : ""}>
              <Icon size={18} /><span>{t(labelKey)}</span>
              {to === "/tasks" && activeJobs > 0 && <b>{activeJobs}</b>}
            </NavLink>
          ))}
        </nav>
        <div className="account-chip">
          <Sparkles size={16} /><span>{user.username}{user.role === "guest" ? ` · ${t("nav.guestTag")}` : ""}</span>
          {user.is_admin && <Settings size={15} />}
          <GlassButton aria-label={t("nav.logout")} title={t("nav.logout")} onClick={onLogout}><LogOut size={17} /></GlassButton>
        </div>
      </header>
      <main className="app-main">{children}</main>
      <nav className="mobile-nav" aria-label={t("nav.main")}>
        {navItems.map(({ to, labelKey, icon: Icon }) => (
          <NavLink key={to} to={to} className={({ isActive }) => isActive ? "active" : ""}>
            <span className="mobile-nav-icon"><Icon size={21} />{to === "/tasks" && activeJobs > 0 && <b>{activeJobs}</b>}</span>
            <span>{t(labelKey)}</span>
          </NavLink>
        ))}
      </nav>
    </div>
  );
}
