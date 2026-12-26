/**
 * Single source of truth for dashboard navigation (top nav, phone menu and the
 * phone tab bar), so a route cannot be added to one and forgotten in another.
 */

/** The dedicated waiver review page (the phone Waivers tab points here). */
export const WAIVERS_HREF = '/dashboard/waivers';

/** Whether a nav link is the current page. ``/dashboard`` matches only itself. */
export function isActiveLink(pathname: string, href: string): boolean {
  return href === '/dashboard' ? pathname === href : pathname.startsWith(href);
}

export const PRIMARY = [
  { label: 'Pulse', href: '/dashboard' },
  { label: 'News', href: '/dashboard/news' },
  { label: 'Rankings', href: '/dashboard/rankings' },
  { label: 'ADP', href: '/dashboard/adp' },
  { label: 'Scores', href: '/dashboard/predictions' },
  { label: 'Matchups', href: '/dashboard/matchups' },
  { label: 'My League', href: '/dashboard/leagues' },
  { label: 'Draft Room', href: '/dashboard/draft' }
] as const;

export const MORE = [
  { label: 'Projections', href: '/dashboard/projections' },
  { label: 'Players', href: '/dashboard/players' },
  { label: 'Lineups', href: '/dashboard/lineups' },
  { label: 'Game Results', href: '/dashboard/games' },
  { label: 'Model Accuracy', href: '/dashboard/accuracy' },
  { label: 'AI Advisor', href: '/dashboard/advisor' },
  { label: 'Trade Analyzer', href: '/dashboard/trade' },
  { label: 'Start/Sit', href: '/dashboard/start-sit' },
  { label: 'Player Value', href: '/dashboard/value' },
  { label: 'Matchup Grid', href: '/dashboard/sos' },
  { label: 'Injuries & Depth', href: '/dashboard/injuries' },
  { label: 'Dynasty & Rookies', href: '/dashboard/dynasty' },
  { label: 'Weekly Report', href: '/dashboard/report' }
] as const;

/** Every dashboard route reachable from the phone menu (top-bar Menu button). */
export const ALL_DASHBOARD_LINKS = [...PRIMARY, ...MORE] as const;

/** Phone bottom tab bar (trial): Home · My Team · Waivers · Players · Advisor. */
export const MOBILE_TABS = [
  { href: '/dashboard', label: 'Home', icon: 'dashboard', exact: true },
  { href: '/dashboard/leagues', label: 'My Team', icon: 'teams' },
  { href: WAIVERS_HREF, label: 'Waivers', icon: 'kanban' },
  { href: '/dashboard/players', label: 'Players', icon: 'user' },
  { href: '/dashboard/advisor', label: 'Advisor', icon: 'chat' }
] as const;
