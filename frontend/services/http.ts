import { apiBaseUrl } from "./config";

export class ApiError extends Error {
  constructor(
    message: string,
    readonly kind: "http" | "network" | "timeout" | "invalid",
    readonly status?: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

function httpError(status: number, detail: unknown) {
  const messages: Record<number, string> = {
    400: "Envoi invalide. Vérifiez le fichier sélectionné.",
    404: "Simulation introuvable.",
    413: "Le PDF dépasse la taille autorisée.",
    415: "Sélectionnez un fichier au format PDF.",
    422: "La demande est invalide. Vérifiez les données saisies.",
    503: "Service temporairement indisponible. Réessayez plus tard.",
  };
  let message = messages[status] ?? "La requête a échoué.";
  if (status === 422 && typeof detail === "string") {
    if (detail === "PDF exceeds 100 pages.")
      message = "Le PDF dépasse la limite de 100 pages.";
    else if (detail === "Encrypted PDFs are not supported.")
      message = "Les PDF chiffrés ne sont pas pris en charge.";
    else if (detail.includes("PDF") || detail.includes("filename"))
      message = "PDF invalide. Vérifiez le fichier et son nom.";
  }
  return new ApiError(message + " (HTTP " + status + ")", "http", status);
}

export async function request<T>(
  path: string,
  check: (data: T) => boolean,
  options: RequestInit = {},
): Promise<T> {
  const timeout = AbortSignal.timeout(30000);
  const signal = options.signal
    ? AbortSignal.any([options.signal, timeout])
    : timeout;
  try {
    const response = await fetch(apiBaseUrl + path, { ...options, signal });
    const body = await response.text();
    let data;
    try {
      data = JSON.parse(body);
    } catch {
      data = null;
    }
    if (!response.ok) throw httpError(response.status, data?.detail);
    if (!data || typeof data !== "object" || !check(data)) {
      throw new ApiError(
        "Réponse API invalide. Réessayez plus tard.",
        "invalid",
        response.status,
      );
    }
    return data;
  } catch (e) {
    if (e instanceof ApiError || options.signal?.aborted) throw e;
    if (timeout.aborted)
      throw new ApiError(
        options.method === "POST"
          ? "Délai dépassé. Vérifiez la réception avant de renouveler l’envoi."
          : "Délai dépassé. Réessayez.",
        "timeout",
      );
    throw new ApiError(
      "API inaccessible. Vérifiez la connexion et réessayez.",
      "network",
    );
  }
}
