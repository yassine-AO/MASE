import type { ResearchClaim, ResearchOutput } from "../types/run";

function safeLink(url: string) {
  try {
    const parsed = new URL(url);
    if (["http:", "https:"].includes(parsed.protocol) && !parsed.username && !parsed.password) {
      return parsed.href;
    }
  } catch {
    return undefined;
  }
}

export default function ResearchResult({ result }: { result: ResearchOutput }) {
  const sources = new Map(result.sources.map(source => [source.source_id, source]));

  function renderClaim(item: ResearchClaim) {
    return (
      <section key={item.claim_id}>
        <p>{item.kind === "interpretation" && <strong>Interprétation · </strong>}{item.claim}</p>
        {item.citations.map(citation => {
          const source = sources.get(citation.source_id);
          const link = result.provider === "tavily" && source?.consulted_url === citation.url
            ? safeLink(citation.url) : undefined;
          return (
            <details key={citation.number}>
              <summary>[{citation.number}] {source?.title ?? citation.source_id}</summary>
              <blockquote>{citation.quote}</blockquote>
              {link && <a href={link} target="_blank" rel="noopener noreferrer">Ouvrir la source</a>}
            </details>
          );
        })}
      </section>
    );
  }

  return (
    <article className="card document-result" aria-label="Rapport de recherche">
      <b className="label">{result.provider === "mock" ? "Research · Fixtures synthétiques" : "Research · Tavily"}</b>
      <h2>Rapport de recherche</h2>
      <p lang={result.language}>{result.summary}</p>
      <div lang={result.language}>{result.findings.map(renderClaim)}</div>
      {result.contradictions.length > 0 && <>
        <h3>Désaccords entre sources</h3>
        {result.contradictions.map(({ positions }) => (
          <div key={positions.map(item => item.claim_id).join("-")} lang={result.language}>
            {positions.map(renderClaim)}
          </div>
        ))}
      </>}
      {result.limitations.length > 0 && <>
        <h3>Limites</h3>
        <ul lang={result.language}>{result.limitations.map(note => <li key={note}>{note}</li>)}</ul>
      </>}
    </article>
  );
}
