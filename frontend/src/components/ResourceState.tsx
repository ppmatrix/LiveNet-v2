import { administrativeStates } from '../api/contracts';

export function ResourceState({ value }: { value: string }) {
  const known = Object.hasOwn(administrativeStates, value);
  return <span className={'state state-' + (known ? value : 'unknown')}>
    <span className="state-dot" aria-hidden="true" />{known ? administrativeStates[value] : value}
  </span>;
}

export function formatDate(value: string | null): string {
  if (!value) return 'Unavailable';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? 'Unavailable'
    : new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeStyle: 'short' }).format(date);
}
