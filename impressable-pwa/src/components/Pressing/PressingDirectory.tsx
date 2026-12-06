/**
 * Pressing Service Directory Component
 * 
 * Displays vetted pressing services for trust + lead routing.
 * Phase 2.5: Not a marketplace, just information and links.
 */

import { useState, useMemo } from 'react';
import type { PressingService, PressingServiceFilter } from '../../types/pressing';
import { filterPressingServices } from '../../types/pressing';
import { PRESSING_SERVICES, getServicesByPrice, getServicesByTurnaround } from '../../data/pressingServices';
import './PressingDirectory.css';

type SortOption = 'price' | 'turnaround' | 'reputation';

export function PressingDirectory() {
  const [sortBy, setSortBy] = useState<SortOption>('price');
  const [filters, setFilters] = useState<PressingServiceFilter>({});
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const sortedServices = useMemo(() => {
    let services: PressingService[];
    
    switch (sortBy) {
      case 'price':
        services = getServicesByPrice();
        break;
      case 'turnaround':
        services = getServicesByTurnaround();
        break;
      case 'reputation':
        services = [...PRESSING_SERVICES].sort((a, b) => {
          const order = { excellent: 0, good: 1, new: 2 };
          return order[a.reputation] - order[b.reputation];
        });
        break;
      default:
        services = PRESSING_SERVICES;
    }
    
    return filterPressingServices(services, filters);
  }, [sortBy, filters]);

  const toggleExpanded = (id: string) => {
    setExpandedId(expandedId === id ? null : id);
  };

  return (
    <div className="pressing-directory">
      <div className="pressing-directory-header">
        <h2>Pressing Service Directory</h2>
        <p className="pressing-directory-subtitle">
          Vetted pressing services to help improve your comics' grades.
          <span className="pressing-directory-disclaimer">
            {' '}All services independently vetted — we do not receive commissions.
          </span>
        </p>
      </div>

      <div className="pressing-directory-controls">
        <div className="pressing-sort">
          <label>Sort by:</label>
          <select 
            value={sortBy} 
            onChange={(e) => setSortBy(e.target.value as SortOption)}
          >
            <option value="price">Price (Low to High)</option>
            <option value="turnaround">Turnaround (Fastest)</option>
            <option value="reputation">Reputation</option>
          </select>
        </div>

        <div className="pressing-filters">
          <label className="pressing-filter-checkbox">
            <input
              type="checkbox"
              checked={filters.acceptsSlabCrack || false}
              onChange={(e) => setFilters({ ...filters, acceptsSlabCrack: e.target.checked || undefined })}
            />
            Accepts slab crack
          </label>
          <label className="pressing-filter-checkbox">
            <input
              type="checkbox"
              checked={filters.shipsInternational || false}
              onChange={(e) => setFilters({ ...filters, shipsInternational: e.target.checked || undefined })}
            />
            Ships international
          </label>
          <label className="pressing-filter-checkbox">
            <input
              type="checkbox"
              checked={filters.requiresRush || false}
              onChange={(e) => setFilters({ ...filters, requiresRush: e.target.checked || undefined })}
            />
            Rush available
          </label>
        </div>
      </div>

      <div className="pressing-service-list">
        {sortedServices.length === 0 ? (
          <div className="pressing-no-results">
            No services match your filters. Try adjusting your criteria.
          </div>
        ) : (
          sortedServices.map((service) => (
            <PressingServiceCard
              key={service.id}
              service={service}
              expanded={expandedId === service.id}
              onToggle={() => toggleExpanded(service.id)}
            />
          ))
        )}
      </div>

      <div className="pressing-directory-footer">
        <p>
          <strong>Note:</strong> Pricing and turnaround times are estimates and may vary.
          Always confirm details directly with the service before submitting.
        </p>
        <p className="pressing-directory-cta">
          Are you a pressing service? <a href="mailto:partners@longbox.tech">Contact us</a> to be listed.
        </p>
      </div>
    </div>
  );
}

interface PressingServiceCardProps {
  service: PressingService;
  expanded: boolean;
  onToggle: () => void;
}

function PressingServiceCard({ service, expanded, onToggle }: PressingServiceCardProps) {
  const reputationBadge = {
    excellent: { label: 'Excellent', className: 'reputation-excellent' },
    good: { label: 'Good', className: 'reputation-good' },
    new: { label: 'New', className: 'reputation-new' },
  }[service.reputation];

  return (
    <div className={`pressing-service-card ${expanded ? 'expanded' : ''}`}>
      <div className="pressing-service-summary" onClick={onToggle}>
        <div className="pressing-service-main">
          <div className="pressing-service-name-row">
            <h3>{service.name}</h3>
            {service.vetted && (
              <span className="pressing-vetted-badge" title={`Vetted on ${service.vettedDate}`}>
                ✓ Vetted
              </span>
            )}
            <span className={`pressing-reputation-badge ${reputationBadge.className}`}>
              {reputationBadge.label}
            </span>
          </div>
          <p className="pressing-service-description">{service.description}</p>
        </div>
        
        <div className="pressing-service-quick-info">
          <div className="pressing-info-item">
            <span className="pressing-info-label">From</span>
            <span className="pressing-info-value">${service.pricing.standard}</span>
          </div>
          <div className="pressing-info-item">
            <span className="pressing-info-label">Turnaround</span>
            <span className="pressing-info-value">
              {service.turnaround.standard.min}-{service.turnaround.standard.max} days
            </span>
          </div>
          <div className="pressing-expand-icon">
            {expanded ? '▲' : '▼'}
          </div>
        </div>
      </div>

      {expanded && (
        <div className="pressing-service-details">
          <div className="pressing-details-grid">
            <div className="pressing-detail-section">
              <h4>Pricing</h4>
              <ul>
                <li>Standard: <strong>${service.pricing.standard}</strong></li>
                {service.pricing.rush && <li>Rush: <strong>${service.pricing.rush}</strong></li>}
                {service.pricing.cleaning && <li>Cleaning: <strong>+${service.pricing.cleaning}</strong></li>}
                {service.pricing.notes && <li className="pressing-pricing-note">{service.pricing.notes}</li>}
              </ul>
            </div>

            <div className="pressing-detail-section">
              <h4>Turnaround</h4>
              <ul>
                <li>Standard: {service.turnaround.standard.min}-{service.turnaround.standard.max} business days</li>
                {service.turnaround.rush && (
                  <li>Rush: {service.turnaround.rush.min}-{service.turnaround.rush.max} business days</li>
                )}
              </ul>
            </div>

            <div className="pressing-detail-section">
              <h4>Services</h4>
              <ul>
                {service.services.map((s) => (
                  <li key={s}>{formatServiceType(s)}</li>
                ))}
              </ul>
            </div>

            <div className="pressing-detail-section">
              <h4>Options</h4>
              <ul>
                <li>{service.acceptsRaw ? '✓' : '✗'} Accepts raw books</li>
                <li>{service.acceptsSlabCrack ? '✓' : '✗'} Slab crack service</li>
                <li>{service.shipsInternational ? '✓' : '✗'} International shipping</li>
              </ul>
            </div>

            {service.specialties && service.specialties.length > 0 && (
              <div className="pressing-detail-section">
                <h4>Specialties</h4>
                <div className="pressing-tags">
                  {service.specialties.map((s) => (
                    <span key={s} className="pressing-tag">{s}</span>
                  ))}
                </div>
              </div>
            )}

            <div className="pressing-detail-section">
              <h4>Location</h4>
              <p>
                {service.location.city}
                {service.location.state && `, ${service.location.state}`}
                , {service.location.country}
              </p>
              {service.yearsInBusiness && (
                <p className="pressing-years">{service.yearsInBusiness}+ years in business</p>
              )}
            </div>
          </div>

          {service.warnings && service.warnings.length > 0 && (
            <div className="pressing-warnings">
              {service.warnings.map((w, i) => (
                <div key={i} className="pressing-warning">⚠️ {w}</div>
              ))}
            </div>
          )}

          <div className="pressing-service-actions">
            <a 
              href={service.website} 
              target="_blank" 
              rel="noopener noreferrer"
              className="pressing-visit-button"
            >
              Visit Website →
            </a>
            {service.contact.email && (
              <a href={`mailto:${service.contact.email}`} className="pressing-contact-link">
                Email
              </a>
            )}
            {service.contact.instagram && (
              <a 
                href={`https://instagram.com/${service.contact.instagram.replace('@', '')}`}
                target="_blank"
                rel="noopener noreferrer"
                className="pressing-contact-link"
              >
                Instagram
              </a>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function formatServiceType(type: string): string {
  const labels: Record<string, string> = {
    standard_dry_press: 'Standard Dry Press',
    cleaning: 'Cleaning',
    tear_seal: 'Tear Seal',
    spine_roll_correction: 'Spine Roll Correction',
    color_touch: 'Color Touch (Restoration)',
    full_restoration: 'Full Restoration',
  };
  return labels[type] || type;
}
