import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { useAccountCapabilities } from '../../hooks/useAccountCapabilities';

export function DealerRoute({children}: {children: ReactNode}) {
  const { dealerImport } = useAccountCapabilities();
  return dealerImport ? <>{children}</> : <section className="workflow-page"><h1>Dealer workspace</h1>
    <p>This page needs a dealer-enabled account. Regular grading starts with live capture on your phone.</p>
    <Link to="/audit-queue">Back to audit queue</Link></section>;
}
