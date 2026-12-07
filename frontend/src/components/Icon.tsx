const paths = {
  dashboard: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zm11 0h7v7h-7z',
  map: 'M3 5.5 9 3l6 2.5L21 3v15.5L15 21l-6-2.5L3 21V5.5ZM9 3v15.5M15 5.5V21',
  discovery: 'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0ZM16 16l5 5',
  monitoring: 'M2 12h5l3-7 4 14 3-7h5',
  alerts: 'M18 8a6 6 0 0 0-12 0c0 5-1 6-3 8h18c-2-2-3-3-3-8ZM10 20a2 2 0 0 0 4 0',
  settings: 'm9 3-.8 2.4-2 .9-2.4-.7L2 8.5l1.8 1.8v3.4L2 15.5l1.8 2.9 2.4-.7 2 .9L9 21h6l.8-2.4 2-.9 2.4.7 1.8-2.9-1.8-1.8v-3.4L22 8.5l-1.8-2.9-2.4.7-2-.9L15 3H9Zm6 9a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z',
  add: 'M12 5v14M5 12h14',
  edit: 'm3 17 10-10 4 4L7 21H3v-4Zm10-10 3-3a2 2 0 0 1 2.8 0L20 5.2a2 2 0 0 1 0 2.8l-3 3',
  save: 'M4 3h13l4 4v14H3V3h1Zm3 0v6h10V3M7 21v-8h10v8',
  cancel: 'm6 6 12 12M18 6 6 18',
  details: 'M2 12s4-6 10-6 10 6 10 6-4 6-10 6-10-6-10-6Zm13 0a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z',
  external: 'M13 3h8v8m0-8-10 10M10 5H4v15h15v-6',
  inventory: 'M4 5h16v15H4zM4 9h16m-10 4h4',
  previous: 'm14 5-7 7 7 7',
  next: 'm10 5 7 7-7 7',
  back: 'M20 12H4m0 0 6-6m-6 6 6 6',
  refresh: 'M20 8A8 8 0 0 0 6 5L3 8m0-5v5h5m-4 8a8 8 0 0 0 14 3l3-3m0 5v-5h-5',
  login: 'M13 4h7v16h-7M3 12h12m-5-5 5 5-5 5',
  logout: 'M11 4H4v16h7m-2-8h12m-5-5 5 5-5 5',
  confirm: 'm5 12 4 4L19 6',
  link: 'm10 14 4-4m-6 6-2 2a3.5 3.5 0 0 1-5-5l4-4a3.5 3.5 0 0 1 5 0m4 6a3.5 3.5 0 0 0 5 0l4-4a3.5 3.5 0 0 0-5-5l-2 2',
  authorize: 'M12 2 4 5v6c0 5 3 8 8 11 5-3 8-6 8-11V5l-8-3ZM8 12l3 3 5-5',
  play: 'm7 4 14 8-14 8V4Z',
  stop: 'M6 6h12v12H6z',
  copy: 'M8 8h12v13H8zM16 8V3H4v13h4',
  terminal: 'M3 5h18v14H3zM7 9l3 3-3 3m6 0h4',
  history: 'M4 10a8 8 0 1 1 1 7M4 4v6h6m2-3v5l3 2',
  filters: 'M3 4h18l-7 8v7l-4 2v-9L3 4Z',
  image: 'M3 4h18v16H3zM3 16l5-5 4 4 3-3 6 6m-4-9a1 1 0 1 1-2 0 1 1 0 0 1 2 0Z',
  remove: 'M4 6h16M9 6V3h6v3m3 0-1 15H7L6 6m4 4v7m4-7v7',
  undo: 'M4 4v6h6m-6 0 4-4a7 7 0 1 1 6 12',
  expand: 'm5 9 7 7 7-7',
  collapse: 'm5 15 7-7 7 7',
  list: 'M8 5h12M8 12h12M8 19h12M4 5h.01M4 12h.01M4 19h.01',
  network: 'M9 3h6v5H9zM3 16h6v5H3zm12 0h6v5h-6zM12 8v4m-6 4v-4h12v4',
} as const;

export function Icon({ name }: { name: keyof typeof paths }) {
  return <svg className="action-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
    <path d={paths[name]} />
  </svg>;
}
