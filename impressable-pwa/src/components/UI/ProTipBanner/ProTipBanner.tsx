import { Lightbulb, X } from 'lucide-react';
import '../ComicKit.css';

export interface ProTipBannerProps { children: React.ReactNode; onDismiss?: () => void; }

export default function ProTipBanner({ children, onDismiss }: ProTipBannerProps) {
  return <aside className="pro-tip-banner"><Lightbulb className="pro-tip-banner__icon" />
    <div className="pro-tip-banner__content"><strong className="pro-tip-banner__label">Pro tip</strong><p className="pro-tip-banner__message">{children}</p></div>
    {onDismiss && <button type="button" className="pro-tip-banner__dismiss" onClick={onDismiss} aria-label="Dismiss pro tip"><X size={16} /></button>}
  </aside>;
}
