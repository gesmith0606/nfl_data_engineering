'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { Icons } from '@/components/icons';
import { MOBILE_TABS, WAIVERS_HREF } from '@/components/layout/nav-items';
import { cn } from '@/lib/utils';

/**
 * Mobile bottom tab bar — app shell at phone widths, hidden at md+.
 * Trial IA: Home · My Team · Waivers · Players · Advisor. Scores, research
 * and every other dashboard route are reached from the top-bar Menu button
 * (BroadcastNav) and the Home hub. Waivers share a destination with My Team
 * until /dashboard/waivers ships (see WAIVERS_HREF); only My Team highlights
 * then, so two tabs never light up at once.
 */

export function MobileTabbar() {
  const pathname = usePathname();

  return (
    <nav className='wc-tabbar' aria-label='Primary mobile navigation'>
      {MOBILE_TABS.map((tab) => {
        const exact = 'exact' in tab && tab.exact;
        const sharedWithMyTeam = tab.label === 'Waivers' && WAIVERS_HREF === '/dashboard/leagues';
        const active =
          !sharedWithMyTeam && (exact ? pathname === tab.href : pathname.startsWith(tab.href));
        const Icon = Icons[tab.icon];
        return (
          <Link
            key={tab.label}
            href={tab.href}
            className={cn('wc-tab min-h-[44px] min-w-0', active && 'active')}
            aria-current={active ? 'page' : undefined}
          >
            <Icon className='h-[18px] w-[18px]' />
            {tab.label}
          </Link>
        );
      })}
    </nav>
  );
}
