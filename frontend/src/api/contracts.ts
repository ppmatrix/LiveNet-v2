export interface User {
  id: string;
  login: string;
  roles: string[];
}

export type ManualPower = 'on' | 'off';

export interface ResourceDetails {
  link?: string | null;
  notes?: string | null;
  manual_power?: ManualPower | null;
  ssh_alias?: string | null;
}

export const SSH_ALIAS = /^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$/;

export interface Resource extends ResourceDetails {
  has_image?: boolean;
  id: string;
  resource_type: string;
  display_name: string;
  description: string | null;
  administrative_state: string;
  attributes: Record<string, unknown>;
  created_at: string | null;
  updated_at: string | null;
  archived_at: string | null;
  row_version: number;
}

export interface ResourcePage {
  items: Resource[];
  total: number;
  page: number;
  per_page: number;
}

export const resourceTypes: Readonly<Record<string, string>> = {
  physical_host: 'Physical host', virtual_machine: 'Virtual machine',
  container: 'Container', network_device: 'Network device',
  storage_device: 'Storage device', iot_device: 'IoT device',
  service: 'Service', cluster: 'Cluster', network: 'Network',
};

export function supportsManualHosting(type: string): boolean {
  return type === 'service' || type === 'container';
}

export const administrativeStates: Readonly<Record<string, string>> = {
  active: 'Active', maintenance: 'Under maintenance', disabled: 'Disabled', archived: 'Archived',
};

export function resourceTypeLabel(value: string): string {
  return Object.hasOwn(resourceTypes, value) ? resourceTypes[value]! : value;
}
