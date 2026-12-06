export function Sparkline({ data, color = 'var(--accent)', width = 72, height = 24 }: { data: number[]; color?: string; width?: number; height?: number }) {
  if (!data.length) return null;
  const min = Math.min(...data); const max = Math.max(...data); const range = max - min || 1;
  const points = data.map((value, index) => `${(index / Math.max(data.length - 1, 1)) * width},${height - ((value - min) / range) * (height - 4) - 2}`).join(' ');
  return <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Seven day trend"><polyline points={points} fill="none" stroke={color} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" /></svg>;
}
export default Sparkline;
