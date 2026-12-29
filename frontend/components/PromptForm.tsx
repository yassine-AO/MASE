import { useEffect, useRef, useState, type RefObject } from "react";
import { ArrowRight, FileCheck2, Info, Paperclip } from "lucide-react";
import { api } from "../services/api";
import type { RunLinks } from "../types/run";
import type { UploadReceipt } from "../types/upload";

const receiptKey = "mase.pdf";
const configuredLimit = Number(import.meta.env.VITE_MAX_UPLOAD_BYTES);
const maxBytes =
  Number.isSafeInteger(configuredLimit) && configuredLimit > 0
    ? configuredLimit
    : 10 * 1024 * 1024;

function fileSize(bytes: number) {
  if (bytes < 1024) return bytes + " octets";
  const mib = bytes >= 1024 * 1024;
  return (
    (bytes / (mib ? 1024 * 1024 : 1024)).toLocaleString("fr-FR", {
      maximumFractionDigits: 2,
    }) + (mib ? " Mio" : " Kio")
  );
}

function lastReceipt(): UploadReceipt | null {
  try {
    const saved = JSON.parse(sessionStorage.getItem(receiptKey) ?? "null");
    return typeof saved?.upload_id === "string" &&
      typeof saved.original_name === "string" &&
      Number.isSafeInteger(saved.size_bytes)
      ? saved
      : null;
  } catch {
    return null;
  }
}

async function validatePdf(file: File) {
  if (
    !/^.+\.pdf$/i.test(file.name) ||
    (file.type && file.type !== "application/pdf")
  )
    throw Error("Sélectionnez un fichier PDF.");
  if (!file.size) throw Error("Le fichier PDF est vide.");
  if (file.size > maxBytes)
    throw Error("Le PDF dépasse la limite de " + fileSize(maxBytes) + ".");
  // Only inspect the header here. FastAPI checks the full document and encryption.
  if (!/^%PDF-(1\.[0-7]|2\.0)[\r\n]/.test(await file.slice(0, 9).text()))
    throw Error("Ce fichier ne contient pas d’en-tête PDF valide.");
}

interface Props {
  input: RefObject<HTMLTextAreaElement | null>;
  prompt: string;
  onChange: (value: string) => void;
  submit: (run: RunLinks) => void;
  service: "brainstorm" | "research";
  onService: (value: "brainstorm" | "research") => void;
}

export default function PromptForm({ input, prompt, onChange, submit, service, onService }: Props) {
  const file = useRef<HTMLInputElement>(null);
  const pending = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState<"upload" | "run" | null>(null);
  const [error, setError] = useState("");
  const [receipt, setReceipt] = useState(lastReceipt);
  useEffect(() => () => pending.current?.abort(), []);

  const text = prompt.trim();
  // Python counts Unicode code points, while HTML maxLength counts UTF-16 units.
  const length = Array.from(text).length;
  const searchTooLong = service === "research" && Array.from(text.replace(/\s+/g, " ")).length > 400;
  const invalid =
    length > 12000
      ? "La demande dépasse 12 000 caractères."
      : text.includes("\0")
        ? "Retirez le caractère nul de la demande."
        : prompt && !text
          ? "La demande doit contenir du texte."
          : "";

  async function send(pdf?: File, mode?: "qa" | "summary") {
    if (pending.current || (!pdf && mode !== "summary" && (!text || invalid || (!mode && searchTooLong)))) return;
    const controller = new AbortController();
    pending.current = controller;
    const { signal } = controller;
    setBusy(pdf ? "upload" : "run");
    setError("");
    try {
      if (pdf) {
        await validatePdf(pdf);
        if (signal.aborted) return;
        // Some file pickers omit the MIME type even on a valid PDF.
        const body = pdf.type
          ? pdf
          : new File([pdf], pdf.name, { type: "application/pdf" });
        const data = await api.upload(body, signal);
        if (signal.aborted) return;
        setReceipt(data);
        try {
          sessionStorage.setItem(receiptKey, JSON.stringify(data));
        } catch {
          setError(
            "Import réussi. Le navigateur ne peut pas mémoriser le reçu. Conservez son identifiant.",
          );
        }
      } else {
        const run = await api.create(
          mode === "summary" ? "Résume le document et ses concepts principaux." : text,
          signal, mode && receipt ? { upload_id: receipt.upload_id, mode } : undefined,
          service,
        );
        if (!signal.aborted) submit(run);
      }
    } catch (e) {
      if (!signal.aborted)
        setError(e instanceof Error ? e.message : "Échec de l’envoi.");
    } finally {
      pending.current = null;
      if (!signal.aborted) setBusy(null);
    }
  }

  return (
    <>
      <form
        className="card composer"
        aria-busy={!!busy}
        onSubmit={(e) => {
          e.preventDefault();
          void send();
        }}
      >
        <label className="service-choice">
          Service
          <select value={service} disabled={!!busy} onChange={(event) => {
            onService(event.target.value === "research" ? "research" : "brainstorm");
            setError("");
          }}>
            <option value="brainstorm">Brainstorm</option>
            <option value="research">Research</option>
          </select>
        </label>
        <textarea
          aria-label="Votre demande"
          ref={input}
          value={prompt}
          readOnly={busy === "run"}
          aria-invalid={!!invalid}
          aria-describedby={
            invalid ? "prompt-limit prompt-error" : "prompt-limit"
          }
          onChange={(e) => {
            onChange(e.target.value);
            setError("");
          }}
          placeholder={service === "research" ? "Posez une question à documenter…" :
            "Décrivez votre idée, vos objectifs et vos contraintes…"}
          required
        />
        {invalid && (
          <p id="prompt-error" role="alert">
            {invalid}
          </p>
        )}
        {searchTooLong && !invalid && <p role="alert">La question Research dépasse 400 caractères normalisés.</p>}
        <div className="row">
          <input
            hidden
            ref={file}
            type="file"
            aria-label="Fichier PDF"
            accept=".pdf,application/pdf"
            onChange={(e) => {
              const pdf = e.target.files?.[0];
              e.target.value = "";
              if (pdf) void send(pdf);
            }}
          />
          <button
            type="button"
            disabled={!!busy}
            aria-describedby="pdf-note"
            onClick={() => file.current?.click()}
          >
            <Paperclip />
            {busy === "upload" ? "Import en cours…" : "Importer un PDF"}
          </button>
          <small id="prompt-limit">
            {length.toLocaleString("fr-FR")} / 12 000
          </small>
          <button
            type="submit"
            className="primary"
            disabled={!!busy || !text || !!invalid || searchTooLong}
          >
            {busy === "run" ? "Lancement…" : service === "research" ? "Lancer la recherche" : "Lancer la simulation"}
            <ArrowRight />
          </button>
        </div>
      </form>
      {error && <p role="alert">{error}</p>}
      <p className="note" id="pdf-note">
        <Info /> PDF · {fileSize(maxBytes)} et 100 pages maximum.
        Après import, choisissez le résumé ou posez une question dans le champ ci-dessus.
      </p>
      {receipt && (
        <div role="status" className="card receipt">
          <FileCheck2 />
          <div>
            Dernier PDF importé · <strong>{receipt.original_name}</strong> (
            {fileSize(receipt.size_bytes)})<br />
            <code>{receipt.upload_id}</code>
            <p>Les passages analysés peuvent être envoyés au fournisseur IA configuré.</p>
            <div className="pdf-actions">
              <button type="button" className="primary" disabled={!!busy}
                onClick={() => void send(undefined, "summary")}>Résumer le PDF</button>
              <button type="button" disabled={!!busy || !text || !!invalid}
                onClick={() => void send(undefined, "qa")}>Interroger le PDF</button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
