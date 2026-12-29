import type { DocumentOutput } from "../types/run";

export default function DocumentResult({ result }: { result: DocumentOutput }) {
  return (
    <article className="card document-result">
      <b className="label">PDF · {result.page_count} p.</b>
      <h2>{result.extractive ? "Extraits · mode local" :
        result.mode === "summary" ? "Synthèse du document" : "Réponse documentée"}</h2>
      {result.unreadable_pages.length > 0 && (
        <p>Pages sans texte lisible · {result.unreadable_pages.join(", ")}</p>
      )}
      {!result.citations.length && <p>Aucun passage ne permet de répondre.</p>}
      {result.citations.map(({ claim, page, quote }, i) => (
        <section key={i}>
          <p>{claim}</p>
          {result.extractive ? <strong>Page {page}</strong> :
            <details>
              <summary>Page {page} · Voir la source</summary>
              <blockquote>{quote}</blockquote>
            </details>}
        </section>
      ))}
    </article>
  );
}
