import PageContainer from '@/components/layout/page-container';
import { EspnImportCard } from '@/features/nfl/components/espn-import-card';
import { YahooConnectCard } from '@/features/nfl/components/yahoo-connect-card';
import { PlatformSupport } from '@/features/nfl/components/platform-support';
import { SleeperLeagueView } from '@/features/nfl/components/sleeper-league-view';
import { FadeIn } from '@/lib/motion-primitives';

export const metadata = {
  title: 'Your Leagues',
  description:
    'See what Sleeper, ESPN and Yahoo support, then connect a league to import rosters and get advice under your scoring.'
};

export default function LeaguesPage() {
  return (
    <PageContainer
      scrollable={true}
      stickyHeader={false}
      pageTitle='Your Leagues'
      pageDescription='Connect a Sleeper, ESPN or Yahoo league for roster + advisor context.'
    >
      <FadeIn className='space-y-4'>
        <PlatformSupport />
        <SleeperLeagueView />
        <EspnImportCard />
        <YahooConnectCard />
      </FadeIn>
    </PageContainer>
  );
}
