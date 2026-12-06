/**
 * Market Data Types
 * 
 * Types for historical pricing data from eBay and other sources.
 */

export interface MarketDataPoint {
  source: string;
  source_id: string;
  title: string;
  issue_key: string | null;
  grade: string | null;
  price: number;
  currency: string;
  date_sold: string | null;  // ISO date string
  url: string | null;
  recorded_at: string | null;  // ISO date string
}

export interface MarketHistory {
  count: number;
  sales: MarketDataPoint[];
}

export interface MarketStats {
  issue_key: string;
  grade: string;
  days_analyzed: number;
  sale_count: number;
  average_price: number | null;
  min_price: number | null;
  max_price: number | null;
  median_price: number | null;
  latest_sale: {
    price: number;
    date_sold: string;
    source: string;
    url: string | null;
  } | null;
}

export interface MarketDataFilters {
  issue_key?: string;
  grade?: string;
  source?: string;
  limit?: number;
}

export interface MarketStatsRequest {
  issue_key: string;
  grade: string;
  days?: number;
}
