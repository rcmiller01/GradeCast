import { Crown } from 'lucide-react';
import '../ComicKit.css';

export interface PremiumUpsellCardProps { title?: string; description?: string; actionLabel?: string; onAction?: () => void; }

export default function PremiumUpsellCard({ title = 'Grade like a pro', description = 'Unlock premium grading and deeper evidence.', actionLabel = 'View Premium', onAction }: PremiumUpsellCardProps) {
  return <aside className="premium-upsell">
    <span className="premium-upsell__eyebrow"><Crown size={15} />Premium</span>
    <h3 className="premium-upsell__title">{title}</h3><p className="premium-upsell__description">{description}</p>
    <button type="button" className="premium-upsell__action" onClick={onAction}>{actionLabel}</button>
  </aside>;
}
