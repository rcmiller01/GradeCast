// Export from Settings (alpha plan M2.9). The file is the server's whole export of the account's
// collection (alpha M2.4), the same one the collection list offers.
import { useState } from 'react';
import { collectionApi } from '../../api/collectionApi';
import { downloadBlob } from '../../utils/download';

export function ExportCard() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function save(format: 'csv' | 'json') {
    setBusy(true); setError('');
    try {
      const file = await collectionApi.exportFile(format);
      downloadBlob(file.filename, file.blob);
    } catch {
      setError('The export could not be made. Check your connection and try again.');
    } finally {
      setBusy(false);
    }
  }
  return <section className="settings-card" aria-label="Export"><div className="settings-status">YOUR DATA</div><h2>Export your collection</h2>
    <p>A file with every comic in your collection and your wantlist: title, issue, grade, what you paid, where you keep it, your notes and your tags. Photos are not in it.</p>
    {error && <p role="alert">{error}</p>}
    <p>
      <button type="button" className="settings-button" disabled={busy} onClick={() => void save('csv')}>Export as CSV</button>{' '}
      <button type="button" className="settings-button" disabled={busy} onClick={() => void save('json')}>Export as JSON</button>
    </p>
    <p className="workflow-note">CSV opens in a spreadsheet. JSON is for moving your collection to another program.</p>
  </section>;
}
