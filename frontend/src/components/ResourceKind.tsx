import { resourceTypeLabel } from '../api/contracts';

export function ResourceKind({ value }: { value: string }) {
  return <span className="resource-kind" data-kind={value}>{resourceTypeLabel(value)}</span>;
}
