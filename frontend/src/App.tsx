import { useEffect, useState, useMemo } from "react";
import { History, PanelsTopLeft, Plus } from "lucide-react";
import {
  HashRouter,
  Link,
  NavLink,
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
  useParams,
} from "react-router-dom";
import { api, links } from "../services/api";
import type { RunLinks } from "../types/run";
import Workspace from "../pages/Workspace";
import HistoryPage from "../pages/History";
import Run from "../pages/Run";
import "@fontsource-variable/dm-sans/index.css";
import "@fontsource-variable/space-grotesk/index.css";
import "./style.css";

function Simulation({ created }: { created?: RunLinks }) {
  const { id = "" } = useParams();
  const run = useMemo(
    () => (created?.run_id === id ? created : links(id)),
    [id, created],
  );
  if (!/^[a-f0-9-]{36}$/.test(id)) return <Navigate to="/" replace />;
  return <Run key={id} run={run} fresh={created === run} />;
}

function Layout() {
  const [created, setCreated] = useState<RunLinks>();
  const [online, setOnline] = useState<boolean>();
  const { pathname, state } = useLocation();
  const historySearch = pathname.startsWith("/run/")
    ? state?.historySearch
    : undefined;
  const navigate = useNavigate();
  useEffect(() => {
    window.scrollTo(0, 0);
    if (!pathname.startsWith("/run/")) setCreated(undefined);
  }, [pathname]);
  useEffect(() => {
    const controller = new AbortController();
    function ping() {
      api.health(controller.signal).then(
        () => setOnline(true),
        () => {
          if (!controller.signal.aborted) setOnline(false);
        },
      );
    }
    ping();
    const interval = setInterval(ping, 30000);
    return () => {
      controller.abort();
      clearInterval(interval);
    };
  }, []);
  return (
    <>
      <header>
        <nav aria-label="Navigation principale">
          <Link className="brand" to="/">
            <img alt="" src="/mark.svg" width="38" height="32" />
            MASE
          </Link>
          <div className="tabs">
            <NavLink to="/" end>
              <PanelsTopLeft />
              Atelier
            </NavLink>
            <NavLink to={{ pathname: "/history", search: historySearch }}>
              <History />
              Historique
            </NavLink>
          </div>
          <small className={online ? "online" : ""}>
            <i />
            {online === undefined
              ? "Connexion…"
              : online
                ? "API connectée"
                : "API hors ligne"}
          </small>
        </nav>
      </header>
      <main>
        {pathname !== "/" && (
          <Link to="/" className="back">
            <Plus />
            Nouvelle simulation
          </Link>
        )}
        <Routes>
          <Route
            path="/"
            element={
              <Workspace
                submit={(data) => {
                  setCreated(data);
                  navigate("/run/" + data.run_id);
                }}
              />
            }
          />
          <Route path="/history" element={<HistoryPage />} />
          <Route path="/run/:id" element={<Simulation created={created} />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </main>
    </>
  );
}
export default function App() {
  return (
    <HashRouter>
      <Layout />
    </HashRouter>
  );
}
