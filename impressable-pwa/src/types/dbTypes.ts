import { AnalyzeResponse } from './nodeTypes';

export interface AnalysisRecord {
  id: string;
  ownerId?: string; // Missing on legacy rows; those rows are quarantined.
  timestamp: number;
  imageThumbnail: string;
  result: AnalyzeResponse;
  source: 'single' | 'batch';
  filename: string | null;
}
