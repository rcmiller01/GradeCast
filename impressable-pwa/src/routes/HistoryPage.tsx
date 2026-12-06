import { useMemo, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { toast } from 'sonner';
import { useHistory } from '../hooks/useHistory';
import { HistorySearchCriteria, PaginationState } from '../types/history';
import { AccountUploads } from '../components/AccountUploads';
import { useAuth } from '../contexts/AuthContext';
import { SubTabPill, SubTabPillRow, EmptyState, DesignGradeBadge } from '../components/UI';
import '../styles/screen-restyle.css';

type SortField = 'timestamp' | 'current_grade' | 'potential_grade';   // no sort by profit: prices are off for the alpha (M2.8)
type SortDirection = 'asc' | 'desc';
type FilterType = 'all' | 'slab_candidate' | 'list_raw' | 'bulk_bin';

/**
 * History (alpha plan M2.6): every comic the signed-in account uploaded, from the server, then the
 * scans an older quick scan kept in this browser, if the account has any. Both are the account's own:
 * another person signing in on this browser sees neither.
 */
export function HistoryPage() {
  const { user } = useAuth();
  if (!user) {
    return <section className="cg-routes-historypage-2"><h1>History</h1>
      <p><Link to="/auth">Sign in to see your history</Link></p></section>;
  }
  return <><h1 className="cg-routes-historypage-title">History</h1><AccountUploads /><LocalScanHistory /></>;
}

function LocalScanHistory() {
  const navigate = useNavigate();
  const { scans, loading, deleteScan, clearHistory, unownedCount, claimLegacyHistory } = useHistory();
  const [sortField, setSortField] = useState<SortField>('timestamp');
  const [sortDirection, setSortDirection] = useState<SortDirection>('desc');
  const [filter, setFilter] = useState<FilterType>('all');

  const [searchCriteria, setSearchCriteria] = useState<HistorySearchCriteria>({});
  const [pagination, setPagination] = useState<PaginationState>({ page: 1, pageSize: 25, total: 0 });

  const handleSort = (field: SortField) => {
    if (sortField === field) {
      setSortDirection(prev => prev === 'asc' ? 'desc' : 'asc');
    } else {
      setSortField(field);
      setSortDirection('desc');
    }
  };

  const filteredAndSortedScans = useMemo(() => {
    let processed = [...scans];

    // Filter
    if (filter !== 'all') {
      processed = processed.filter(s => s.result.roi.recommendation === filter);
    }

    if (searchCriteria.filename) {
      const needle = searchCriteria.filename.toLowerCase();
      processed = processed.filter(s => (s.filename || '').toLowerCase().includes(needle));
    }

    if (searchCriteria.defectType) {
      const needle = searchCriteria.defectType.toLowerCase();
      processed = processed.filter(s =>
        s.result.defects.some(defect => defect.type.toLowerCase().includes(needle))
      );
    }

    if (searchCriteria.gradeMin !== undefined || searchCriteria.gradeMax !== undefined) {
      const min = searchCriteria.gradeMin ?? -Infinity;
      const max = searchCriteria.gradeMax ?? Infinity;
      processed = processed.filter(s => {
        const grade = Number.parseFloat(String(s.result.current_grade));
        if (Number.isNaN(grade)) return false;
        return grade >= min && grade <= max;
      });
    }

    if (searchCriteria.startDate || searchCriteria.endDate) {
      const start = searchCriteria.startDate ?? -Infinity;
      const end = searchCriteria.endDate ?? Infinity;
      processed = processed.filter(s => s.timestamp >= start && s.timestamp <= end);
    }

    // Sort
    processed.sort((a, b) => {
      let valA: number | string = 0;
      let valB: number | string = 0;

      if (sortField === 'timestamp') {
        valA = a.timestamp;
        valB = b.timestamp;
      } else if (sortField === 'current_grade') {
        valA = a.result.current_grade;
        valB = b.result.current_grade;
      } else if (sortField === 'potential_grade') {
        valA = a.result.potential_grade;
        valB = b.result.potential_grade;
      }

      if (valA < valB) return sortDirection === 'asc' ? -1 : 1;
      if (valA > valB) return sortDirection === 'asc' ? 1 : -1;
      return 0;
    });

    return processed;
  }, [scans, sortField, sortDirection, filter, searchCriteria]);

  const paginatedScans = useMemo(() => {
    const startIndex = (pagination.page - 1) * pagination.pageSize;
    return filteredAndSortedScans.slice(startIndex, startIndex + pagination.pageSize);
  }, [filteredAndSortedScans, pagination.page, pagination.pageSize]);

  const totalPages = Math.max(1, Math.ceil(filteredAndSortedScans.length / pagination.pageSize));

  // This list is from the older quick scan and exists for few accounts. With nothing in it, and
  // nothing left over from before accounts, the section is not drawn at all.
  if (loading || (scans.length === 0 && unownedCount === 0)) return null;

  return (
    <div className="cg-routes-historypage-2" >
      <div className="cg-routes-historypage-3" >
        <h2 className="cg-routes-historypage-4" >Browser scan history</h2>
        <p>Scans the older quick scan kept in this browser only. They are not on your other devices.</p>
        {scans.length > 0 && (
          <button
            onClick={() => {
              if (confirm('Are you sure you want to clear all history? This cannot be undone.')) {
                clearHistory();
              }
            }}
            className="cg-routes-historypage-5"
          >
            Clear All History
          </button>
        )}
      </div>

      {unownedCount > 0 && (
        <div role="status" className="cg-routes-historypage-legacy">
          <p>
            {unownedCount} saved {unownedCount === 1 ? 'item' : 'items'} on this browser came from before history was
            kept per account, so {unownedCount === 1 ? 'it is' : 'they are'} hidden. Add {unownedCount === 1 ? 'it' : 'them'} to
            your history only if {unownedCount === 1 ? 'it is' : 'they are'} yours.
          </p>
          <button
            onClick={() => {
              void claimLegacyHistory()
                .then(({ scans: n, batches }) => toast.success(`Added ${n} scans and ${batches} batch states to your history`))
                .catch(() => toast.error('Could not add the earlier history'));
            }}
            className="cg-routes-historypage-legacy-claim"
          >
            Add to my history
          </button>
        </div>
      )}

      <div className="cg-routes-historypage-6" >
        <SubTabPillRow>
          <SubTabPill active={filter === 'all'} onClick={() => setFilter('all')}>All</SubTabPill>
          <SubTabPill active={filter === 'slab_candidate'} onClick={() => setFilter('slab_candidate')}>Slab</SubTabPill>
          <SubTabPill active={filter === 'list_raw'} onClick={() => setFilter('list_raw')}>Raw</SubTabPill>
          <SubTabPill active={filter === 'bulk_bin'} onClick={() => setFilter('bulk_bin')}>Bulk</SubTabPill>
        </SubTabPillRow>

        <div className="cg-routes-historypage-8" >
          <input
            type="text"
            placeholder="Search filename"
            value={searchCriteria.filename || ''}
            onChange={(e) => {
              setSearchCriteria(prev => ({ ...prev, filename: e.target.value || undefined }));
              setPagination(prev => ({ ...prev, page: 1 }));
            }}
            className="cg-routes-historypage-9"
          />
          <input
            type="text"
            placeholder="Defect type"
            value={searchCriteria.defectType || ''}
            onChange={(e) => {
              setSearchCriteria(prev => ({ ...prev, defectType: e.target.value || undefined }));
              setPagination(prev => ({ ...prev, page: 1 }));
            }}
            className="cg-routes-historypage-10"
          />
          <input
            type="number"
            placeholder="Min grade"
            value={searchCriteria.gradeMin ?? ''}
            onChange={(e) => {
              const value = e.target.value === '' ? undefined : Number(e.target.value);
              setSearchCriteria(prev => ({ ...prev, gradeMin: value }));
              setPagination(prev => ({ ...prev, page: 1 }));
            }}
            className="cg-routes-historypage-11"
          />
          <input
            type="number"
            placeholder="Max grade"
            value={searchCriteria.gradeMax ?? ''}
            onChange={(e) => {
              const value = e.target.value === '' ? undefined : Number(e.target.value);
              setSearchCriteria(prev => ({ ...prev, gradeMax: value }));
              setPagination(prev => ({ ...prev, page: 1 }));
            }}
            className="cg-routes-historypage-12"
          />
          <input
            type="date"
            value={searchCriteria.startDate ? new Date(searchCriteria.startDate).toISOString().slice(0, 10) : ''}
            onChange={(e) => {
              const value = e.target.value ? new Date(e.target.value).getTime() : undefined;
              setSearchCriteria(prev => ({ ...prev, startDate: value }));
              setPagination(prev => ({ ...prev, page: 1 }));
            }}
            className="cg-routes-historypage-13"
          />
          <input
            type="date"
            value={searchCriteria.endDate ? new Date(searchCriteria.endDate).toISOString().slice(0, 10) : ''}
            onChange={(e) => {
              const value = e.target.value ? new Date(e.target.value).getTime() : undefined;
              setSearchCriteria(prev => ({ ...prev, endDate: value }));
              setPagination(prev => ({ ...prev, page: 1 }));
            }}
            className="cg-routes-historypage-14"
          />
        </div>

        <div className="cg-routes-historypage-15" >
          <span className="cg-routes-historypage-16" >Sort by:</span>
          <select
            value={sortField}
            onChange={(e) => handleSort(e.target.value as SortField)}
            className="cg-routes-historypage-17"
          >
            <option value="timestamp">Date</option>
            <option value="current_grade">Current Grade</option>
            <option value="potential_grade">Potential Grade</option>
          </select>
          <button
            onClick={() => setSortDirection(prev => prev === 'asc' ? 'desc' : 'asc')}
            className="cg-routes-historypage-18"
          >
            {sortDirection === 'asc' ? '↑' : '↓'}
          </button>
          <select
            value={pagination.pageSize}
            onChange={(e) => {
              const size = Number(e.target.value);
              setPagination(prev => ({ ...prev, pageSize: size, page: 1 }));
            }}
            className="cg-routes-historypage-19"
          >
            {[10, 25, 50].map(size => (
              <option key={size} value={size}>
                {size} / page
              </option>
            ))}
          </select>
        </div>
      </div>

      {scans.length === 0 ? (
        <EmptyState variant="history" title="No scans saved in this browser. Your audit trail will appear here." />
      ) : (
        <div className="cg-routes-historypage-20" >
          {paginatedScans.map((scan) => {
            const gradeNumber = Number.parseFloat(String(scan.result.current_grade));
            const blocked = Number.isNaN(gradeNumber);
            return (
            <div
              key={scan.id}
              className={`history-row${blocked ? ' history-row--blocked' : ''}`}
            >
              <div
                onClick={() => navigate(`/history/${scan.id}`)}
                style={{ display: 'contents', cursor: 'pointer' }}
              >
                {blocked ? (
                  <span className="history-row__thumb" aria-hidden="true" />
                ) : (
                  <img
                    src={scan.imageThumbnail}
                    alt="Scan thumbnail"
                    className="history-row__thumb"
                  />
                )}
                <div className="history-row__columns">
                  <div className="history-row__comic">
                    {scan.filename || `Scan ${scan.id}`}
                  </div>
                  <div className="history-row__meta">
                    <span>{new Date(scan.timestamp).toLocaleDateString()}</span>
                    <span>Scan</span>
                    <span
                      className={`history-row__status history-row__status--${blocked ? 'blocked' : 'completed'}`}
                    >
                      {blocked ? 'Blocked' : 'Completed'}
                    </span>
                  </div>
                </div>
                <div className="history-row__grade">
                  <DesignGradeBadge
                    grade={blocked ? null : gradeNumber}
                    source="ai"
                    size="small"
                  />
                  <span style={{ color: 'var(--text-secondary)', fontSize: '0.75rem' }}>
                    &rarr; {scan.result.potential_grade}
                  </span>
                </div>
              </div>
              <button
                onClick={(e) => {
                  e.stopPropagation();
                  if (confirm('Delete this scan?')) deleteScan(scan.id);
                }}
                className="cg-routes-historypage-34"
              >
                Delete
              </button>
            </div>
            );
          })}
        </div>
      )}

      {filteredAndSortedScans.length > 0 && (
        <div className="cg-routes-historypage-35" >
          <span className="cg-routes-historypage-36" >
            Showing {(pagination.page - 1) * pagination.pageSize + 1}-
            {Math.min(pagination.page * pagination.pageSize, filteredAndSortedScans.length)} of {filteredAndSortedScans.length}
          </span>
          <div className="cg-routes-historypage-37" >
            <button
              onClick={() => setPagination(prev => ({ ...prev, page: Math.max(1, prev.page - 1) }))}
              disabled={pagination.page === 1}
              className="cg-routes-historypage-38" style={{ backgroundColor: pagination.page === 1 ? 'var(--color-surface-2)' : 'var(--color-surface)', cursor: pagination.page === 1 ? 'not-allowed' : 'pointer' }}
            >
              Prev
            </button>
            <span className="cg-routes-historypage-39" >
              Page {pagination.page} of {totalPages}
            </span>
            <button
              onClick={() => setPagination(prev => ({ ...prev, page: Math.min(totalPages, prev.page + 1) }))}
              disabled={pagination.page >= totalPages}
              className="cg-routes-historypage-40" style={{ backgroundColor: pagination.page >= totalPages ? 'var(--color-surface-2)' : 'var(--color-surface)', cursor: pagination.page >= totalPages ? 'not-allowed' : 'pointer' }}
            >
              Next
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
