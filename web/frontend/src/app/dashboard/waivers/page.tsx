import PageContainer from '@/components/layout/page-container';
import { WaiverReviewView } from '@/features/waivers/components/waiver-review-view';

export const metadata = {
  title: 'Waiver Review',
  description: 'Review this week’s waiver claims for a connected league. Review only: nothing is filed.'
};

export default function WaiversPage() {
  return (
    <PageContainer
      scrollable={false}
      pageTitle='Waiver Review'
      pageDescription='Claims, drops and budget for your connected league. Review only — nothing is filed.'
    >
      <WaiverReviewView />
    </PageContainer>
  );
}
