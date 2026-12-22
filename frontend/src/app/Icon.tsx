const PATHS = {
  search: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14ZM20 20l-4-4',
  theme: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18ZM12 3v18M12 8h7.5M12 12h9M12 16h7.5',
  map: 'M8.5 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0ZM20.5 9a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0ZM11.5 18.5a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0ZM8.5 6.5l7 2M6.5 8.5l2 7.5M16.5 11l-6 6',
  settings: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4',
  signout: 'M9 4H5v16h4M15 8l4 4-4 4M19 12H9',
  rename: 'M4 20h4L19 9l-4-4L4 16v4ZM13 7l4 4',
  archive: 'M3 5h18v4H3V5ZM5 9v10h14V9M10 13h4',
  close: 'M6 6l12 12M18 6L6 18',
  menu: 'M4 7h16M4 12h16M4 17h16',
  article: 'M6 3h9l4 4v14H6V3ZM15 3v4h4M9 12h7M9 16h7',
  write: 'M4 20h16M6 15l9.5-9.5 3 3L9 18H6v-3Z',
  check: 'M5 12.5l4.5 4.5L19 7.5',
  dot: 'M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6Z',
  copy: 'M9 9h11v11H9V9ZM5 15H4V4h11v1',
  eye: 'M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6ZM12 9.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5Z',
  eyeoff: 'M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6ZM4 4l16 16',
  pause: 'M9 5v14M15 5v14',
  play: 'M8 5l11 7-11 7V5Z',
}
export type IconName = keyof typeof PATHS

export const Icon = ({ name, size = 18 }: { name: IconName; size?: number }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
    <path d={PATHS[name]} />
  </svg>
)

export const Wordmark = () => <span className="wordmark">WikiWooWoo</span>
