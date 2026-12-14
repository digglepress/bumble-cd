export function WaggleMark({ size = 24, title }: { size?: number; title?: string }) {
  return <img src="/static/waggle.png" width={size} height={size} alt={title ?? ''} />;
}

export function WaggleWordmark({ compact = false }: { compact?: boolean }) {
  return (
    <span className="wg-brand-copy">
      <span className="wg-brand-name">Waggle</span>
      {!compact && <span className="wg-brand-tagline">Control plane</span>}
    </span>
  );
}
