import PageContainer from '@/components/layout/page-container';
import { AccuracyDashboard } from '@/features/nfl/components/accuracy-dashboard';
import { FadeIn } from '@/lib/motion-primitives';
import { formatGap } from '@/lib/nfl/consensus';
import { liveCoverage } from '@/lib/nfl/live-coverage';
import modelMetrics from '@/features/nfl/config/model-metrics.json';

const LIVE = modelMetrics.live2026;
const LIVE_COV = liveCoverage(LIVE);
// Generated from the same JSON as the page body, so the share card can't go stale.
const LIVE_LINE =
  LIVE_COV.latestGradedWeek === null
    ? '2026 live: no week graded yet.'
    : `2026 live (graded weeks ${LIVE.weeks}, through week ${LIVE_COV.latestGradedWeek}): ` +
      `${LIVE.ourMae.toFixed(2)} MAE vs Sleeper ${LIVE.sleeperMae.toFixed(2)}, gap ${formatGap(LIVE.gap)}.`;

export const metadata = {
  title: 'Model vs. Consensus',
  description:
    `Our fantasy projections vs the Sleeper expert consensus: matched-pairs MAE by position across 2022-2024 (10,417 player-weeks, Half-PPR). 2022-24 backtest: ahead overall. ${LIVE_LINE}`,
  openGraph: {
    title: 'Model vs. Consensus | NFL Analytics',
    description:
      `Our fantasy projections benchmarked against the expert consensus — matched-pairs MAE by position (2022-2024). 2022-24 backtest: ahead overall. ${LIVE_LINE}`,
    url: 'https://frontend-jet-seven-33.vercel.app/dashboard/accuracy'
  },
  twitter: {
    card: 'summary_large_image' as const,
    title: 'Model vs. Consensus',
    description:
      'Our projections vs the expert consensus — matched-pairs MAE by position (2022-2024).'
  }
};

export default function AccuracyPage() {
  return (
    <PageContainer
      scrollable={false}
      pageTitle='Model vs. Consensus'
      pageDescription='Our projections benchmarked head-to-head against the expert consensus, graded weekly in-season'
    >
      <FadeIn>
        <AccuracyDashboard />
      </FadeIn>
    </PageContainer>
  );
}
