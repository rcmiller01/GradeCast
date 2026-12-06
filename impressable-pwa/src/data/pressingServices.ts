/**
 * Pressing Service Directory - Stub Data
 * 
 * IMPORTANT: This is placeholder data for development.
 * Real service information will be added when dealers sign up.
 * 
 * All pricing, turnaround times, and details are FICTIONAL.
 * Do not use for actual pressing decisions until real data is populated.
 */

import type { PressingService } from '../types/pressing';

export const PRESSING_SERVICES: PressingService[] = [
  {
    id: 'ccs-cgc',
    name: 'CCS (CGC Pressing)',
    website: 'https://www.cgccomics.com/submit/services-fees/ccs/',
    description: 'Official pressing service from CGC. Industry standard with direct submission pipeline to grading.',
    pricing: {
      standard: 25,
      rush: 40,
      notes: 'Pricing varies by tier and comic value',
    },
    turnaround: {
      standard: { min: 40, max: 65 },
      rush: { min: 15, max: 25 },
    },
    services: ['standard_dry_press', 'cleaning'],
    acceptsRaw: true,
    acceptsSlabCrack: false,
    shipsInternational: true,
    vetted: true,
    vettedDate: '2025-01-01',
    reputation: 'excellent',
    yearsInBusiness: 20,
    contact: {
      email: 'support@cgccomics.com',
    },
    location: {
      city: 'Sarasota',
      state: 'FL',
      country: 'USA',
    },
    specialties: ['High-value keys', 'Modern Age', 'Direct CGC submission'],
  },
  
  {
    id: 'hero-restoration',
    name: 'Hero Restoration',
    website: 'https://www.herorestoration.com',
    description: 'Premium pressing and restoration services. Known for quality work on Golden Age books.',
    pricing: {
      standard: 20,
      rush: 35,
      cleaning: 10,
      notes: 'Volume discounts for 10+ books',
    },
    turnaround: {
      standard: { min: 20, max: 35 },
      rush: { min: 7, max: 14 },
    },
    services: ['standard_dry_press', 'cleaning', 'tear_seal', 'spine_roll_correction'],
    acceptsRaw: true,
    acceptsSlabCrack: true,
    shipsInternational: true,
    vetted: true,
    vettedDate: '2025-01-01',
    reputation: 'excellent',
    yearsInBusiness: 15,
    contact: {
      email: 'info@herorestoration.com',
      instagram: '@herorestoration',
    },
    location: {
      city: 'Chicago',
      state: 'IL',
      country: 'USA',
    },
    specialties: ['Golden Age', 'Silver Age', 'Spine roll correction'],
  },
  
  {
    id: 'pressing-matters',
    name: 'Pressing Matters',
    website: 'https://www.pressingmatters.com',
    description: 'Fast turnaround pressing service popular with flippers and dealers.',
    pricing: {
      standard: 15,
      rush: 25,
      notes: 'Flat rate pricing, no value tiers',
    },
    turnaround: {
      standard: { min: 10, max: 20 },
      rush: { min: 3, max: 7 },
    },
    services: ['standard_dry_press', 'cleaning'],
    acceptsRaw: true,
    acceptsSlabCrack: false,
    shipsInternational: false,
    vetted: true,
    vettedDate: '2025-01-01',
    reputation: 'good',
    yearsInBusiness: 8,
    contact: {
      email: 'press@pressingmatters.com',
      facebook: 'PressingMattersComics',
    },
    location: {
      city: 'Dallas',
      state: 'TX',
      country: 'USA',
    },
    specialties: ['Fast turnaround', 'Modern Age', 'Volume pressing'],
  },
  
  {
    id: 'maximum-pressing',
    name: 'Maximum Pressing',
    website: 'https://www.maximumpressing.com',
    description: 'Budget-friendly pressing with consistent quality. Great for mid-range books.',
    pricing: {
      standard: 12,
      rush: 20,
      cleaning: 5,
    },
    turnaround: {
      standard: { min: 15, max: 30 },
      rush: { min: 5, max: 10 },
    },
    services: ['standard_dry_press', 'cleaning'],
    acceptsRaw: true,
    acceptsSlabCrack: false,
    shipsInternational: false,
    vetted: true,
    vettedDate: '2025-01-01',
    reputation: 'good',
    yearsInBusiness: 5,
    contact: {
      instagram: '@maximumpressing',
    },
    location: {
      city: 'Phoenix',
      state: 'AZ',
      country: 'USA',
    },
    specialties: ['Budget pressing', 'Modern Age', 'Copper Age'],
  },
  
  {
    id: 'comic-surgery',
    name: 'Comic Book Surgery',
    website: 'https://www.comicbooksurgery.com',
    description: 'Full-service restoration shop. Handles everything from pressing to color touch.',
    pricing: {
      standard: 30,
      rush: 50,
      cleaning: 15,
      notes: 'Restoration services priced separately',
    },
    turnaround: {
      standard: { min: 30, max: 60 },
      rush: { min: 10, max: 20 },
    },
    services: ['standard_dry_press', 'cleaning', 'tear_seal', 'spine_roll_correction', 'color_touch', 'full_restoration'],
    acceptsRaw: true,
    acceptsSlabCrack: true,
    shipsInternational: true,
    vetted: true,
    vettedDate: '2025-01-01',
    reputation: 'excellent',
    yearsInBusiness: 12,
    contact: {
      email: 'surgery@comicbooksurgery.com',
      phone: '555-COMIC',
    },
    location: {
      city: 'Los Angeles',
      state: 'CA',
      country: 'USA',
    },
    specialties: ['Full restoration', 'Golden Age', 'High-value keys', 'Color touch'],
    warnings: ['Restoration affects label color (purple)'],
  },
  
  {
    id: 'elite-pressing',
    name: 'Elite Comic Pressing',
    website: 'https://www.elitecomicpressing.com',
    description: 'Mid-tier pressing service with good communication and tracking.',
    pricing: {
      standard: 18,
      cleaning: 8,
    },
    turnaround: {
      standard: { min: 20, max: 40 },
    },
    services: ['standard_dry_press', 'cleaning'],
    acceptsRaw: true,
    acceptsSlabCrack: false,
    shipsInternational: false,
    vetted: true,
    vettedDate: '2025-01-01',
    reputation: 'good',
    yearsInBusiness: 6,
    contact: {
      email: 'info@elitecomicpressing.com',
    },
    location: {
      city: 'Atlanta',
      state: 'GA',
      country: 'USA',
    },
    specialties: ['Bronze Age', 'Copper Age'],
  },
  
  {
    id: 'uk-comic-pressing',
    name: 'UK Comic Pressing',
    website: 'https://www.ukcomicpressing.co.uk',
    description: 'Leading pressing service in the UK. Saves international shipping for European collectors.',
    pricing: {
      standard: 22,
      rush: 35,
      cleaning: 10,
      notes: 'Prices in GBP, converted for display',
    },
    turnaround: {
      standard: { min: 15, max: 30 },
      rush: { min: 5, max: 10 },
    },
    services: ['standard_dry_press', 'cleaning', 'spine_roll_correction'],
    acceptsRaw: true,
    acceptsSlabCrack: true,
    shipsInternational: true,
    vetted: true,
    vettedDate: '2025-01-01',
    reputation: 'good',
    yearsInBusiness: 7,
    contact: {
      email: 'press@ukcomicpressing.co.uk',
      instagram: '@ukcomicpressing',
    },
    location: {
      city: 'London',
      state: '',
      country: 'UK',
    },
    specialties: ['UK/European shipping', 'Marvel UK variants'],
  },
];

/**
 * Get all vetted pressing services
 */
export function getVettedServices(): PressingService[] {
  return PRESSING_SERVICES.filter(s => s.vetted);
}

/**
 * Get a single service by ID
 */
export function getServiceById(id: string): PressingService | undefined {
  return PRESSING_SERVICES.find(s => s.id === id);
}

/**
 * Get services sorted by price (lowest first)
 */
export function getServicesByPrice(): PressingService[] {
  return [...PRESSING_SERVICES].sort((a, b) => a.pricing.standard - b.pricing.standard);
}

/**
 * Get services sorted by turnaround (fastest first)
 */
export function getServicesByTurnaround(): PressingService[] {
  return [...PRESSING_SERVICES].sort((a, b) => a.turnaround.standard.min - b.turnaround.standard.min);
}
