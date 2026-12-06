/**
 * Market Data API Client
 * 
 * Fetches historical pricing data from eBay and other sources.
 */

import type { MarketHistory, MarketStats, MarketDataFilters, MarketStatsRequest } from '../types/marketData';

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:5031';

/**
 * Fetch market history for a comic issue
 */
export async function fetchMarketHistory(filters: MarketDataFilters): Promise<MarketHistory | null> {
  const params = new URLSearchParams();
  
  if (filters.issue_key) params.append('issue_key', filters.issue_key);
  if (filters.grade) params.append('grade', filters.grade);
  if (filters.source) params.append('source', filters.source);
  if (filters.limit) params.append('limit', filters.limit.toString());
  
  const url = `${API_BASE_URL}/market-data/history?${params.toString()}`;
  
  try {
    const response = await fetch(url);
    
    if (!response.ok) {
      console.warn(`Market data API error: ${response.status} ${response.statusText}`);
      return null;
    }
    
    const data = await response.json();
    return data as MarketHistory;
  } catch (error) {
    console.warn('Market data API network error:', error);
    return null;
  }
}

/**
 * Fetch market statistics for a specific issue and grade
 */
export async function fetchMarketStats(request: MarketStatsRequest): Promise<MarketStats | null> {
  const params = new URLSearchParams({
    issue_key: request.issue_key,
    grade: request.grade,
  });
  
  if (request.days) {
    params.append('days', request.days.toString());
  }
  
  const url = `${API_BASE_URL}/market-data/stats?${params.toString()}`;
  
  try {
    const response = await fetch(url);
    
    if (!response.ok) {
      console.warn(`Market stats API error: ${response.status} ${response.statusText}`);
      return null;
    }
    
    const data = await response.json();
    return data as MarketStats;
  } catch (error) {
    console.warn('Market stats API network error:', error);
    return null;
  }
}

/**
 * Format price for display
 */
export function formatPrice(price: number, currency: string = 'USD'): string {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: currency,
  }).format(price);
}

/**
 * Format date for display
 */
export function formatDate(dateString: string | null): string {
  if (!dateString) return 'Unknown';
  
  try {
    const date = new Date(dateString);
    return date.toLocaleDateString('en-US', {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
    });
  } catch {
    return 'Invalid date';
  }
}
