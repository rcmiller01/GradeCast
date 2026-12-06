import { AnalysisRecord } from './dbTypes';

// Priority 2: Search
export interface HistorySearchCriteria {
    filename?: string;
    gradeMin?: number;
    gradeMax?: number;
    defectType?: string;
    startDate?: number;
    endDate?: number;
}

// Priority 2: Export
export interface HistoryExport {
    version: number;
    timestamp: number;
    records: AnalysisRecord[];
}

// Priority 2: Pagination
export interface PaginationState {
    page: number;
    pageSize: number;
    total: number;
}

// TODO: Implement exportHistoryToJson(records: AnalysisRecord[]): Promise<Blob>
// TODO: Implement importHistoryFromJson(file: File): Promise<void>
