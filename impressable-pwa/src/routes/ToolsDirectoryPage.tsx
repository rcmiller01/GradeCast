import { ArrowRight, Boxes, Calculator, ClipboardCheck, Clock3, FolderUp, PackageOpen, ShieldCheck, Sparkles, Tags } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { NumberedCard, ProTipBanner, SectionHeading } from '../components/UI';
import './ToolsDirectoryPage.css';
import { useAccountCapabilities } from '../hooks/useAccountCapabilities';

export function ToolsDirectoryPage() {
  const navigate = useNavigate();
  const { dealerImport } = useAccountCapabilities();
  return <div className="tools-directory">
    <SectionHeading as="h1" overline="Collector toolkit" title="Tools Directory" description="Purpose-built helpers for pricing, listing, and protecting every book in your collection." />
    <section className="tools-directory__hero comic-halftone">
      <div className="tools-directory__hero-copy">
        <span className="tools-directory__sticker"><Sparkles />Collector essentials</span>
        <h2>All the tools<br />collectors need</h2>
        <p>Move from raw book to informed decision with one connected toolkit.</p>
        <button type="button" onClick={() => navigate('/collection')}>Explore collection <ArrowRight /></button>
      </div>
    </section>
    <div className="tools-directory__grid">
      <NumberedCard number="01" title="ROI Calculator" description="Model the upside before you press, grade, or list." features={['Pressing and grading costs', 'Expected grade lift', 'Profit and ROI summary']} icon={<Calculator />} actionLabel="Calculate ROI" onAction={() => navigate('/roi')} />
      <NumberedCard number="02" title="Quick Listing" description="Turn comic details into a polished marketplace listing." features={['Structured condition notes', 'Key feature highlights', 'Copy-ready listing output']} icon={<Tags />} actionLabel="Build a listing" onAction={() => navigate('/listing')} accentLane="blue" />
      <NumberedCard number="03" title="Pressing Services" description="Compare trusted pressing options before you ship." features={['Service filters', 'Turnaround guidance', 'Reputation and pricing']} icon={<ShieldCheck />} actionLabel="Browse services" onAction={() => navigate('/pressing')} accentLane="purple" />
    </div>
    <div className="tools-directory__utility-grid">
      <section className="tools-directory__utility-panel"><h2>Popular tools</h2><nav><button type="button" onClick={() => navigate('/audit-queue')}><ClipboardCheck />Audit queue<ArrowRight /></button><button type="button" onClick={() => navigate('/collection/inventory')}><PackageOpen />Open inventory<ArrowRight /></button></nav></section>
      <section className="tools-directory__utility-panel"><h2>Continue working</h2><nav><button type="button" onClick={() => navigate('/history')}><Clock3 />Review history<ArrowRight /></button><button type="button" onClick={() => navigate('/pressing')}><ShieldCheck />Compare pressers<ArrowRight /></button></nav></section>
      {dealerImport && <section className="tools-directory__utility-panel"><h2>Dealer operations</h2><nav><button type="button" onClick={() => navigate('/batch')}><Boxes />Batch grading<ArrowRight /></button><button type="button" onClick={() => navigate('/bulk-import')}><FolderUp />Bulk &amp; folder import<ArrowRight /></button><button type="button" onClick={() => navigate('/audit')}><ClipboardCheck />Local imports workspace<ArrowRight /></button></nav></section>}
    </div>
    <ProTipBanner>Run the ROI calculator before choosing a pressing service so cost and likely grade lift stay connected.</ProTipBanner>
  </div>;
}
