/** 小寻专属星芒图标：主星四角凹弧（竖向略拉长）+ 右上伴星。
 * 路径与安卓端 ui/components/AgentSparkle.kt 完全一致。 */
export function AgentSparkle({ size = 18, className }: { size?: number; className?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true" className={className}>
      <path fill="currentColor" d="M10.5 3.5C11.3 8.8 14.2 11.7 19.5 12.5C14.2 13.3 11.3 16.2 10.5 21.5C9.7 16.2 6.8 13.3 1.5 12.5C6.8 11.7 9.7 8.8 10.5 3.5Z" />
      <path fill="currentColor" d="M18.9 2.4C19.2 4 20 4.8 21.6 5.1C20 5.4 19.2 6.2 18.9 7.8C18.6 6.2 17.8 5.4 16.2 5.1C17.8 4.8 18.6 4 18.9 2.4Z" />
    </svg>
  );
}
