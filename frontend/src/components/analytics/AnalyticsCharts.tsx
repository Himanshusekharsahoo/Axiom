import type { CountBucket, DurationBucket, TimeGranularity } from "@/lib/api/analytics";
import { formatDuration, formatPeriod, humanize } from "@/lib/analytics";

const SERIES_COLORS = ["var(--axiom-accent-fill, #a1a1aa)", "var(--axiom-text-secondary, #71717a)"];

interface CountSeries {
  label: string;
  buckets: CountBucket[];
}

export function CountTrendChart({ series, granularity }: { series: CountSeries[]; granularity: TimeGranularity }) {
  const periods = Array.from(new Set(series.flatMap((item) => item.buckets.map((bucket) => bucket.period_start)))).sort();
  if (!periods.length) return <p className="text-sm axiom-text-muted">No trend data for this range.</p>;
  const values = series.flatMap((item) => item.buckets.map((bucket) => bucket.count));
  const maxValue = Math.max(1, ...values);
  const width = 640;
  const height = 190;
  const left = 30;
  const right = 12;
  const top = 12;
  const bottom = 32;
  const chartWidth = width - left - right;
  const chartHeight = height - top - bottom;
  const x = (index: number) => left + (periods.length === 1 ? chartWidth / 2 : (index / (periods.length - 1)) * chartWidth);
  const y = (value: number) => top + chartHeight - (value / maxValue) * chartHeight;

  return (
    <div>
      <div className="mb-3 flex flex-wrap gap-x-5 gap-y-2 text-xs axiom-text-secondary">
        {series.map((item, index) => <span key={item.label} className="inline-flex items-center gap-2"><span className="h-2 w-2 rounded-full" style={{ background: SERIES_COLORS[index % SERIES_COLORS.length] }} aria-hidden="true" />{item.label}</span>)}
      </div>
      <svg role="img" aria-label={`${series.map((item) => item.label).join(" and ")} trend chart`} viewBox={`0 0 ${width} ${height}`} className="h-48 w-full overflow-visible">
        <title>{series.map((item) => item.label).join(" and ")} by {granularity}</title>
        {[0, 0.5, 1].map((fraction) => {
          const value = Math.round(maxValue * fraction);
          const lineY = y(value);
          return <g key={fraction}><line x1={left} x2={width - right} y1={lineY} y2={lineY} stroke="var(--axiom-border-soft, #d4d4d8)" strokeDasharray="3 4" /><text x={left - 6} y={lineY + 4} textAnchor="end" className="fill-current axiom-text-muted" fontSize="10">{value}</text></g>;
        })}
        {series.map((item, seriesIndex) => {
          const byPeriod = new Map(item.buckets.map((bucket) => [bucket.period_start, bucket.count]));
          const points = periods.map((period, index) => byPeriod.has(period)
            ? { x: x(index), y: y(byPeriod.get(period)!) }
            : null);
          const segments: string[] = [];
          let segment = "";
          points.forEach((point) => {
            if (!point) {
              if (segment) segments.push(segment);
              segment = "";
              return;
            }
            segment += `${segment ? " L" : "M"}${point.x},${point.y}`;
          });
          if (segment) segments.push(segment);
          return <g key={item.label}>
            {segments.map((path, index) => <path key={index} d={path} fill="none" stroke={SERIES_COLORS[seriesIndex % SERIES_COLORS.length]} strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" />)}
            {points.map((point, index) => point && <circle key={`${periods[index]}-${seriesIndex}`} cx={point.x} cy={point.y} r="3" fill="var(--axiom-surface, #fff)" stroke={SERIES_COLORS[seriesIndex % SERIES_COLORS.length]} strokeWidth="2"><title>{item.label}: {byPeriod.get(periods[index])} on {formatPeriod(periods[index], granularity)}</title></circle>)}
          </g>;
        })}
        {[0, Math.floor((periods.length - 1) / 2), periods.length - 1].filter((value, index, array) => array.indexOf(value) === index).map((index) => <text key={periods[index]} x={x(index)} y={height - 7} textAnchor={index === 0 ? "start" : index === periods.length - 1 ? "end" : "middle"} className="fill-current axiom-text-muted" fontSize="10">{formatPeriod(periods[index], granularity)}</text>)}
      </svg>
      <div className="sr-only">
        {series.map((item) => <p key={item.label}>{item.label}: {item.buckets.map((bucket) => `${formatPeriod(bucket.period_start, granularity)} ${bucket.count}`).join("; ")}</p>)}
      </div>
    </div>
  );
}

export function DistributionChart({ items, label }: { items: { label: string; count: number }[]; label: string }) {
  const total = items.reduce((sum, item) => sum + item.count, 0);
  let offset = 0;
  const palette = [
    "var(--axiom-accent-fill, #71717a)", "var(--axiom-text-secondary, #a1a1aa)",
    "var(--axiom-border-interactive, #52525b)", "var(--axiom-text-muted, #a1a1aa)",
    "var(--axiom-success-text, #71717a)", "var(--axiom-warning-text, #a1a1aa)",
  ];
  const segments = items.map((item, index) => {
    const start = offset;
    const fraction = total > 0 ? item.count / total : 0;
    offset += fraction * 100;
    return { ...item, start, fraction, color: palette[index % palette.length] };
  });
  return (
    <div className="flex flex-col items-center gap-5 sm:flex-row">
      <svg role="img" aria-label={`${label}; ${total} total`} viewBox="0 0 120 120" className="h-36 w-36 shrink-0 -rotate-90">
        <circle cx="60" cy="60" r="44" fill="none" stroke="var(--axiom-border-soft, #e4e4e7)" strokeWidth="16" />
        {segments.filter((item) => item.fraction > 0).map((item) => <circle key={item.label} cx="60" cy="60" r="44" fill="none" stroke={item.color} strokeWidth="16" strokeDasharray={`${item.fraction * 276.46} 276.46`} strokeDashoffset={`${-(item.start / 100) * 276.46}`}><title>{item.label}: {item.count}</title></circle>)}
        <text x="60" y="57" textAnchor="middle" dominantBaseline="middle" className="fill-current axiom-text-primary" fontSize="20" fontWeight="600" transform="rotate(90 60 60)">{total}</text>
        <text x="60" y="75" textAnchor="middle" dominantBaseline="middle" className="fill-current axiom-text-muted" fontSize="8" transform="rotate(90 60 60)">total</text>
      </svg>
      <ul className="w-full space-y-2" aria-label={`${label} values`}>
        {items.map((item, index) => <li key={item.label} className="flex items-center justify-between gap-4 text-sm"><span className="flex min-w-0 items-center gap-2"><span className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: palette[index % palette.length] }} aria-hidden="true" /><span className="truncate axiom-text-secondary">{item.label}</span></span><span className="tabular-nums font-medium axiom-text-primary">{item.count}</span></li>)}
        {items.length === 0 && <li className="text-sm axiom-text-muted">No distribution data.</li>}
      </ul>
    </div>
  );
}

export function HorizontalBreakdown({ items, label }: { items: { label: string; count: number }[]; label: string }) {
  const max = Math.max(1, ...items.map((item) => item.count));
  return <div role="list" aria-label={label} className="space-y-3">
    {items.map((item, index) => <div role="listitem" key={`${item.label}-${index}`}>
      <div className="mb-1 flex items-center justify-between gap-3 text-sm"><span className="truncate axiom-text-secondary">{item.label}</span><span className="tabular-nums font-medium axiom-text-primary">{item.count}</span></div>
      <div className="h-2 rounded-full axiom-bg-secondary" aria-hidden="true"><div className="h-2 rounded-full axiom-bg-accent" style={{ width: `${Math.max(item.count > 0 ? 2 : 0, (item.count / max) * 100)}%` }} /></div>
    </div>)}
    {!items.length && <p className="text-sm axiom-text-muted">No distribution data.</p>}
  </div>;
}

export function DurationTrend({ buckets, granularity, measurementLabel }: { buckets: DurationBucket[]; granularity: TimeGranularity; measurementLabel: string }) {
  if (!buckets.length) return <p className="text-sm axiom-text-muted">No trend data for this range.</p>;
  const measuredValues = buckets.flatMap((bucket) => bucket.average_seconds === null ? [] : [bucket.average_seconds]);
  const max = Math.max(1, ...measuredValues);
  const width = 640;
  const height = 150;
  const left = 62;
  const right = 12;
  const top = 12;
  const bottom = 12;
  const chartHeight = height - top - bottom;
  const chartWidth = width - left - right;
  const x = (index: number) => left + (buckets.length === 1 ? chartWidth / 2 : (index / (buckets.length - 1)) * chartWidth);
  const y = (value: number) => top + chartHeight - (value / max) * chartHeight;
  const paths: string[] = [];
  let path = "";
  buckets.forEach((bucket, index) => {
    if (bucket.average_seconds === null) {
      if (path) paths.push(path);
      path = "";
      return;
    }
    path += `${path ? " L" : "M"}${x(index)},${y(bucket.average_seconds)}`;
  });
  if (path) paths.push(path);
  return <div>
    <svg role="img" aria-label={`${measurementLabel} average by ${granularity}; gaps indicate no measured jobs`} viewBox={`0 0 ${width} ${height}`} className="h-40 w-full">
      <title>{measurementLabel} average by {granularity}; missing periods are not connected</title>
      {[0, 0.5, 1].map((fraction) => {
        const value = max * fraction;
        const lineY = y(value);
        return <g key={fraction}><line x1={left} x2={width - right} y1={lineY} y2={lineY} stroke="var(--axiom-border-soft, #d4d4d8)" strokeDasharray="3 4" /><text x={left - 6} y={lineY + 4} textAnchor="end" className="fill-current axiom-text-muted" fontSize="10">{formatDuration(value)}</text></g>;
      })}
      {paths.map((segment, index) => <path key={index} d={segment} fill="none" stroke="var(--axiom-accent-fill, #71717a)" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" />)}
      {buckets.map((bucket, index) => bucket.average_seconds === null ? null : <circle key={bucket.period_start} cx={x(index)} cy={y(bucket.average_seconds)} r="3" fill="var(--axiom-surface, #fff)" stroke="var(--axiom-accent-fill, #71717a)" strokeWidth="2"><title>{formatPeriod(bucket.period_start, granularity)}: {formatDuration(bucket.average_seconds)} across {bucket.measured_jobs} measured jobs</title></circle>)}
    </svg>
    <div className="mt-3 overflow-x-auto">
      <table className="w-full text-left text-xs"><caption className="sr-only">{measurementLabel} grouped by {humanize(granularity)} values and sample counts</caption>
        <thead className="axiom-text-muted"><tr><th className="py-1 pr-3 font-medium">Period</th><th className="py-1 pr-3 font-medium">Average</th><th className="py-1 font-medium">Measured jobs</th></tr></thead>
        <tbody>{buckets.map((bucket) => <tr key={bucket.period_start} className="border-t axiom-border-soft"><td className="py-1.5 pr-3 axiom-text-secondary">{formatPeriod(bucket.period_start, granularity)}</td><td className="py-1.5 pr-3 axiom-text-primary">{formatDuration(bucket.average_seconds)}</td><td className="py-1.5 tabular-nums axiom-text-secondary">{bucket.measured_jobs}</td></tr>)}</tbody>
      </table>
    </div>
  </div>;
}
