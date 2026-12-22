import React from 'react';
import { ScrollArea } from '@/components/ui/scroll-area';
import { Heading } from '../ui/heading';
import type { InfobarContent } from '@/components/ui/infobar';

function PageSkeleton() {
  return (
    <div className='flex flex-1 animate-pulse flex-col gap-[var(--gap-stack)] px-[var(--space-3)] py-[var(--space-4)] md:px-[var(--space-6)]'>
      <div className='flex items-center justify-between'>
        <div>
          <div className='bg-muted mb-[var(--space-2)] h-[var(--space-8)] w-48 rounded' />
          <div className='bg-muted h-[var(--space-4)] w-96 rounded' />
        </div>
      </div>
      <div className='bg-muted mt-[var(--space-6)] h-40 w-full rounded-lg' />
      <div className='bg-muted h-40 w-full rounded-lg' />
    </div>
  );
}

export default function PageContainer({
  children,
  scrollable = false,
  isLoading = false,
  access = true,
  accessFallback,
  pageTitle,
  pageDescription,
  infoContent,
  pageHeaderAction,
  stickyHeader = true
}: {
  children: React.ReactNode;
  scrollable?: boolean;
  isLoading?: boolean;
  access?: boolean;
  accessFallback?: React.ReactNode;
  pageTitle?: string;
  pageDescription?: string;
  infoContent?: InfobarContent;
  pageHeaderAction?: React.ReactNode;
  /** Opt out when page content has its own sticky top-0 bars (e.g. tab strips)
   *  in the same scroll container — two elements pinned at top-0 overlap. */
  stickyHeader?: boolean;
}) {
  if (!access) {
    return (
      <div className='flex flex-1 items-center justify-center px-[var(--space-3)] py-[var(--space-4)] md:px-[var(--space-6)]'>
        {accessFallback ?? (
          <div className='text-muted-foreground text-center text-[length:var(--fs-lg)] leading-[var(--lh-lg)]'>
            You do not have access to this page.
          </div>
        )}
      </div>
    );
  }

  const content = isLoading ? <PageSkeleton /> : children;

  const hasHeader = pageTitle || pageHeaderAction;

  const inner = (
    <div className='flex min-w-0 flex-1 flex-col px-[var(--space-3)] py-[var(--space-4)] md:px-[var(--space-6)]'>
      {hasHeader && (
        <div
          className={`bg-background ${stickyHeader ? 'sticky top-0 z-10' : ''} mb-[var(--gap-stack)] flex items-start justify-between gap-[var(--space-3)] pb-[var(--space-4)] md:gap-[var(--space-4)]`}
        >
          <div className='min-w-0 flex-1'>
            <Heading
              title={pageTitle ?? ''}
              description={pageDescription ?? ''}
              infoContent={infoContent}
            />
          </div>
          {pageHeaderAction && <div className='shrink-0'>{pageHeaderAction}</div>}
        </div>
      )}
      {content}
    </div>
  );

  if (scrollable) {
    // Radix wraps the content in a display:table div that grows to the widest
    // table, clipping the whole page on phones. As a block it stays at the
    // viewport width and wide tables scroll inside their own container.
    return (
      <ScrollArea className='h-[calc(100dvh-52px)] [&>[data-slot=scroll-area-viewport]>div]:block!'>
        {inner}
      </ScrollArea>
    );
  }

  return inner;
}
