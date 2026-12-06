import type { ReactNode } from 'react';
import { Check } from 'lucide-react';
import type { AccentLane } from '../Button/Button';
import { Button } from '../Button';
import { IconTile } from '../IconTile';
import '../ComicKit.css';

export interface NumberedCardProps { number: string; title: string; description: string; features: string[]; icon: ReactNode; actionLabel: string; onAction?: () => void; accentLane?: AccentLane; }

export default function NumberedCard({ number, title, description, features, icon, actionLabel, onAction, accentLane = 'teal' }: NumberedCardProps) {
  return <article className={`numbered-card accent-${accentLane}`}>
    <div className="numbered-card__top"><span className="numbered-card__number">{number}</span><IconTile icon={icon} accentLane={accentLane} /></div>
    <h3 className="numbered-card__title">{title}</h3>
    <p className="numbered-card__description">{description}</p>
    <ul className="numbered-card__features">{features.map(feature => <li key={feature} className="numbered-card__feature"><Check />{feature}</li>)}</ul>
    <Button className="numbered-card__action" accentLane={accentLane} fullWidth onClick={onAction}>{actionLabel}</Button>
  </article>;
}
