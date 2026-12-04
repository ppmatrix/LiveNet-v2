import type { Check, ResourceAvailability } from '../api/monitoring';

type Status = { label: string; tone: 'up' | 'down' | 'neutral' };

export const availabilityUnconfirmed: Status = { label: 'Por confirmar', tone: 'neutral' };

export const noChecks: Status = { label: 'Sem checks configurados.', tone: 'neutral' };

export function checkAvailability(check: Check, current = true): Status {
  if (!current) return availabilityUnconfirmed;
  const effective = check.effective_state;
  if (effective === 'disabled' || !check.enabled) return { label: 'Desabilitado', tone: 'neutral' };
  if (effective === 'blocked' || check.operational_condition.startsWith('blocked_')) {
    return { label: 'Bloqueado', tone: 'neutral' };
  }
  if (check.freshness === 'stale' || effective === 'stale') return { label: 'Desatualizado', tone: 'neutral' };
  if (check.freshness === 'clock_uncertain') return { label: 'Hora por confirmar', tone: 'neutral' };
  if (!check.last_result) return { label: 'Sem resultados', tone: 'neutral' };
  if (check.freshness === 'fresh') {
    const state = effective ?? check.confirmed_state;
    return resourceAvailability(state);
  }
  return availabilityUnconfirmed;
}

export function resourceAvailability(state?: ResourceAvailability): Status {
  if (state === 'up') return { label: 'Disponível', tone: 'up' };
  if (state === 'down') return { label: 'Indisponível', tone: 'down' };
  if (state === 'unknown') return availabilityUnconfirmed;
  return noChecks;
}

export function AvailabilityIndicator({ status }: { status: Status }) {
  return <span className="availability-indicator" data-tone={status.tone}>
    <span className="availability-dot" aria-hidden="true" />
    {status.label}
  </span>;
}
