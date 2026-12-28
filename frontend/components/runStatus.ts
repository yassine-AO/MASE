import type { RunStatus } from "../types/run";

export const statuses: Record<RunStatus, string> = {
  pending: "En attente",
  running: "En cours",
  completed: "Terminée",
  failed: "Échec",
  cancelled: "Annulée",
};

export function isStatus(value: string | null): value is RunStatus {
  return value !== null && Object.prototype.hasOwnProperty.call(statuses, value);
}
