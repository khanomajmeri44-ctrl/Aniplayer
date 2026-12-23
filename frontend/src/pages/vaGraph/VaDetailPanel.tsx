import { useNavigate } from "react-router-dom";
import { ExternalLink, X } from "lucide-react";
import PersonDetail from "../../components/PersonDetail";
import { useT } from "../../i18n";
import { GlassButton } from "../../components/Ui";
import { displayName, neighborsOf, type GraphModel } from "./model";
import { edgeKey } from "./model";

interface VaDetailPanelProps {
  personId: number;
  model: GraphModel;
  onSelect: (id: number) => void;
  onClose: () => void;
}

/** 声优详情侧栏: 头像档案 + 共同出演 chips(点击在图内跳转) + PersonDetail
 * (自带作品网格与 /library/:id、/discover 深链跳转) + 完整人物页入口。 */
export default function VaDetailPanel({ personId, model, onSelect, onClose }: VaDetailPanelProps) {
  const t = useT();
  const navigate = useNavigate();
  const node = model.nodeById.get(personId);
  if (!node) return null;
  const coStars = neighborsOf(model, personId);
  return (
    <aside className="va-detail-panel glass-surface" aria-label={t("vaGraph.detailPanel")}>
      <header className="va-detail-head">
        <img src={node.avatar || "/static/app-icon-192.png"} alt="" onError={(event) => { event.currentTarget.src = "/static/app-icon-192.png"; }} />
        <div className="va-detail-title">
          <h2>{displayName(node)}</h2>
          {node.name_original && node.name_original !== node.name && <small>{node.name_original}</small>}
          <div className="va-detail-badges">
            <span className="va-badge">{t("vaGraph.worksCount", { count: node.works })}</span>
            {node.lead_roles > 0 && <span className="va-badge accent">{t("vaGraph.leadCount", { count: node.lead_roles })}</span>}
          </div>
        </div>
        <button type="button" className="va-detail-close" aria-label={t("vaGraph.close")} onClick={onClose}><X size={18} /></button>
      </header>
      {coStars.length > 0 && (
        <section className="va-costars">
          <h3>{t("vaGraph.coStars")}</h3>
          <div className="va-costar-row">
            {coStars.map((star) => {
              const starId = Number(star.id);
              const edge = model.edgeByKey.get(edgeKey(personId, starId));
              return (
                <button key={starId} type="button" className="va-costar-chip" onClick={() => onSelect(starId)}>
                  <img src={star.avatar || "/static/app-icon-192.png"} alt="" loading="lazy" onError={(event) => { event.currentTarget.src = "/static/app-icon-192.png"; }} />
                  <span>{displayName(star)}</span>
                  <em>×{edge?.weight ?? 1}</em>
                </button>
              );
            })}
          </div>
        </section>
      )}
      <div className="va-detail-body">
        <PersonDetail personId={personId} />
      </div>
      <footer className="va-detail-foot">
        <GlassButton onClick={() => navigate(`/people/${personId}`)}><ExternalLink size={16} />{t("vaGraph.openPersonPage")}</GlassButton>
      </footer>
    </aside>
  );
}
