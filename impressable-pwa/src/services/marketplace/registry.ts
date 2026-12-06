import type { MarketplaceProvider } from './types';
import { MockProvider } from './providers/MockProvider';

class ProviderRegistry {
    private providers: Map<string, MarketplaceProvider> = new Map();

    /**
     * Register a provider for a specific platform
     */
    register(platform: string, provider: MarketplaceProvider) {
        this.providers.set(platform, provider);
    }

    /**
     * Get the provider for a specific platform
     */
    get(platform: string): MarketplaceProvider | undefined {
        return this.providers.get(platform);
    }

    /**
     * Get all registered providers
     */
    getAll(): MarketplaceProvider[] {
        return Array.from(this.providers.values());
    }
}

export const registry = new ProviderRegistry();

// Initialize with mock providers
// In the future, real providers will be registered here based on configuration
registry.register('ebay', new MockProvider('ebay'));
registry.register('comicconnect', new MockProvider('comicconnect'));
registry.register('mycomicshop', new MockProvider('mycomicshop'));
