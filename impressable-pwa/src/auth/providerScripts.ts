// Loads a provider's sign-in script once, and only when the server has that provider on (M5b).
const loading = new Map<string, Promise<void>>();

export function loadScript(url: string): Promise<void> {
    const known = loading.get(url);
    if (known) return known;
    const promise = new Promise<void>((resolve, reject) => {
        const script = document.createElement('script');
        script.src = url;
        script.async = true;
        script.onload = () => resolve();
        script.onerror = () => {
            loading.delete(url);
            script.remove();
            reject(new Error('The sign-in window could not be loaded. Try again.'));
        };
        document.head.appendChild(script);
    });
    loading.set(url, promise);
    return promise;
}
