// The web's old "sync" was dead code (alpha plan M2.4, gap G7): a queue only an unrouted page wrote to,
// whose results were thrown away, with an indicator that still counted it and told people their
// changes "will save to queue". Edits now go to the server and say so when they do not (G6), so the
// queue, its indicator and the two unused "sync everything" functions are gone. This keeps them gone.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import * as collectionDB from '../storage/collectionDB';

// Read from disk, not through the bundler: several hundred files loaded as modules slowed the whole run.
const SRC = join(process.cwd(), 'src');
function sourceFiles(folder: string): string[] {
    return readdirSync(folder, { withFileTypes: true }).flatMap(entry => {
        const path = join(folder, entry.name);
        if (entry.isDirectory()) return sourceFiles(path);
        return /\.tsx?$/.test(entry.name) ? [path] : [];
    });
}
const sources: Record<string, string> = Object.fromEntries(
    sourceFiles(SRC).map(path => [path.slice(SRC.length - 4).split('\\').join('/'), readFileSync(path, 'utf8')]));
const others = Object.entries(sources).filter(([path]) => !path.endsWith('/services/noDeadSync.test.ts'));

describe('the dead sync code', () => {
    it('has no sync service and no sync indicator file', () => {
        const names = Object.keys(sources);
        expect(names.filter(path => /\/syncService\.ts$|\/SyncIndicator\.tsx$/.test(path))).toEqual([]);
        expect(names.length).toBeGreaterThan(200);                   // the search really looked at the app
    });

    // Whole names only: AuditSyncService and the like are other, live things.
    it.each(['SyncService', 'SyncIndicator', 'syncService', 'syncToBackend', 'refreshFromBackend'])(
        'is not used anywhere: %s', (name) => {
            const whole = new RegExp(`(?<![A-Za-z0-9_])${name}(?![A-Za-z0-9_])`);
            expect(others.filter(([, text]) => whole.test(text)).map(([path]) => path)).toEqual([]);
        });

    it('leaves no "sync everything" function on the collection store', () => {
        expect(Object.keys(collectionDB).filter(name => /sync|refreshFromBackend/i.test(name))).toEqual([]);
    });

    it('tells nobody that a change "will save to queue" or that an analysis was queued', () => {
        expect(others.filter(([, text]) => /save to queue|Analysis queued for sync/i.test(text)).map(([path]) => path)).toEqual([]);
    });
});
