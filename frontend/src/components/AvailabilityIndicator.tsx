import type { Check, ResourceAvailability } from '../api/monitoring';

type Status = { label: string; tone: 'up' | 'down' | 'neutral' };

export const freshnessLabels: Record<Check['freshness'], string> = {
  fresh: 'Current',
  stale: 'Stale',
  never_observed: 'No valid observation',
  clock_uncertain: 'Time unconfirmed',
};

export const availabilityUnconfirmed: Status = { label: 'Unconfirmed', tone: 'neutral' };

export const noChecks: Status = { label: 'No checks configured.', tone: 'neutral' };

export function checkAvailability(check: Check, current = true): Status {
  if (!current) return availabilityUnconfirmed;
  const effective = check.effective_state;
  if (effective === 'disabled' || !check.enabled) return { label: 'Disabled', tone: 'neutral' };
  if (effective === 'blocked' || check.operational_condition.startsWith('blocked_')) {
    return { label: 'Blocked', tone: 'neutral' };
  }
  if (check.freshness === 'stale' || effective === 'stale') return { label: 'Stale', tone: 'neutral' };
  if (check.freshness === 'clock_uncertain') return { label: 'Time unconfirmed', tone: 'neutral' };
  if (!check.last_result) return { label: 'No results', tone: 'neutral' };
  if (check.freshness === 'fresh') {
    const state = effective ?? check.confirmed_state;
    return resourceAvailability(state);
  }
  return availabilityUnconfirmed;
}

export function resourceAvailability(state?: ResourceAvailability): Status {
  if (state === 'up') return { label: 'Available', tone: 'up' };
  if (state === 'down') return { label: 'Unavailable', tone: 'down' };
  if (state === 'unknown') return availabilityUnconfirmed;
  return noChecks;
}

export function AvailabilityIndicator({ status }: { status: Status }) {
  return <span className="availability-indicator" data-tone={status.tone}>
    <span className="availability-dot" aria-hidden="true" />
    {status.label}
  </span>;
}
