import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { PlatformSupport } from '../platform-support';

describe('PlatformSupport', () => {
  it('states each platform and that nothing files moves', () => {
    render(<PlatformSupport />);
    for (const name of ['Sleeper', 'ESPN', 'Yahoo']) {
      expect(screen.getByText(name)).toBeInTheDocument();
    }
    expect(screen.getByText(/never files lineup, waiver or trade moves/i)).toBeInTheDocument();
    expect(screen.getByText(/Yahoo gives apps no write access/i)).toBeInTheDocument();
  });
});
