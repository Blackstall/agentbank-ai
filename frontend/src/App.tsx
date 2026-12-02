import { useCallback, useEffect, useState } from "react";
import { api, type Health } from "./api";
import { About } from "./pages/About";
import { Audit, Cases, Runs } from "./pages/Lists";
import { Workspace } from "./pages/Workspace";

function useHash() {
  const [hash, setHash] = useState(window.location.hash || "#/cases");
  useEffect(() => {
    const on = () => setHash(window.location.hash || "#/cases");
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  const navigate = useCallback((h: string) => {
    window.location.hash = h;
  }, []);
  return [hash, navigate] as const;
}

export default function App() {
  const [hash, navigate] = useHash();
  const [health, setHealth] = useState<Health | null>(null);
  useEffect(() => {
    api.health().then(setHealth).catch(() => undefined);
  }, []);
  const [path, query] = hash.slice(1).split("?");
  const params = new URLSearchParams(query ?? "");
  const parts = path.split("/").filter(Boolean);
  let page: React.ReactNode;
  if (parts[0] === "cases" && parts[1]) page = <Workspace key={parts[1]} caseId={parts[1]} runParam={params.get("run")} evParam={params.get("ev")} navigate={navigate} />;
  else if (parts[0] === "runs") page = <Runs navigate={navigate} />;
  else if (parts[0] === "audit") page = <Audit />;
  else if (parts[0] === "about") page = <About />;
  else page = <Cases navigate={navigate} />;
  const nav = (h: string, label: string) => (
    <a href={h} className={hash.startsWith(h) ? "active" : ""}>{label}</a>
  );
  return (
    <>
      <header className="topbar">
        <div className="topbar-inner">
          <a href="#/cases" className="brand">
            <img src="/favicon.svg" width={28} height={28} alt="" />
            <span>
              AgentBank AI
              <small>Agentic investigation assistant</small>
            </span>
          </a>
          <nav className="nav">
            {nav("#/cases", "Cases")}
            {nav("#/runs", "Runs")}
            {nav("#/audit", "Audit log")}
            {nav("#/about", "How it works")}
          </nav>
          {health && <span className="writer-pill" title={health.writer_reason}>Summary writer: {health.writer}</span>}
        </div>
      </header>
      <div className="synthetic">Synthetic data only · fictional customers, cases and handbook · agents cannot take any action on accounts</div>
      <main>{page}</main>
      <footer>{health?.disclaimer}</footer>
    </>
  );
}
