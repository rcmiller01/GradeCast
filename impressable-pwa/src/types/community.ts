export type PressOutcome = 'improved' | 'same' | 'worse' | 'unknown';

export interface CommunityResult {
    hashed_user_id: string;
    defect_type: string;
    before_grade: number;
    after_grade?: number;
    press_outcome: PressOutcome;
    timestamp: string; // ISO string
}

export interface CommunityStats {
    defect_type: string;
    sample_size: number;
    success_rate: number;
    avg_grade_improvement: number;
}

export interface CommunityServiceConfig {
    enabled: boolean;
    apiBaseUrl: string;
}
