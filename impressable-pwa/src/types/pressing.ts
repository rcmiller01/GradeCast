/**
 * Pressing Service Directory Types
 * 
 * Data model for vetted comic pressing services.
 * Phase 2.5: 5-10 services, trust + lead routing only (not a marketplace).
 */

export interface PressingService {
  id: string;
  name: string;
  website: string;
  description: string;
  
  // Pricing info
  pricing: {
    standard: number;      // Standard press price
    rush?: number;         // Rush service price (if offered)
    cleaning?: number;     // Cleaning add-on (if offered)
    notes?: string;        // e.g., "Volume discounts available"
  };
  
  // Turnaround times (in business days)
  turnaround: {
    standard: { min: number; max: number };
    rush?: { min: number; max: number };
  };
  
  // Service details
  services: PressingServiceType[];
  acceptsRaw: boolean;           // Accepts raw (unslabbed) books
  acceptsSlabCrack: boolean;     // Will crack slabs for pressing
  shipsInternational: boolean;
  
  // Trust signals
  vetted: boolean;               // Manually vetted by LongBox
  vettedDate?: string;           // ISO date when vetted
  reputation: 'excellent' | 'good' | 'new';
  yearsInBusiness?: number;
  
  // Contact
  contact: {
    email?: string;
    phone?: string;
    instagram?: string;
    facebook?: string;
  };
  
  // Location (for shipping estimates)
  location: {
    city: string;
    state: string;
    country: string;
  };
  
  // Notes
  specialties?: string[];        // e.g., ["Golden Age", "Magazine-size"]
  warnings?: string[];           // e.g., ["Long wait times reported"]
}

export type PressingServiceType = 
  | 'standard_dry_press'
  | 'cleaning'
  | 'tear_seal'
  | 'spine_roll_correction'
  | 'color_touch'              // Restoration, not pressing
  | 'full_restoration';

export interface PressingServiceFilter {
  maxPrice?: number;
  maxTurnaround?: number;
  requiresRush?: boolean;
  acceptsRaw?: boolean;
  acceptsSlabCrack?: boolean;
  shipsInternational?: boolean;
}

/**
 * Filter pressing services based on criteria
 */
export function filterPressingServices(
  services: PressingService[],
  filter: PressingServiceFilter
): PressingService[] {
  return services.filter(service => {
    if (filter.maxPrice && service.pricing.standard > filter.maxPrice) {
      return false;
    }
    if (filter.maxTurnaround && service.turnaround.standard.max > filter.maxTurnaround) {
      return false;
    }
    if (filter.requiresRush && !service.turnaround.rush) {
      return false;
    }
    if (filter.acceptsRaw && !service.acceptsRaw) {
      return false;
    }
    if (filter.acceptsSlabCrack && !service.acceptsSlabCrack) {
      return false;
    }
    if (filter.shipsInternational && !service.shipsInternational) {
      return false;
    }
    return true;
  });
}
