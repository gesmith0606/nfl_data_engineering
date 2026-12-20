'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { Icons } from '@/components/icons';
import { MOBILE_TABS } from '@/components/layout/nav-items';
import { cn } from '@/lib/utils';

/**
 * Mobile bottom tab bar — app shell at phone widths, hidden at md+.
 * Trial IA: Home · My Team · Waivers · Players · Advisor. Scores, research
 * and every other dashboard route are reached from the top-bar Menu button
 * (BroadcastNav) and the Home hub.
 */

export function MobileTabbar() {
  const pathname = usePathname();

  return (
    <nav className='wc-tabbar' aria-label='Primary mobile navigation'>
      {MOBILE_TABS.map((tab) => {
        const exact = 'exact' in tab && tab.exact;
        const active = exact ? pathname === tab.href : pathname.startsWith(tab.href);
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
