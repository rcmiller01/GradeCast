import { useEffect, useState } from 'react';
import { authFetchJson } from '../api/apiClient';
interface Photo { asset_id: string; state: string; slot: string; capture_source?: string; captured_at?: string | null; selected_at?: string | null; uploaded_at?: string }
const sources: Record<string, string> = { web_photo_library: 'Selected in web browser', android_photo_library: 'Selected in Android app', ios_photo_library: 'Selected in iOS app', android_stock_camera_selected_photo: 'Stock-camera photo selected in Android app' };
const date = (value?: string | null) => value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString() : 'Unknown';
/** Provenance is supplementary: a failed metadata read never blocks the saved review. */
export function CapturePhotoProvenance({ submissionId }: { submissionId: string }) {
  const [photos, setPhotos] = useState<Photo[]>();
  useEffect(() => {
    let active = true; setPhotos(undefined);
    void authFetchJson<{ assets: Photo[] }>(`/capture-submissions/${encodeURIComponent(submissionId)}`, { cache: 'no-store' })
      .then(result => { if (active) setPhotos(result.assets.filter(asset => asset.state === 'current')); }).catch(() => {});
    return () => { active = false; };
  }, [submissionId]);
  return <aside className="capture-queue">
    <p>Estimated grade and defect assessment based on the visible evidence in the supplied photos. Older photos describe the condition shown then; a completed review does not establish when the photos were taken.</p>
    <details><summary>Photo sources and times</summary>{photos ? <ul>{photos.map(photo => <li key={photo.asset_id}><strong>{photo.slot.replace(/_/g, ' ')}</strong> — {sources[photo.capture_source ?? ''] ?? 'Source unknown'}<br />Reported capture time: {date(photo.captured_at)} · Selected: {date(photo.selected_at)} · Uploaded: {date(photo.uploaded_at)}</li>)}</ul> : <p>Photo source and time details are unavailable. Your saved review remains available.</p>}</details>
  </aside>;
}
