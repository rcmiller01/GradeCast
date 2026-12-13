import type { AuditFamily, SeverityBand } from '../types/audit';
import './PaperLossChoices.css';

interface Props {
  family: AuditFamily;
  choose: (family: AuditFamily, band?: SeverityBand) => void;
}

/** These change the classification on this box. A long intact tear stays a tear. */
export function PaperLossChoices({ family, choose }: Props) {
  if (family !== 'missing_piece' && family !== 'tear_chip') return null;
  return <div className="paper-loss-choices">
    {family === 'missing_piece' ? <>
      <button type="button" onClick={() => choose('tear_chip', 1)}>Chip up to 1/8 in</button>
      <button type="button" onClick={() => choose('tear_chip', 2)}>Chip over 1/8 in to 1/4 in</button>
    </> : <button type="button" onClick={() => choose('missing_piece')}>Paper missing over 1/4 in</button>}
  </div>;
}
