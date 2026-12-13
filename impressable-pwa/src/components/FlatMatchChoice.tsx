import type { AuditCase, AuditProposal, ViewMatch } from '../types/audit';
import { flatChoices, validMatch } from '../utils/viewMatch';
import { BAND_NAMES, whereOnCover } from '../utils/guidedAudit';

interface Props {
  cases: AuditCase[];
  angle: AuditCase;
  box: AuditProposal;
  onChange: (choice: ViewMatch | null) => void;
}

export function FlatMatchChoice({ cases, angle, box, onChange }: Props) {
  if (box.status !== 'accepted' || !angle.view.endsWith('_angled') || box.family === 'custom') return null;
  const { photo, boxes } = flatChoices(cases, angle, box);
  if (!photo || (!boxes.length && !box.viewMatch)) return null;
  const choice = box.viewMatch;
  const value = choice?.mode === 'same' ? 'same:' + choice.flatId : choice?.mode ?? 'auto';
  const selected = boxes.find(p => 'same:' + p.id === value);
  const [x, y, right, bottom] = selected?.bbox ?? [0, 0, 0, 0];
  const invalid = !validMatch(cases, angle, box);
  return <div className="audit-field guided-field">
    <label htmlFor="angle-flat-match">Match to the flat photo</label>
    <select id="angle-flat-match" value={value} onChange={event => {
      const picked = event.target.value;
      onChange(picked === 'auto' ? null : picked === 'distinct' ? { mode: 'distinct' }
        : { mode: 'same', flatId: picked.slice(5) });
    }}>
      {invalid && <option value={value} disabled>Review this match</option>}
      <option value="auto">Match automatically</option>
      <option value="distinct">Different damage · count separately</option>
      {boxes.map((p, i) => <option key={p.id} value={'same:' + p.id}>
        Same as {i + 1} · {whereOnCover(p.bbox)}{p.severityBand ? ' · ' + BAND_NAMES[p.severityBand - 1] : ''}
      </option>)}
    </select>
    {invalid && <p role="alert">The flat box changed or is already paired. Choose again.</p>}
    {selected && <div style={{ position: 'relative', maxWidth: 250, margin: '0 auto' }}>
      <img src={photo.imageUrl} alt="Selected flat box" style={{ display: 'block', width: '100%' }} />
      <span style={{ position: 'absolute', left: x/10 + '%', top: y/10 + '%', width: (right-x)/10 + '%',
        height: (bottom-y)/10 + '%', border: '2px solid #fced5c', boxShadow: '0 0 0 1px #24262a', boxSizing: 'border-box' }} />
    </div>}
    <p className="audit-field-hint">A matched pair counts once at the stronger severity. Both photos stay in the review.</p>
  </div>;
}
