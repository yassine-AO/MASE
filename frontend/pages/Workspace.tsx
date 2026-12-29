import { useRef, useState } from "react";
import { ArrowUpRight, Lightbulb, ScanSearch, Layers } from "lucide-react";
import PromptForm from "../components/PromptForm";
import type { RunLinks } from "../types/run";
import Wave from "../components/Wave";
const examples = [
  [
    Lightbulb,
    "Générer des idées",
    "Propose trois idées d’applications pour faciliter la vie des étudiants sur le campus.",
  ],
  [
    ScanSearch,
    "Évaluer un projet",
    "Analyse les risques et la faisabilité d’un service de livraison à vélo en centre-ville.",
  ],
  [
    Layers,
    "Comparer des pistes",
    "Compare trois stratégies pour réduire le gaspillage alimentaire dans une université et propose un plan d’action.",
  ],
] as const;
export default function Workspace({
  submit,
}: {
  submit: (data: RunLinks) => void;
}) {
  const [prompt, setPrompt] = useState("");
  const [service, setService] = useState<"brainstorm" | "research">("brainstorm");
  const input = useRef<HTMLTextAreaElement>(null);
  return (
    <>
      <section className="hero">
        <Wave />
        {service === "research" ? <>
          <b className="label">Research</b>
          <h1>Quelle question <span>documenter ?</span></h1>
          <p>Les agents recherchent des sources et vérifient les preuves citées.</p>
        </> : <>
          <b className="label">Brainstorm</b>
          <h1>Quelle idée <span>explorer ?</span></h1>
          <p>Un agent répond directement. Pour une analyse approfondie, quatre agents collaborent.</p>
        </>}
      </section>
      <PromptForm
        input={input}
        prompt={prompt}
        onChange={setPrompt}
        submit={submit}
        service={service}
        onService={setService}
      />
      <h2 className="examplesTitle">Exemples de demandes</h2>
      <div className="grid">
        {examples.map(([Icon, title, text]) => (
          <button
            className="card example"
            key={title}
            onClick={() => {
              setService("brainstorm");
              setPrompt(text);
              input.current?.focus();
            }}
          >
            <span className="row">
              <Icon />
              <strong>{title}</strong>
              <ArrowUpRight />
            </span>
            <span>{text}</span>
          </button>
        ))}
      </div>
    </>
  );
}
