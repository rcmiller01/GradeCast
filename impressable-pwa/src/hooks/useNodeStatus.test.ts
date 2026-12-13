import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useNodeStatus } from './useNodeStatus';

const state = vi.hoisted(() => ({ owner: '', loading: true, health: vi.fn() }));
vi.mock('../api/nodeApi', () => ({ nodeApi: { getHealth: state.health } }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({
  user: state.owner ? { userId: state.owner } : null, loading: state.loading,
}) }));
vi.mock('../auth/authMode', () => ({ strictAuthEnabled: () => true }));

beforeEach(() => {
  vi.useFakeTimers();
  state.owner = ''; state.loading = true; state.health.mockReset();
});
afterEach(() => { cleanup(); vi.useRealTimers(); });

it('waits for a signed-in session and polls immediately without showing a sign-in failure', async () => {
  state.health.mockRejectedValueOnce(new Error('Sign in required before syncing app data.'));
  const { result, rerender } = renderHook(() => useNodeStatus());
  await act(() => vi.advanceTimersByTimeAsync(12000));
  state.loading = false;
  rerender();
  expect(state.health).not.toHaveBeenCalled();
  state.owner = 'a';
  await act(async () => rerender());
  expect(state.health).toHaveBeenCalledTimes(1);
  expect(result.current.checked).toBe(false);
  state.health.mockResolvedValueOnce({ mode: 'ready' });
  await act(() => vi.advanceTimersByTimeAsync(5000));
  expect(result.current.isOnline).toBe(true);
});

it('shows genuine loss, clears on sign out and ignores late replies for a different owner', async () => {
  state.loading = false; state.owner = 'a';
  let old!: (value: unknown) => void;
  state.health.mockImplementationOnce(() => new Promise(resolve => { old = resolve; }))
    .mockRejectedValueOnce(new TypeError('Failed to fetch'));
  const { result, rerender } = renderHook(() => useNodeStatus());
  state.owner = 'b';
  await act(async () => rerender());
  expect(result.current).toMatchObject({ checked: true, isOnline: false });
  await act(async () => old({ mode: 'ready' }));
  expect(result.current).toMatchObject({ checked: true, isOnline: false, status: null });
  state.owner = '';
  rerender();
  expect(result.current.checked).toBe(false);
});

it.each([[401, false], [403, false], [503, true]])('classifies HTTP %d', async (status, offline) => {
  state.loading = false; state.owner = 'signed';
  state.health.mockRejectedValue(Object.assign(new Error('health'), { status }));
  const { result } = renderHook(() => useNodeStatus());
  await act(() => vi.advanceTimersByTimeAsync(1));
  expect(result.current.checked && !result.current.isOnline).toBe(offline);
});
