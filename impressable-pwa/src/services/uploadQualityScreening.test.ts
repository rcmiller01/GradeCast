import { beforeEach, describe, expect, it, vi } from 'vitest';

import { screenCoverImportFiles } from './uploadQualityScreening';

const apiMocks = vi.hoisted(() => ({
  checkImageQualityFile: vi.fn(),
}));

vi.mock('../api/nodeApi', () => ({
  checkImageQualityFile: apiMocks.checkImageQualityFile,
}));

const passReport = {
  overall_score: 95,
  passed: true,
  issues: [],
  recommendations: [],
  metadata: {},
  verdict: 'pass',
  allowed: true,
};

function fileInput(name: string) {
  return {
    name,
    blob: new File([name], name, { type: 'image/jpeg' }),
  };
}

describe('uploadQualityScreening', () => {
  beforeEach(() => vi.clearAllMocks());

  it('annotates a mid-batch analysis failure as fail-open, never a block', async () => {
    apiMocks.checkImageQualityFile.mockImplementation(async (file: File) => {
      if (file.name === 'bad.jpg') throw new Error('analysis unavailable');
      return passReport;
    });

    const screened = await screenCoverImportFiles([
      fileInput('good.jpg'),
      fileInput('bad.jpg'),
    ]);

    expect(screened).toHaveLength(2);
    expect(screened[0].qualityGate).toMatchObject({
      verdict: 'pass',
      allowed: true,
    });
    // A failed analysis must never manufacture a block: the image stays
    // importable and job-eligible, with the failure recorded for later re-run.
    expect(screened[1].qualityGate).toMatchObject({
      verdict: 'warn',
      allowed: true,
      requires_acknowledgment: false,
      enforcement_mode: 'unavailable',
      metadata: { error: 'analysis unavailable', analysis_unavailable: true },
    });
  });

  it('skips screening entirely when the analyzer is unreachable on the first probe', async () => {
    apiMocks.checkImageQualityFile.mockRejectedValue(
      new Error('Failed to fetch'),
    );

    const files = [fileInput('a.jpg'), fileInput('b.jpg'), fileInput('c.jpg')];
    const screened = await screenCoverImportFiles(files);

    // Offline node => import behaves exactly as before the gate existed:
    // no synthetic annotations and only the single probe call was made.
    expect(screened).toBe(files);
    expect(screened.every((file) => file.qualityGate === undefined)).toBe(true);
    expect(apiMocks.checkImageQualityFile).toHaveBeenCalledTimes(1);
  });

  it('screens every file when the analyzer is healthy', async () => {
    apiMocks.checkImageQualityFile.mockResolvedValue(passReport);

    const screened = await screenCoverImportFiles([
      fileInput('a.jpg'),
      fileInput('b.jpg'),
      fileInput('c.jpg'),
    ]);

    expect(apiMocks.checkImageQualityFile).toHaveBeenCalledTimes(3);
    expect(
      screened.every((file) => file.qualityGate?.verdict === 'pass'),
    ).toBe(true);
  });
});
