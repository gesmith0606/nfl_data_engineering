import { BroadcastPanel } from '@/components/nfl/broadcast-panel';

/**
 * What each platform connection actually does, shown BEFORE the connect
 * forms. Every line is backed by code (see the file refs); change both
 * together.
 *  - Sleeper: web/api/routers/sleeper_user.py (username login, no password;
 *    leagues + rosters) and the My Week / Roster Report / Waiver Targets tabs
 *    in sleeper-league-view.tsx.
 *  - ESPN: web/api/routers/espn.py (POST /import — league settings, teams and
 *    rosters; cookies used for the one call, never stored).
 *  - Yahoo: web/api/routers/yahoo.py (OAuth, leagues, teams + rosters; routes
 *    are owner-only and disabled when the server has no API_KEY). Yahoo's API
 *    is read-only by vendor policy.
 *  - No platform: nothing on this site files lineup, waiver or trade moves.
 */
export const PLATFORM_SUPPORT = [
  {
    platform: 'Sleeper',
    connect: 'Enter your Sleeper username — no password.',
    does: 'Reads your leagues and rosters; re-scores projections to your league scoring; shows My Week, a roster report, waiver targets and draft prep.',
    limits: 'Read-only.'
  },
  {
    platform: 'ESPN',
    connect: 'Enter the league ID from your league URL. Private leagues also need your espn_s2 and SWID cookies.',
    does: 'One-time import of league settings, teams and rosters. Cookies are used for that single request and never stored.',
    limits: 'Read-only. No My Week, waiver targets or live sync from this page.'
  },
  {
    platform: 'Yahoo',
    connect: 'Authorize once through Yahoo. Available only when this deployment has Yahoo sync enabled.',
    does: 'Imports your Yahoo leagues, teams and rosters.',
    limits: 'Read-only: Yahoo gives apps no write access. No My Week or waiver targets from this page.'
  }
] as const;

export function PlatformSupport() {
  return (
    <BroadcastPanel className='space-y-3 p-4' aria-labelledby='platform-support-title'>
      <h2 id='platform-support-title' className='wc-display text-base tracking-[0.08em]'>
        What each platform supports
      </h2>
      <p className='text-sm text-muted-foreground'>
        GIQ reads your league and advises. It never files lineup, waiver or trade moves for
        you — you make them on your platform.
      </p>
      <dl className='grid gap-3 md:grid-cols-3'>
        {PLATFORM_SUPPORT.map((p) => (
          <div key={p.platform} className='space-y-1 text-sm'>
            <dt className='wc-display text-[15px] tracking-[0.08em] text-[var(--wc-yellow,#ffd84d)]'>
              {p.platform}
            </dt>
            <dd className='text-muted-foreground'>
              <span className='block'>{p.connect}</span>
              <span className='block'>{p.does}</span>
              <span className='block font-medium text-foreground'>{p.limits}</span>
            </dd>
          </div>
        ))}
      </dl>
    </BroadcastPanel>
  );
}
