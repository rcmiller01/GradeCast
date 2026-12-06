/**
 * Market Sales History Component
 * 
 * Displays recent eBay sales for a specific comic issue and grade.
 */

import { useState, useEffect } from 'react';
import { fetchMarketStats } from '../../api/marketData';
import type { MarketStats } from '../../types/marketData';
import './MarketSalesHistory.css';

interface MarketSalesHistoryProps {
  issueKey: string;
  grade: string;
  days?: number;
}

export function MarketSalesHistory({ issueKey, grade, days = 90 }: MarketSalesHistoryProps) {
  const [stats, setStats] = useState<MarketStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let mounted = true;

    async function loadStats() {
      setLoading(true);
      setError(null);

      try {
        const data = await fetchMarketStats({ issue_key: issueKey, grade, days });
        
        if (mounted) {
          if (data) {
            setStats(data);
          } else {
            setError('Unable to load market data');
          }
        }
      } catch {
        if (mounted) {
          setError('Failed to fetch market data');
        }
      } finally {
        if (mounted) {
          setLoading(false);
        }
      }
    }

    loadStats();

    return () => {
      mounted = false;
    };
  }, [issueKey, grade, days]);

  if (loading) {
    return (
      <div className="market-sales-loading">
        <div className="spinner"></div>
        <span>Loading market data...</span>
      </div>
    );
  }

  if (error || !stats) {
    return (
      <div className="market-sales-error">
        <span>⚠️ {error || 'No market data available'}</span>
      </div>
    );
  }

  if (stats.sale_count === 0) {
    return (
      <div className="market-sales-empty">
        <span>No recent sales found for this issue and grade.</span>
      </div>
    );
  }

  const formatPrice = (price: number) => `$${price.toFixed(2)}`;
  const formatDate = (dateStr: string) => {
    try {
      return new Date(dateStr).toLocaleDateString('en-US', {
        month: 'short',
        day: 'numeric',
        year: 'numeric'
      });
    } catch {
      return dateStr;
    }
  };

  return (
    <div className="market-sales-container">
      <div className="market-sales-header">
        <h3>Recent Sales ({stats.days_analyzed} days)</h3>
        <div className="sales-count">{stats.sale_count} sales</div>
      </div>

      <div className="market-stats-grid">
        <div className="stat-card">
          <div className="stat-label">Average</div>
          <div className="stat-value primary">
            {stats.average_price ? formatPrice(stats.average_price) : 'N/A'}
          </div>
        </div>

        <div className="stat-card">
          <div className="stat-label">Median</div>
          <div className="stat-value">
            {stats.median_price ? formatPrice(stats.median_price) : 'N/A'}
          </div>
        </div>

        <div className="stat-card">
          <div className="stat-label">Range</div>
          <div className="stat-value">
            {stats.min_price && stats.max_price
              ? `${formatPrice(stats.min_price)} - ${formatPrice(stats.max_price)}`
              : 'N/A'}
          </div>
        </div>
      </div>

      {stats.latest_sale && (
        <div className="latest-sale">
          <div className="latest-sale-header">Most Recent Sale</div>
          <div className="latest-sale-details">
            <div className="sale-price">{formatPrice(stats.latest_sale.price)}</div>
            <div className="sale-date">{formatDate(stats.latest_sale.date_sold)}</div>
            <div className="sale-source">{stats.latest_sale.source}</div>
            {stats.latest_sale.url && (
              <a 
                href={stats.latest_sale.url} 
                target="_blank" 
                rel="noopener noreferrer"
                className="sale-link"
              >
                View listing →
              </a>
            )}
          </div>
        </div>
      )}

      <div className="market-disclaimer">
        <small>
          Market data sourced from eBay sold listings. Prices may vary based on 
          condition variations, seller reputation, and market timing.
        </small>
      </div>
    </div>
  );
}
