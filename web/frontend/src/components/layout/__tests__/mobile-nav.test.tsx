import { describe, it, expect, vi } from 'vitest';
import { existsSync, readdirSync, statSync } from 'node:fs';
import path from 'node:path';
import { render, screen } from '@testing-library/react';

vi.mock('next/navigation', () => ({ usePathname: () => '/dashboard' }));

import { MobileTabbar } from '../mobile-tabbar';
import {
  ALL_DASHBOARD_LINKS,
  isActiveLink,
  MOBILE_TABS,
  PRIMARY,
  WAIVERS_HREF
} from '../nav-items';
import MarketingHome from '@/app/page';

const APP = path.resolve(__dirname, '../../../app');

function routeExists(href: string) {
  return existsSync(path.join(APP, href, 'page.tsx'));
}

/** Every static dashboard route (dir with a page.tsx, no dynamic segments). */
function dashboardRoutes(dir = path.join(APP, 'dashboard'), prefix = '/dashboard'): string[] {
  const out: string[] = [];
  if (existsSync(path.join(dir, 'page.tsx'))) out.push(prefix);
  for (const name of readdirSync(dir)) {
    const full = path.join(dir, name);
    if (statSync(full).isDirectory() && !/^[[(]/.test(name) && name !== '__tests__') {
      out.push(...dashboardRoutes(full, `${prefix}/${name}`));
    }
  }
  return out;
}

describe('mobile tab bar', () => {
  it('renders the five trial tabs in order, each a link to a real route', () => {
    render(<MobileTabbar />);
    const nav = screen.getByRole('navigation', { name: /mobile/i });
    const links = Array.from(nav.querySelectorAll('a'));
    expect(links.map((a) => a.textContent)).toEqual([
      'Home',
      'My Team',
      'Waivers',
      'Players',
      'Advisor'
    ]);
    for (const a of links) {
      expect(routeExists(a.getAttribute('href')!)).toBe(true);
    }
  });

  it('marks Home current on /dashboard and offers 44px-high targets', () => {
    render(<MobileTabbar />);
    expect(screen.getByRole('link', { name: 'Home' })).toHaveAttribute('aria-current', 'page');
    for (const a of screen.getAllByRole('link')) expect(a.className).toContain('min-h-[44px]');
  });

  it('points Waivers at one constant', () => {
    expect(MOBILE_TABS.find((t) => t.label === 'Waivers')!.href).toBe(WAIVERS_HREF);
    expect(routeExists(WAIVERS_HREF)).toBe(true);
  });

  it('keeps every dashboard route reachable (tabs + phone Menu)', () => {
    const reachable = new Set<string>([
      ...MOBILE_TABS.map((t) => t.href),
      ...ALL_DASHBOARD_LINKS.map((l) => l.href)
    ]);
    const missing = dashboardRoutes().filter((r) => !reachable.has(r));
    expect(missing).toEqual([]);
  });
});

describe('NFL Pulse in the navigation', () => {
  it('leads the primary links and is current only on the dashboard itself', () => {
    expect(PRIMARY[0]).toEqual({ label: 'Pulse', href: '/dashboard' });
    expect(isActiveLink('/dashboard', '/dashboard')).toBe(true);
    expect(isActiveLink('/dashboard/news', '/dashboard')).toBe(false);
    expect(isActiveLink('/dashboard/players/00-1', '/dashboard/players')).toBe(true);
  });

  it('is linked from the marketing home', () => {
    render(<MarketingHome />);
    expect(screen.getByRole('link', { name: 'Pulse' })).toHaveAttribute('href', '/dashboard');
  });
});

describe('marketing home actions', () => {
  it('has Connect league and Explore projections above the example', () => {
    render(<MarketingHome />);
    expect(screen.getByRole('link', { name: 'Connect league' })).toHaveAttribute(
      'href',
      '/dashboard/leagues'
    );
    expect(screen.getByRole('link', { name: 'Explore projections' })).toHaveAttribute(
      'href',
      '/dashboard/projections'
    );
    expect(screen.getByText(/EXAMPLE · NOT A LIVE PICK/)).toBeInTheDocument();
  });

  it('keeps the loss receipts', () => {
    render(<MarketingHome />);
    expect(screen.getAllByText(/behind/i).length).toBeGreaterThan(0);
  });
});
