import { ArrowLeft } from "lucide-react";
import { useNavigate, useParams } from "react-router-dom";
import PersonDetail, { personWorkDestination } from "../components/PersonDetail";

export { personWorkDestination as voiceActorWorkDestination };

export default function PersonPage() {
  const navigate = useNavigate();
  const personId = Number(useParams().id || 0);
  return <section className="page person-page">
    <button className="person-back" type="button" onClick={() => navigate(-1)}><ArrowLeft />返回</button>
    <PersonDetail personId={personId} />
  </section>;
}
