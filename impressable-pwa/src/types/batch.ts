import { AnalyzeResponse } from './nodeTypes';
import { RoiResult } from '../types/roi';

export type BatchStatus = 'pending' | 'processing' | 'complete' | 'error' | 'cancelled';

export interface BatchResult {
    id: string;
    file?: File;
    fileName: string;
    status: BatchStatus;
    thumbnailUrl?: string;
    result?: AnalyzeResponse;
    roi?: RoiResult;
    error?: string;
}
