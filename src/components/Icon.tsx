import type { SVGProps } from 'react'

export type IconName = 'arrow' | 'back' | 'forward' | 'reload' | 'shield' | 'home' | 'history' | 'bookmark' | 'settings' | 'plus' | 'close' | 'more' | 'play' | 'lock' | 'keyboard' | 'volume' | 'mute' | 'chevron' | 'search' | 'tabs' | 'user' | 'private' | 'check' | 'info' | 'pause' | 'wifi' | 'edit' | 'trash' | 'stop' | 'maximize' | 'minimize'

const paths: Record<IconName, string> = {
  arrow: 'M5 12h14m-6-6 6 6-6 6',
  back: 'M15 5 8 12l7 7',
  forward: 'm9 5 7 7-7 7',
  reload: 'M20 11a8 8 0 0 0-14.8-4L3 10m0-5v5h5M4 13a8 8 0 0 0 14.8 4L21 14m0 5v-5h-5',
  shield: 'm12 3 7 3v5c0 4.4-2.8 8.1-7 10-4.2-1.9-7-5.6-7-10V6l7-3Zm-3 9 2 2 4-4',
  home: 'm4 11 8-7 8 7v8H4v-8Zm5 8v-5h6v5',
  history: 'M4 12a8 8 0 1 0 2.3-5.7L4 8.5M4 4v4.5h4.5M12 8v4l2.8 1.7',
  bookmark: 'M6 4h12v16l-6-3-6 3V4Z',
  settings: 'M12 15.2a3.2 3.2 0 1 0 0-6.4 3.2 3.2 0 0 0 0 6.4ZM19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1-1.8 1.8-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5v.1h-2.5v-.1a1.7 1.7 0 0 0-1-1.5 1.7 1.7 0 0 0-1.9.3l-.1.1-1.8-1.8.1-.1A1.7 1.7 0 0 0 8 15a1.7 1.7 0 0 0-1.5-1H6v-2.5h.1A1.7 1.7 0 0 0 8 10a1.7 1.7 0 0 0-.3-1.9l-.1-.1 1.8-1.8.1.1a1.7 1.7 0 0 0 1.9.3 1.7 1.7 0 0 0 1-1.5V5h2.5v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.9-.3l.1-.1 1.8 1.8-.1.1a1.7 1.7 0 0 0-.3 1.9 1.7 1.7 0 0 0 1.5 1h.1V14h-.1a1.7 1.7 0 0 0-1.4 1Z',
  plus: 'M12 5v14M5 12h14',
  close: 'm6 6 12 12M18 6 6 18',
  more: 'M5 12h.01M12 12h.01M19 12h.01',
  play: 'm9 6 9 6-9 6V6Z',
  lock: 'M7 11V8a5 5 0 0 1 10 0v3m-11 0h12v9H6v-9Z',
  keyboard: 'M4 6h16v12H4zM7 10h.01M10 10h.01M13 10h.01M16 10h.01M7 14h6M16 14h.01',
  volume: 'M4 10h3l4-3v10l-4-3H4v-4Zm11-1a4 4 0 0 1 0 6m2-8a7 7 0 0 1 0 10',
  mute: 'M4 10h3l4-3v10l-4-3H4v-4Zm11 0 4 4m0-4-4 4',
  chevron: 'm7 10 5 5 5-5',
  search: 'm20 20-4.2-4.2M17 10.5a6.5 6.5 0 1 1-13 0 6.5 6.5 0 0 1 13 0Z',
  tabs: 'M5 5h12v12H5zM8 8h12v12H8z',
  user: 'M20 21a8 8 0 0 0-16 0M12 13a4 4 0 1 0 0-8 4 4 0 0 0 0 8Z',
  private: 'M5 11V8a7 7 0 0 1 14 0v3m-16 0h18v10H3V11Z',
  check: 'm5 12 4 4L19 6',
  info: 'M12 16v-4M12 8h.01M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z',
  pause: 'M8 5v14M16 5v14',
  wifi: 'M3 8a14 14 0 0 1 18 0M6 12a9 9 0 0 1 12 0M9 16a4 4 0 0 1 6 0M12 20h.01',
  edit: 'm4 20 4.5-1 10.8-10.8a2.1 2.1 0 0 0-3-3L5.5 16 4 20Z',
  trash: 'M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3',
  stop: 'M6 6h12v12H6z',
  maximize: 'M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5',
  minimize: 'M4 9h5V4m11 5h-5V4M4 15h5v5m11-5h-5v5',
}

export function Icon({ name, size = 18, ...props }: { name: IconName; size?: number } & SVGProps<SVGSVGElement>) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" {...props}><path d={paths[name]} /></svg>
}
