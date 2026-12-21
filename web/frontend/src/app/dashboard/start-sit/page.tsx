import PageContainer from '@/components/layout/page-container';
import { parsePlayerIds } from '@/lib/news/player-changes';
import { StartSitView } from '@/features/nfl/components/start-sit-view';

export const metadata = {
  title: 'Start/Sit',
  description:
    'Who should I start? Head-to-head weekly comparison: projections, floor/ceiling bands, opponent rank vs position, and injury status.'
};

export default async function StartSitPage({
  searchParams
}: {
  searchParams: Promise<{ players?: string | string[] }>;
}) {
  const { players } = await searchParams;
  return (
    <PageContainer
      scrollable={true}
      pageTitle='Start/Sit'
      pageDescription='Head-to-head weekly comparison with floor/ceiling bands and matchup context'
    >
      <StartSitView initialPlayerIds={parsePlayerIds(players)} />
    </PageContainer>
  );
}
