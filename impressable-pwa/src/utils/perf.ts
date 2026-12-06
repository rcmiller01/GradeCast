/**
 * Measures the execution time of an async function.
 * Logs the duration to the console with a [Perf] prefix.
 * 
 * Usage:
 * const result = await measureAsync('Operation Name', () => asyncOperation());
 * 
 * Useful for monitoring:
 * - Image analysis latency
 * - Compression performance
 */
export async function measureAsync<T>(label: string, fn: () => Promise<T>): Promise<T> {
    const start = performance.now();
    try {
        const result = await fn();
        const end = performance.now();
        console.log(`[Perf] ${label}: ${(end - start).toFixed(2)}ms`);
        return result;
    } catch (error) {
        const end = performance.now();
        console.error(`[Perf] ${label} FAILED: ${(end - start).toFixed(2)}ms`, error);
        throw error;
    }
}
