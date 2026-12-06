// Leaves the web app for another address (the phone app's return address after a hand-off).
// Its own module so tests can stand in for it.
export function leaveFor(url: string): void {
    window.location.assign(url);
}
