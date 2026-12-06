/**
 * Comic Identification Service
 * 
 * Combines OCR text recognition with comic database APIs to identify
 * comic books from cover images.
 * 
 * Identification Pipeline:
 * 1. OCR extraction from cover image (title, issue, publisher, date)
 *    - Google Cloud Vision (primary)
 *    - Azure Computer Vision (backup)
 *    - Ximilar (current default)
 *    - Tesseract (local fallback)
 * 2. Query comic databases for metadata via unified backend search:
 *    - GCD (Grand Comics Database - local PostgreSQL)
 *    - Metron API (comprehensive comic database)
 *    - Marvel API (official Marvel data)
 * 3. Cross-reference and score matches with deduplication
 * 
 * All API calls are proxied through the backend to protect API keys
 * and enable rate limiting, caching, and unified result merging.
 */

// ============================================================================
// Types
// ============================================================================

export interface ComicIdentification {
  title: string;
  issueNumber: string;
  publisher: string;
  year?: number;
  month?: number;
  variant?: string;
  volume?: number;
  confidence: number;
  source: IdentificationSource;
  fmv?: FairMarketValue;
  coverUrl?: string;
  metronId?: string;
  gcdId?: string;
  marvelId?: string;
}

export interface OCRResult {
  fullText: string;
  regions: OCRRegion[];
  confidence: number;
}

export interface OCRRegion {
  text: string;
  boundingBox: { x: number; y: number; width: number; height: number };
  confidence: number;
  type: 'title' | 'issue' | 'publisher' | 'date' | 'price' | 'barcode' | 'other';
}

export interface FairMarketValue {
  grade: number;
  value: number;
  currency: string;
  lastUpdated: Date;
  source: 'metron' | 'gcd' | 'marvel' | 'manual' | 'other';
  certificationNumber?: string;
}

export type IdentificationSource = 'ocr' | 'metron' | 'gcd' | 'marvel' | 'manual' | 'combined';

export interface IdentificationOptions {
  useOCR?: boolean;
  useMetron?: boolean;
  useGCD?: boolean;
  useMarvel?: boolean;
  useBackendProxy?: boolean; // Use backend for full identification pipeline
  certificationNumber?: string;
  minConfidence?: number;
}

// ============================================================================
// Known Publishers & Patterns
// ============================================================================

const KNOWN_PUBLISHERS = [
  { name: 'Marvel Comics', patterns: ['marvel', 'marvel comics'] },
  { name: 'DC Comics', patterns: ['dc', 'dc comics', 'detective comics'] },
  { name: 'Image Comics', patterns: ['image', 'image comics'] },
  { name: 'Dark Horse Comics', patterns: ['dark horse', 'dark horse comics'] },
  { name: 'IDW Publishing', patterns: ['idw', 'idw publishing'] },
  { name: 'Boom! Studios', patterns: ['boom', 'boom!', 'boom studios'] },
  { name: 'Dynamite Entertainment', patterns: ['dynamite'] },
  { name: 'Valiant Comics', patterns: ['valiant'] },
  { name: 'Archie Comics', patterns: ['archie'] },
  { name: 'Oni Press', patterns: ['oni', 'oni press'] },
];

const ISSUE_PATTERNS = [
  /(?:no\.?|number|issue|#)\s*(\d+)/i,
  /^\s*(\d{1,4})\s*$/,
  /vol(?:ume)?\.?\s*\d+\s*(?:no\.?|#)?\s*(\d+)/i,
];

const DATE_PATTERNS = [
  /(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*(\d{4})/i,
  /(\d{4})/,
  /©\s*(\d{4})/,
];

// ============================================================================
// OCR Service
// ============================================================================

/**
 * Extract text from comic cover image using browser-native or cloud OCR
 */
export async function extractTextFromImage(
  imageData: string | Blob,
  options: { provider?: 'browser' | 'cloud' } = {}
): Promise<OCRResult> {
  const { provider = 'browser' } = options;

  if (provider === 'browser') {
    return performBrowserOCR(imageData);
  } else {
    return performCloudOCR(imageData);
  }
}

/**
 * Browser-based OCR using canvas and pattern matching
 * Note: This is a simplified implementation - for production,
 * integrate with Tesseract.js or similar
 */
async function performBrowserOCR(imageData: string | Blob): Promise<OCRResult> {
  void imageData;
  // For now, return a placeholder - in production, use Tesseract.js
  // This would be replaced with actual OCR implementation
  console.log('Browser OCR not yet implemented - using placeholder');
  
  return {
    fullText: '',
    regions: [],
    confidence: 0,
  };
}

/**
 * Cloud-based OCR (Google Vision, AWS Textract, Azure Computer Vision)
 * Requires backend proxy to protect API keys
 */
async function performCloudOCR(imageData: string | Blob): Promise<OCRResult> {
  try {
    const formData = new FormData();
    
    if (typeof imageData === 'string') {
      // Convert base64 to blob
      const response = await fetch(imageData);
      const blob = await response.blob();
      formData.append('image', blob);
    } else {
      formData.append('image', imageData);
    }

    // Call backend OCR endpoint
    const response = await fetch('/api/comic-identification/ocr/extract', {
      method: 'POST',
      body: formData,
    });

    if (!response.ok) {
      throw new Error(`OCR request failed: ${response.statusText}`);
    }

    return await response.json();
  } catch (error) {
    console.error('Cloud OCR failed:', error);
    return {
      fullText: '',
      regions: [],
      confidence: 0,
    };
  }
}

// ============================================================================
// Text Parsing & Analysis
// ============================================================================

/**
 * Parse OCR text to extract comic metadata
 */
export function parseComicText(ocrResult: OCRResult): Partial<ComicIdentification> {
  const text = ocrResult.fullText;
  const lines = text.split('\n').map(l => l.trim()).filter(Boolean);

  const result: Partial<ComicIdentification> = {
    source: 'ocr',
    confidence: ocrResult.confidence,
  };

  // Extract publisher
  const publisher = detectPublisher(text);
  if (publisher) {
    result.publisher = publisher;
  }

  // Extract issue number
  const issueNumber = extractIssueNumber(text);
  if (issueNumber) {
    result.issueNumber = issueNumber;
  }

  // Extract year
  const year = extractYear(text);
  if (year) {
    result.year = year;
  }

  // Extract title (typically the largest/most prominent text)
  // This is simplified - in production, use text size/position from OCR regions
  const title = extractTitle(lines, result.publisher, result.issueNumber);
  if (title) {
    result.title = title;
  }

  // Check for variant indicators
  const variant = extractVariant(text);
  if (variant) {
    result.variant = variant;
  }

  return result;
}

function detectPublisher(text: string): string | undefined {
  const lowerText = text.toLowerCase();
  
  for (const publisher of KNOWN_PUBLISHERS) {
    if (publisher.patterns.some(pattern => lowerText.includes(pattern))) {
      return publisher.name;
    }
  }
  
  return undefined;
}

function extractIssueNumber(text: string): string | undefined {
  for (const pattern of ISSUE_PATTERNS) {
    const match = text.match(pattern);
    if (match && match[1]) {
      return match[1];
    }
  }
  return undefined;
}

function extractYear(text: string): number | undefined {
  for (const pattern of DATE_PATTERNS) {
    const match = text.match(pattern);
    if (match && match[1]) {
      const year = parseInt(match[1], 10);
      // Validate year is reasonable for comics (1930s to present)
      if (year >= 1930 && year <= new Date().getFullYear() + 1) {
        return year;
      }
    }
  }
  return undefined;
}

function extractTitle(
  lines: string[],
  _publisher?: string,
  _issueNumber?: string
): string | undefined {
  // Filter out lines that are likely not the title
  const excludePatterns = [
    /^\d+$/, // Just numbers
    /^\$[\d.]+$/, // Price
    /^©/, // Copyright
    /^vol/i, // Volume
    /^no\.?/i, // Issue number prefix
    /^\d{5,}/, // Barcode
  ];

  // Known publisher names to exclude
  const publisherPatterns = KNOWN_PUBLISHERS.flatMap(p => p.patterns);

  const titleCandidates = lines.filter(line => {
    const lower = line.toLowerCase();
    
    // Exclude if matches exclude patterns
    if (excludePatterns.some(p => p.test(line))) return false;
    
    // Exclude if it's just the publisher name
    if (publisherPatterns.some(p => lower === p)) return false;
    
    // Exclude if it's just the issue number
    if (_issueNumber && line === _issueNumber) return false;
    
    // Include if it's reasonably long and has letters
    return line.length >= 3 && /[a-zA-Z]/.test(line);
  });

  // Return the first (usually most prominent) candidate
  return titleCandidates[0] || undefined;
}

function extractVariant(text: string): string | undefined {
  const variantPatterns = [
    /variant\s*(?:cover)?:?\s*([a-z]|\d+)/i,
    /cover\s*([a-z])/i,
    /([a-z])\s*cover/i,
    /virgin\s*(?:cover)?/i,
    /foil\s*(?:cover)?/i,
    /sketch\s*(?:cover)?/i,
    /blank\s*(?:cover)?/i,
    /exclusive/i,
    /ratio\s*variant/i,
    /(\d+:\d+)\s*variant/i,
  ];

  for (const pattern of variantPatterns) {
    const match = text.match(pattern);
    if (match) {
      return match[1] || match[0];
    }
  }

  return undefined;
}

// ============================================================================
// Metron API Integration
// ============================================================================

const METRON_API_BASE = 'https://metron.cloud/api';

interface MetronConfig {
  apiKey?: string;
  username?: string;
  useProxy?: boolean;
}

let metronConfig: MetronConfig = { useProxy: true };

export function configureMetron(config: MetronConfig): void {
  metronConfig = config;
}

/**
 * Search Metron database for comic matches
 * Uses backend proxy by default to protect API keys
 */
export async function searchMetron(
  query: string,
  options: { issueNumber?: string; limit?: number } = {}
): Promise<ComicIdentification[]> {
  const { issueNumber, limit = 10 } = options;

  // Use backend proxy (recommended)
  if (metronConfig.useProxy) {
    try {
      const params = new URLSearchParams({
        query,
        limit: limit.toString(),
      });
      if (issueNumber) {
        params.append('issue_number', issueNumber);
      }

      const response = await fetch(`/api/comic-identification/metron/search?${params}`);
      
      if (!response.ok) {
        throw new Error(`Metron search failed: ${response.statusText}`);
      }

      type MetronIssue = {
        series?: { name?: string };
        name?: string;
        number?: string;
        publisher?: { name?: string };
        cover_date?: string;
        image?: string;
        id?: string | number;
      };
      const data = await response.json() as { results?: MetronIssue[] };
      return (data.results || []).map((result) => ({
        title: result.series?.name || result.name || '',
        issueNumber: result.number || '',
        publisher: result.publisher?.name || '',
        year: result.cover_date ? new Date(result.cover_date).getFullYear() : undefined,
        coverUrl: result.image,
        metronId: result.id?.toString(),
        confidence: 0.9,
        source: 'metron' as IdentificationSource,
      }));
    } catch (error) {
      console.error('Metron search failed:', error);
      return [];
    }
  }

  // Direct API call (requires API key)
  if (!metronConfig.apiKey || !metronConfig.username) {
    console.warn('Metron API credentials not configured');
    return [];
  }

  try {
    const params = new URLSearchParams({
      series_name: query,
    });
    if (issueNumber) {
      params.append('number', issueNumber);
    }

    const response = await fetch(`${METRON_API_BASE}/issue/?${params}`, {
      headers: {
        'Authorization': `ApiKey ${metronConfig.username}:${metronConfig.apiKey}`,
      },
    });

    if (!response.ok) {
      throw new Error(`Metron API error: ${response.statusText}`);
    }

    type MetronIssue = {
      series?: { name?: string };
      number?: string;
      publisher?: { name?: string };
      cover_date?: string;
      image?: string;
      id?: string | number;
    };
    const data = await response.json() as { results?: MetronIssue[] };
    return (data.results || []).slice(0, limit).map((result) => ({
      title: result.series?.name || '',
      issueNumber: result.number || '',
      publisher: result.publisher?.name || '',
      year: result.cover_date ? new Date(result.cover_date).getFullYear() : undefined,
      coverUrl: result.image,
      metronId: result.id?.toString(),
      confidence: 0.9,
      source: 'metron' as IdentificationSource,
    }));
  } catch (error) {
    console.error('Metron search failed:', error);
    return [];
  }
}

// ============================================================================
// Marvel API Integration
// ============================================================================

interface MarvelConfig {
  publicKey?: string;
  privateKey?: string;
  useProxy?: boolean;
}

let marvelConfig: MarvelConfig = { useProxy: true };

export function configureMarvel(config: MarvelConfig): void {
  marvelConfig = config;
}

/**
 * Search Marvel API for comics
 * Uses backend proxy by default to handle authentication
 */
export async function searchMarvel(
  query: string,
  options: { issueNumber?: string; limit?: number } = {}
): Promise<ComicIdentification[]> {
  const { issueNumber, limit = 10 } = options;

  // Use backend proxy (recommended - handles hash generation)
  if (marvelConfig.useProxy) {
    try {
      const params = new URLSearchParams({
        query,
        limit: limit.toString(),
      });
      if (issueNumber) {
        params.append('issue_number', issueNumber);
      }

      const response = await fetch(`/api/comic-identification/marvel/search?${params}`);
      
      if (!response.ok) {
        throw new Error(`Marvel search failed: ${response.statusText}`);
      }

      type MarvelDate = { type: string; date: string };
      type MarvelResult = {
        title?: string;
        issueNumber?: number;
        dates?: MarvelDate[];
        thumbnail?: { path?: string; extension?: string };
        id?: number | string;
      };
      const data = await response.json() as { results?: MarvelResult[] };
      return (data.results || []).map((result) => {
        const onsaleDate = result.dates?.find((d) => d.type === 'onsaleDate');
        return {
          title: result.title || '',
          issueNumber: result.issueNumber?.toString() || '',
        publisher: 'Marvel Comics',
          year: onsaleDate?.date ? new Date(onsaleDate.date).getFullYear() : undefined,
          coverUrl: result.thumbnail?.path && result.thumbnail.extension
            ? `${result.thumbnail.path}.${result.thumbnail.extension}`
            : undefined,
          marvelId: result.id?.toString(),
          confidence: 0.95, // High confidence for official Marvel data
          source: 'marvel' as IdentificationSource,
        };
      });
    } catch (error) {
      console.error('Marvel search failed:', error);
      return [];
    }
  }

  console.warn('Direct Marvel API calls require backend proxy for hash generation');
  return [];
}

// ============================================================================
// GCD (Grand Comics Database) Integration
// ============================================================================

interface GCDConfig {
  useProxy?: boolean;
}

let gcdConfig: GCDConfig = { useProxy: true };

export function configureGCD(config: GCDConfig): void {
  gcdConfig = config;
}

/**
 * Search Grand Comics Database for comic matches
 * Uses backend proxy (GCD doesn't have a public REST API)
 */
export async function searchGCD(
  query: string,
  options: { issueNumber?: string; limit?: number } = {}
): Promise<ComicIdentification[]> {
  const { issueNumber, limit = 10 } = options;

  if (!gcdConfig.useProxy) {
    console.warn('GCD requires backend proxy');
    return [];
  }

  try {
    const params = new URLSearchParams({
      query,
      limit: limit.toString(),
    });
    if (issueNumber) {
      params.append('issue_number', issueNumber);
    }

    const response = await fetch(`/api/comic-identification/gcd/search?${params}`);
    
    if (!response.ok) {
      if (response.status === 501) {
        // GCD integration not yet implemented
        return [];
      }
      throw new Error(`GCD search failed: ${response.statusText}`);
    }

    type GcdResult = {
      series_name?: string;
      title?: string;
      number?: string;
      publisher_name?: string;
      year?: number;
      cover_url?: string;
      id?: string | number;
    };
    const data = await response.json() as { results?: GcdResult[] };
    return (data.results || []).map((result) => ({
      title: result.series_name || result.title || '',
      issueNumber: result.number || '',
      publisher: result.publisher_name || '',
      year: result.year,
      coverUrl: result.cover_url,
      gcdId: result.id?.toString(),
      confidence: 0.85,
      source: 'gcd' as IdentificationSource,
    }));
  } catch (error) {
    console.error('GCD search failed:', error);
    return [];
  }
}

// ============================================================================
// Unified Comic Search
// ============================================================================

/**
 * Search all configured comic databases
 * Returns merged and deduplicated results
 */
export async function searchAllDatabases(
  query: string,
  options: {
    issueNumber?: string;
    limit?: number;
    useMetron?: boolean;
    useMarvel?: boolean;
    useGCD?: boolean;
  } = {}
): Promise<ComicIdentification[]> {
  const {
    issueNumber,
    limit = 10,
    useMetron = true,
    useMarvel = true,
    useGCD = true,
  } = options;

  const searchPromises: Promise<ComicIdentification[]>[] = [];

  if (useMetron) {
    searchPromises.push(searchMetron(query, { issueNumber, limit }));
  }
  if (useMarvel && query.toLowerCase().includes('marvel')) {
    // Only search Marvel for Marvel comics
    searchPromises.push(searchMarvel(query, { issueNumber, limit }));
  }
  if (useGCD) {
    searchPromises.push(searchGCD(query, { issueNumber, limit }));
  }

  const results = await Promise.all(searchPromises);
  const allResults = results.flat();

  // Deduplicate based on title + issue number
  const seen = new Set<string>();
  const deduped = allResults.filter(result => {
    const key = `${result.title?.toLowerCase()}-${result.issueNumber}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });

  // Sort by confidence
  deduped.sort((a, b) => b.confidence - a.confidence);

  return deduped.slice(0, limit);
}

// ============================================================================
// Main Identification Function
// ============================================================================

/**
 * Identify a comic from its cover image
 * Combines OCR, database lookups, and cross-referencing
 */
export async function identifyComic(
  imageData: string | Blob,
  options: IdentificationOptions = {}
): Promise<ComicIdentification | null> {
  const {
    useOCR = true,
    useMetron = true,
    useGCD = true,
    useMarvel = true,
    useBackendProxy = true, // Default to backend proxy
    minConfidence = 0.5,
  } = options;

  // Use backend proxy for full identification pipeline (recommended)
  if (useBackendProxy) {
    try {
      const formData = new FormData();
      
      if (typeof imageData === 'string') {
        // Convert base64 to blob
        const response = await fetch(imageData);
        const blob = await response.blob();
        formData.append('image', blob);
      } else {
        formData.append('image', imageData);
      }

      // Add options
      formData.append('use_ocr', String(useOCR));
      formData.append('use_metron', String(useMetron));
      formData.append('use_gcd', String(useGCD));
      formData.append('use_marvel', String(useMarvel));

      const response = await fetch('/api/comic-identification/identify', {
        method: 'POST',
        body: formData,
      });

      if (!response.ok) {
        throw new Error(`Identification failed: ${response.statusText}`);
      }

      const data = await response.json();
      
      if (!data.identification) {
        return null;
      }

      const id = data.identification;
      return {
        title: id.title || '',
        issueNumber: id.issue_number || '',
        publisher: id.publisher || '',
        year: id.year,
        month: id.month,
        variant: id.variant,
        volume: id.volume,
        confidence: id.confidence || 0,
        source: id.source || 'combined',
        coverUrl: id.cover_url,
      };
    } catch (error) {
      console.error('Backend identification failed:', error);
      // Fall through to local identification
    }
  }

  // Local identification (fallback)
  let ocrData: Partial<ComicIdentification> = {};
  let databaseMatches: ComicIdentification[] = [];

  // Step 1: OCR extraction
  if (useOCR) {
    try {
      const ocrResult = await extractTextFromImage(imageData);
      ocrData = parseComicText(ocrResult);
    } catch (error) {
      console.error('OCR extraction failed:', error);
    }
  }

  // Step 2: Database search (using OCR-extracted title)
  if (ocrData.title) {
    databaseMatches = await searchAllDatabases(ocrData.title, {
      issueNumber: ocrData.issueNumber,
      useMetron,
      useMarvel,
      useGCD,
    });
  }

  // Step 3: Cross-reference and score matches
  const identification = crossReferenceResults(
    ocrData,
    databaseMatches,
    null // FMV handled separately now
  );

  // Return null if confidence is too low
  if (!identification || identification.confidence < minConfidence) {
    return null;
  }

  return identification;
}

/**
 * Cross-reference OCR data with database results to find best match
 */
function crossReferenceResults(
  ocrData: Partial<ComicIdentification>,
  comicVineMatches: ComicIdentification[],
  fmv: FairMarketValue | null
): ComicIdentification | null {
  // If no OCR data and no matches, return null
  if (!ocrData.title && comicVineMatches.length === 0) {
    return null;
  }

  // Score Comic Vine matches against OCR data
  const scoredMatches = comicVineMatches.map(match => {
    let score = match.confidence;

    // Boost score if title matches
    if (ocrData.title && match.title) {
      const titleSimilarity = calculateSimilarity(
        ocrData.title.toLowerCase(),
        match.title.toLowerCase()
      );
      score *= (1 + titleSimilarity) / 2;
    }

    // Boost score if issue number matches
    if (ocrData.issueNumber && match.issueNumber === ocrData.issueNumber) {
      score *= 1.3;
    }

    // Boost score if publisher matches
    if (ocrData.publisher && match.publisher === ocrData.publisher) {
      score *= 1.2;
    }

    // Boost score if year matches
    if (ocrData.year && match.year === ocrData.year) {
      score *= 1.1;
    }

    return { ...match, confidence: Math.min(score, 1.0) };
  });

  // Sort by score and get best match
  scoredMatches.sort((a, b) => b.confidence - a.confidence);
  const bestMatch = scoredMatches[0];

  // If no database matches, use OCR data alone
  if (!bestMatch) {
    if (!ocrData.title) return null;
    
    return {
      title: ocrData.title,
      issueNumber: ocrData.issueNumber || '',
      publisher: ocrData.publisher || 'Unknown',
      year: ocrData.year,
      variant: ocrData.variant,
      confidence: ocrData.confidence || 0.5,
      source: 'ocr',
      fmv: fmv || undefined,
    };
  }

  // Combine best match with OCR data and FMV
  return {
    ...bestMatch,
    // Override with OCR data if more specific
    variant: ocrData.variant || bestMatch.variant,
    fmv: fmv || undefined,
    source: 'combined',
    confidence: bestMatch.confidence,
  };
}

/**
 * Calculate string similarity using Levenshtein distance
 */
function calculateSimilarity(str1: string, str2: string): number {
  const longer = str1.length > str2.length ? str1 : str2;
  const shorter = str1.length > str2.length ? str2 : str1;
  
  if (longer.length === 0) return 1.0;
  
  const editDistance = levenshteinDistance(longer, shorter);
  return (longer.length - editDistance) / longer.length;
}

function levenshteinDistance(str1: string, str2: string): number {
  const m = str1.length;
  const n = str2.length;
  const dp: number[][] = Array(m + 1).fill(null).map(() => Array(n + 1).fill(0));

  for (let i = 0; i <= m; i++) dp[i][0] = i;
  for (let j = 0; j <= n; j++) dp[0][j] = j;

  for (let i = 1; i <= m; i++) {
    for (let j = 1; j <= n; j++) {
      if (str1[i - 1] === str2[j - 1]) {
        dp[i][j] = dp[i - 1][j - 1];
      } else {
        dp[i][j] = 1 + Math.min(dp[i - 1][j], dp[i][j - 1], dp[i - 1][j - 1]);
      }
    }
  }

  return dp[m][n];
}

// ============================================================================
// React Hook for Comic Identification
// ============================================================================

import { useState, useCallback } from 'react';

export interface UseComicIdentificationResult {
  identification: ComicIdentification | null;
  isIdentifying: boolean;
  error: string | null;
  identify: (imageData: string | Blob, options?: IdentificationOptions) => Promise<void>;
  reset: () => void;
}

export function useComicIdentification(): UseComicIdentificationResult {
  const [identification, setIdentification] = useState<ComicIdentification | null>(null);
  const [isIdentifying, setIsIdentifying] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const identify = useCallback(async (
    imageData: string | Blob,
    options?: IdentificationOptions
  ) => {
    setIsIdentifying(true);
    setError(null);

    try {
      const result = await identifyComic(imageData, options);
      setIdentification(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Identification failed');
      setIdentification(null);
    } finally {
      setIsIdentifying(false);
    }
  }, []);

  const reset = useCallback(() => {
    setIdentification(null);
    setError(null);
    setIsIdentifying(false);
  }, []);

  return {
    identification,
    isIdentifying,
    error,
    identify,
    reset,
  };
}

export default {
  identifyComic,
  extractTextFromImage,
  parseComicText,
  searchMetron,
  searchMarvel,
  searchGCD,
  searchAllDatabases,
  configureMetron,
  configureMarvel,
  configureGCD,
  useComicIdentification,
};
