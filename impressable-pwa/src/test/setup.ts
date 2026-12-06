import '@testing-library/jest-dom';
import 'fake-indexeddb/auto';
import { cleanup } from '@testing-library/react';
import { afterEach, vi } from 'vitest';

class MemoryStorage implements Storage {
    private readonly values = new Map<string, string>();

    get length() {
        return this.values.size;
    }

    clear() {
        this.values.clear();
    }

    getItem(key: string) {
        return this.values.get(key) ?? null;
    }

    key(index: number) {
        return Array.from(this.values.keys())[index] ?? null;
    }

    removeItem(key: string) {
        this.values.delete(key);
    }

    setItem(key: string, value: string) {
        this.values.set(key, String(value));
    }
}

// Node 26 exposes an unavailable experimental localStorage unless it is given
// a backing file. Install deterministic browser storage before test modules are
// imported so singleton services can initialize exactly as they do in the PWA.
Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: new MemoryStorage(),
});

// Cleanup after each test
afterEach(() => {
    cleanup();
    vi.clearAllMocks();
});

// Mock URL.createObjectURL for image previews
global.URL.createObjectURL = vi.fn(() => 'blob:mock-url');
global.URL.revokeObjectURL = vi.fn();

// Mock Canvas
const mockCanvasContext = {
    beginPath: vi.fn(),
    clearRect: vi.fn(),
    drawImage: vi.fn(),
    fillRect: vi.fn(),
    fillText: vi.fn(),
    lineTo: vi.fn(),
    measureText: vi.fn(() => ({ width: 80 }) as TextMetrics),
    moveTo: vi.fn(),
    restore: vi.fn(),
    save: vi.fn(),
    setLineDash: vi.fn(),
    stroke: vi.fn(),
    strokeRect: vi.fn(),
    canvas: {
        width: 100,
        height: 100,
        toDataURL: vi.fn(() => 'data:image/jpeg;base64,mock-compressed')
    }
} satisfies Partial<CanvasRenderingContext2D>;

HTMLCanvasElement.prototype.getContext = vi.fn(() => mockCanvasContext as CanvasRenderingContext2D);

HTMLCanvasElement.prototype.toDataURL = vi.fn(() => 'data:image/jpeg;base64,mock-compressed');

// Mock FileReader
class MockFileReader {
    result: string | ArrayBuffer | null = '';
    onload: ((this: FileReader, ev: ProgressEvent<FileReader>) => void) | null = null;
    onloadend: ((this: FileReader, ev: ProgressEvent<FileReader>) => void) | null = null;
    onerror: ((this: FileReader, ev: ProgressEvent<FileReader>) => void) | null = null;
    readAsDataURL(blob: Blob) {
        void blob;
        this.result = 'data:image/jpeg;base64,mock-file-content';
        setTimeout(() => {
            const event = { target: { result: this.result } } as ProgressEvent<FileReader>;
            if (this.onload) this.onload(event);
            if (this.onloadend) this.onloadend(event);
        }, 0);
    }
}
global.FileReader = MockFileReader as unknown as typeof FileReader;

// Mock Image
class MockImage {
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    _src = '';
    set src(value: string) {
        this._src = value;
        // Async trigger to simulate loading
        setTimeout(() => {
            if (this.onload) this.onload();
        }, 0);
    }
    get src() { return this._src; }
    width = 100;
    height = 100;
}
global.Image = MockImage as unknown as typeof Image;

// Mock crypto.randomUUID
if (!global.crypto) {
    global.crypto = {} as Crypto;
}
if (!global.crypto.randomUUID) {
    Object.defineProperty(global.crypto, 'randomUUID', {
        value: () => 'mock-uuid-' + Math.random(),
        writable: true
    });
}
