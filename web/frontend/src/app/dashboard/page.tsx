import PageContainer from '@/components/layout/page-container';
import { OverviewStatCards } from '@/features/nfl/components/stat-cards';
import { MAEByPositionChart } from '@/features/nfl/components/mae-chart';
import { WeeklyAccuracyChart } from '@/features/nfl/components/accuracy-chart';
import { ProofStrip, PhaseModule } from '@/features/nfl/components/home-modules';
import { ModelsPicks } from '@/features/nfl/components/models-picks';
import { NflPulse } from '@/features/nfl/components/nfl-pulse';
import { FadeIn } from '@/lib/motion-primitives';

export const metadata = {
  title: 'GIQ — NFL Pulse'
};

export default function Dashboard() {
  return (
    <PageContainer scrollable={false}>
      <FadeIn className='flex flex-1 flex-col gap-[var(--gap-stack)]'>
        {/* NFL Pulse (docs/GIQ_PRODUCT_ROADMAP.md): header, connected teams,
            top stories, most-added players and season leaders. */}
        <NflPulse />

        {/* Below the feed: research tiles, model performance and game picks
            stay one scroll away. */}
        <FadeIn delay={0.08} rise={6}>
          <PhaseModule />
        </FadeIn>

        {/* Proof strip — real model-vs-consensus credibility, links to the
            full track record. Broadcast stat-pill treatment. */}
        <FadeIn delay={0.12} rise={6}>
          <ProofStrip />
        </FadeIn>

        {/* Model's Picks — top edges from the latest predictions week. Self-
            collapses (offseason / backend down) so it never breaks the page,
            and renders its own skeleton while loading. */}
        <ModelsPicks />

        {/* At-a-glance model metrics — broadcast stat-pill cards. */}
        <OverviewStatCards />

        <div className='grid grid-cols-1 gap-[var(--gap-stack)] md:grid-cols-2'>
          {/* min-w-0: without it, CSS Grid's default auto min-width lets the
              recharts ResponsiveContainer's intrinsic/aspect-video sizing
              blow the track out to full content width instead of 50% —
              the chart still renders (axes + data) but gets pushed off
              screen to the right, reading as "no series" (2026-08-16
              click-through fix). */}
          <FadeIn delay={0.18} rise={6} className='min-w-0'>
            <MAEByPositionChart />
          </FadeIn>
          <FadeIn delay={0.24} rise={6} className='min-w-0'>
            <WeeklyAccuracyChart />
          </FadeIn>
        </div>
      </FadeIn>
    </PageContainer>
  );
}
